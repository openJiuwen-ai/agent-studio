#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""OTEL_SAMPLE_RATE=0 不得被注入逻辑父 SAMPLED 绕过 — #1644 / #1713。"""

from __future__ import annotations

from unittest.mock import patch

from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace.sampling import Decision, ParentBasedTraceIdRatio
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState
from opentelemetry.trace import set_span_in_context
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from agent_runtime.observability.otel_parent_flags import (
    resolve_injected_trace_flags,
    sanitize_inbound_parent_context,
)


class TestResolveInjectedTraceFlags:
    @staticmethod
    def test_rate_zero_not_sampled():
        flags = resolve_injected_trace_flags(0xABC123, sample_rate=0.0)
        assert int(flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_rate_one_sampled():
        flags = resolve_injected_trace_flags(0xABC123, sample_rate=1.0)
        assert int(flags) & TraceFlags.SAMPLED == TraceFlags.SAMPLED

    @staticmethod
    def test_reads_settings_when_rate_omitted():
        with patch("agent_runtime.common.config.settings") as settings:
            settings.otel.sample_rate = 0.0
            flags = resolve_injected_trace_flags(0xABC123)
            assert int(flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_fractional_rate_without_sdk_degrades_not_raises():
        """缺 opentelemetry-sdk 时小数采样率不得 ImportError（避免请求 500）。"""
        import builtins

        real_import = builtins.__import__

        def _block_sdk(name, global_ns=None, local_ns=None, fromlist=(), level=0):
            if str(name).startswith("opentelemetry.sdk"):
                raise ImportError("simulated: opentelemetry-sdk not installed")
            return real_import(name, global_ns, local_ns, fromlist, level)

        with patch("builtins.__import__", side_effect=_block_sdk):
            flags = resolve_injected_trace_flags(0xABC123, sample_rate=0.1)
        assert int(flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_nan_sample_rate_does_not_raise():
        """OTEL_SAMPLE_RATE=nan 不得让 TraceIdRatioBased 抛 ValueError。"""
        flags = resolve_injected_trace_flags(0xABC123, sample_rate=float("nan"))
        assert int(flags) & TraceFlags.SAMPLED == TraceFlags.SAMPLED


class TestParentBasedHonorsInjectedFlags:
    """看守：rate=0 + 按修复后 flags 注入父 → 子决策 DROP。"""

    @staticmethod
    def _child_decision(parent_flags: TraceFlags):
        parent = SpanContext(
            trace_id=0xABC123,
            span_id=0xDEF456,
            is_remote=False,
            trace_flags=parent_flags,
            trace_state=TraceState(),
        )
        ctx = set_span_in_context(NonRecordingSpan(parent))
        return ParentBasedTraceIdRatio(rate=0.0).should_sample(
            parent_context=ctx,
            trace_id=0xABC123,
            name="chain",
        ).decision

    @staticmethod
    def test_legacy_forced_sampled_bypasses_rate_zero():
        """修复前对照：硬编码 SAMPLED 父 → 即便 rate=0 仍 RECORD。"""
        decision = TestParentBasedHonorsInjectedFlags._child_decision(
            TraceFlags(TraceFlags.SAMPLED)
        )
        assert decision == Decision.RECORD_AND_SAMPLE

    @staticmethod
    def test_rate_zero_flags_drop_child():
        flags = resolve_injected_trace_flags(0xABC123, sample_rate=0.0)
        decision = TestParentBasedHonorsInjectedFlags._child_decision(flags)
        assert decision == Decision.DROP


class TestSanitizeInboundParentContext:
    """OTEL_SAMPLE_RATE=0 时入站远端父的 SAMPLED 标志不得绕过零采样。"""

    _TRACE_ID = int("a" * 32, 16)
    _SPAN_ID = int("b" * 16, 16)

    @classmethod
    def _remote_context(cls, flags: str = "01") -> otel_context.Context:
        carrier = {
            "traceparent": f"00-{'a' * 32}-{'b' * 16}-{flags}",
            "tracestate": "vendor=value",
        }
        return TraceContextTextMapPropagator().extract(carrier=carrier)

    def test_rate_zero_clears_sampled_but_keeps_trace_ids(self):
        ctx = sanitize_inbound_parent_context(
            self._remote_context("01"), sample_rate=0.0
        )
        span_ctx = otel_trace.get_current_span(ctx).get_span_context()

        assert span_ctx.trace_id == self._TRACE_ID
        assert span_ctx.span_id == self._SPAN_ID
        assert span_ctx.is_remote is True
        assert int(span_ctx.trace_flags) & TraceFlags.SAMPLED == 0
        assert span_ctx.trace_state.get("vendor") == "value"

    def test_rate_zero_sanitized_parent_drops_child_with_parent_based(self):
        ctx = sanitize_inbound_parent_context(
            self._remote_context("01"), sample_rate=0.0
        )
        decision = ParentBasedTraceIdRatio(rate=0.0).should_sample(
            parent_context=ctx,
            trace_id=self._TRACE_ID,
            name="chain",
        ).decision
        assert decision == Decision.DROP

    def test_positive_rate_keeps_upstream_sampled(self):
        ctx = sanitize_inbound_parent_context(
            self._remote_context("01"), sample_rate=0.5
        )
        span_ctx = otel_trace.get_current_span(ctx).get_span_context()
        assert int(span_ctx.trace_flags) & TraceFlags.SAMPLED

    def test_unsampled_remote_parent_unchanged(self):
        ctx = self._remote_context("00")
        result = sanitize_inbound_parent_context(ctx, sample_rate=0.0)
        assert result is ctx

    def test_empty_parent_unchanged(self):
        empty = otel_context.Context()
        assert sanitize_inbound_parent_context(empty, sample_rate=0.0) is empty

    def test_sampled_local_parent_clears_flag_preserving_identity(self):
        """本地已采样 Span（ASGI server span）在零采样下同样清除 SAMPLED。"""
        local_span = NonRecordingSpan(
            SpanContext(
                trace_id=self._TRACE_ID,
                span_id=self._SPAN_ID,
                is_remote=False,
                trace_flags=TraceFlags(TraceFlags.SAMPLED),
                trace_state=TraceState(),
            )
        )
        local_ctx = set_span_in_context(local_span, otel_context.Context())
        result = sanitize_inbound_parent_context(local_ctx, sample_rate=0.0)
        span_ctx = otel_trace.get_current_span(result).get_span_context()
        assert span_ctx.trace_id == self._TRACE_ID
        assert span_ctx.span_id == self._SPAN_ID
        assert span_ctx.is_remote is False
        assert int(span_ctx.trace_flags) & TraceFlags.SAMPLED == 0

    def test_reads_settings_when_rate_omitted(self):
        with patch("agent_runtime.common.config.settings") as settings:
            settings.otel.sample_rate = 0.0
            ctx = sanitize_inbound_parent_context(self._remote_context("01"))
        span_ctx = otel_trace.get_current_span(ctx).get_span_context()
        assert int(span_ctx.trace_flags) & TraceFlags.SAMPLED == 0


def test_middleware_rate_zero_injects_unsampled_parent():
    """!2689 后 middleware 不再注入虚拟父：rate=0 时 ambient 保持 INVALID。

    旧实现注入 NonRecordingSpan 作 ambient 父；改为只继承真实上游
    traceparent，无上游时不注入，真实根 Span 由 SDK 创建并走
    ParentBased 根采样器，不会被注入父 flags 绕过（#1644/#1713）。
    """
    import asyncio

    from starlette.requests import Request
    from starlette.responses import Response
    from opentelemetry import trace as otel_trace
    from agent_runtime.context.middleware import RequestContextMiddleware

    middleware = RequestContextMiddleware(app=lambda scope, receive, send: None)
    captured = {}

    async def call_next(request):
        span = otel_trace.get_current_span()
        captured["sampled"] = span.get_span_context().trace_flags & TraceFlags.SAMPLED
        captured["ambient_valid"] = span.get_span_context().is_valid
        return Response("ok")

    async def _receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/orchestration/ir/execute",
            "headers": [(b"x-request-id", b"obs-sample0-guard")],
        },
        receive=_receive,
    )

    asyncio.run(middleware.dispatch(request, call_next))
    assert captured.get("sampled") == 0
    assert captured.get("ambient_valid") is False

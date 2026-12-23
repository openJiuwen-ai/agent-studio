#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""OTEL_SAMPLE_RATE=0 不得被注入逻辑父 SAMPLED 绕过 — #1644 / #1713。"""

from __future__ import annotations

from unittest.mock import patch

from opentelemetry.sdk.trace.sampling import Decision, ParentBasedTraceIdRatio
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState
from opentelemetry.trace import set_span_in_context

from agent_runtime.observability.otel_parent_flags import resolve_injected_trace_flags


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


def test_middleware_rate_zero_injects_unsampled_parent():
    """#1789:rate=0 时 middleware 不注入采样的 ambient 父(ambient 无效,不绕过采样)。

    旧实现注入 NonRecordingSpan 作 ambient 父;现改为不再注入(真实根由 SDK 创建,
    走 ParentBased 根采样器)。无 traceparent 时 ambient 保持 INVALID,其 trace_flags
    无 SAMPLED —— rate=0 不被注入父 flags 绕过(#1644/#1713 不回退)。
    同时覆盖 issue #1754：无上游 traceparent 时不得用 request_id 虚构 OTel 父 Span。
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
        # #1789:无 traceparent 时不再注入 ambient 父(ambient INVALID)
        captured["ambient_valid"] = span.get_span_context().is_valid
        return Response("ok")

    async def _receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/orchestration/ir/execute",
            "headers": [(b"x-request-id", b"aabbccdd11223344556677889900ff00")],
        },
        receive=_receive,
    )

    async def _run():
        # #1789:middleware 不再注入 ambient 父(无需 patch resolve_injected_trace_flags,
        # 该函数已不在 middleware 调用链;真实根走 ParentBased 根采样器)
        await middleware.dispatch(request, call_next)

    asyncio.run(_run())
    # 不注入 ambient 父 → ambient INVALID → 无 SAMPLED(rate=0 不被绕过)
    assert captured.get("sampled") == 0
    assert captured.get("ambient_valid") is False

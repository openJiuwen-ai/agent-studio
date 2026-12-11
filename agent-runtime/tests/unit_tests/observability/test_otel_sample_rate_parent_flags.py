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


def test_middleware_rate_zero_no_ambient_parent_not_bypassed():
    """#1789:rate=0 时无 traceparent 不注入 ambient 父,真实根走 ParentBased 根采样器不被绕过。

    旧实现注入 NonRecordingSpan 作 ambient 父;现改为不再注入(真实根由 SDK 创建,
    走 ParentBased 根采样器)。无 traceparent 时 ambient 保持 INVALID,其 trace_flags
    无 SAMPLED —— rate=0 不被注入父 flags 绕过(#1644/#1713 不回退)。

    #1789 review:显式 patch settings 打开 otel.enabled=True、设 sample_rate=0.0,
    使断言依赖真实 OTel 分支(否则 OTEL_ENABLED 默认 false 时整段 OTel 逻辑被跳过,
    get_current_span() 自然 INVALID → 两条断言恒真,假绿无法拦截回归)。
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
            "headers": [(b"x-request-id", b"obs-sample0-guard")],
        },
        receive=_receive,
    )

    async def _run():
        # #1789 review:显式打开 otel.enabled + 设 rate=0,使断言依赖真实 OTel 分支
        with patch("agent_runtime.context.middleware.settings") as s:
            s.otel.enabled = True
            s.otel.sample_rate = 0.0
            await middleware.dispatch(request, call_next)

    asyncio.run(_run())
    # 不注入 ambient 父 → ambient INVALID → 无 SAMPLED(rate=0 不被绕过)
    assert captured.get("sampled") == 0
    assert captured.get("ambient_valid") is False


class TestResolveExplicitParentTraceFlags:
    """#1789 review:测生产入口 resolve_explicit_parent_trace_flags 三条分支。

    middleware 采样归一化已改用此函数(评论2 Medium 修复);原 TestResolveInjected
    TraceFlags 测的是其内部依赖 resolve_injected_trace_flags(缺省/非法 flags 降级
    分支),未覆盖生产入口。补三条分支:rate<=0→未采样;上游 flags=00→透传未采样;
    上游 flags=01+rate>0→透传采样。
    """

    @staticmethod
    def test_rate_zero_unsampled_regardless_of_upstream_flags():
        """分支①:rate<=0 → 未采样(防绕过,采样开关控制权留运维侧)。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            resolve_explicit_parent_trace_flags,
        )

        # 上游 flags=01 + rate=0 → 未采样(不被上游 sampled 绕过)
        flags = resolve_explicit_parent_trace_flags(0xABC123, "01", sample_rate=0.0)
        assert int(flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_upstream_unsampled_preserved_when_rate_positive():
        """分支②:上游 flags=00 + rate>0 → 透传未采样(尊重上游决策,不违背 ALWAYS_OFF)。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            resolve_explicit_parent_trace_flags,
        )

        flags = resolve_explicit_parent_trace_flags(0xABC123, "00", sample_rate=1.0)
        assert int(flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_upstream_sampled_passed_through_when_rate_positive():
        """分支③:上游 flags=01 + rate>0 → 透传采样(rate=0 已被分支①覆盖为未采样)。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            resolve_explicit_parent_trace_flags,
        )

        flags = resolve_explicit_parent_trace_flags(0xABC123, "01", sample_rate=1.0)
        assert int(flags) & TraceFlags.SAMPLED == TraceFlags.SAMPLED


class TestBuildExplicitParentContext:
    """#1789 review:bridge 模块 build_explicit_parent_context 父 flags/宽度校验。"""

    @staticmethod
    def test_valid_32_16_hex_builds_remote_parent():
        """合法 32/16 位 hex → 构造 remote 父 SpanContext(trace_id/span_id 正确)。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            build_explicit_parent_context,
        )
        from opentelemetry import trace as otel_trace

        trace_hex = "ffeeddccbbaa99887766554433221100"
        span_hex = "1122334455667788"
        ctx = build_explicit_parent_context(
            {"parent_trace_id": trace_hex, "parent_span_id": span_hex}
        )
        assert ctx is not None
        sc = otel_trace.get_current_span(ctx).get_span_context()
        assert sc.is_valid
        assert sc.is_remote
        assert sc.trace_id == int(trace_hex, 16)
        assert sc.span_id == int(span_hex, 16)

    @staticmethod
    def test_integer_id_accepted_not_misparsed_as_hex():
        """整数序列化值(如 123456789)兼容接受,trace_id = 整数值(非 str(int)+int(...,16) 误解析)。

        #1789 review:严格 hex 校验会静默丢弃非字符串父 ID,导致 manager 链路断根。改为
        _coerce_to_hex_id 把整数 format 成固定宽度 hex 字符串再校验——既防 str(int) +
        int(...,16) 把十进制字面量当十六进制误解析,又兼容 manager JSON 序列化整数下发。
        整数 123456789 → format(032x) = 000000000000000000000000075bcd15 → trace_id =
        0x75bcd15 = 123456789(正确,非误解析)。
        """
        from opentelemetry import trace as otel_trace
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            build_explicit_parent_context,
        )

        ctx = build_explicit_parent_context(
            {"parent_trace_id": 123456789, "parent_span_id": "1122334455667788"}
        )
        assert ctx is not None  # 整数兼容接受(不丢弃 manager 合法整数 ID)
        sc = otel_trace.get_current_span(ctx).get_span_context()
        assert sc.trace_id == 123456789  # 整数值正确转换,非 str(int)+int(16) 误解析

    @staticmethod
    def test_wrong_width_hex_rejected():
        """截断/补错的 hex(宽度不符 32/16)→ 拒绝 + None。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            build_explicit_parent_context,
        )

        # trace_id 31 位(截断)→ 拒绝
        ctx = build_explicit_parent_context(
            {"parent_trace_id": "ffeeddccbbaa9988776655443322110",
             "parent_span_id": "1122334455667788"}
        )
        assert ctx is None

    @staticmethod
    def test_all_zero_hex_rejected():
        """全 0 的 hex → 拒绝(INVALID_TRACE_ID/SPAN_ID)。"""
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            build_explicit_parent_context,
        )

        ctx = build_explicit_parent_context(
            {"parent_trace_id": "0" * 32, "parent_span_id": "0" * 16}
        )
        assert ctx is None

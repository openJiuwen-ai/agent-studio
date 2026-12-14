#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""OTel 链路"缺根"与"按 X-Request-Id 派生 trace_id"同时满足的契约测试 — #1789。

4 条契约:
① 无 traceparent 时根 Span 存在且 parent_span_id 为空(真实根,无悬空父)
② trace_id = 由 X-Request-Id 派生的值(32 hex 直用,否则 md5)
③ 有合法 traceparent 时沿用上游 trace_id 与父关系(父在上游,非悬空)
④ 采样率 0 时不被父 flags 绕过(真实根走 ParentBased 根采样器 → DROP)

用真实 SDK TracerProvider + RequestDerivedIdGenerator 验证,不 mock SDK 内部。
"""

from __future__ import annotations

import hashlib

from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
from starlette.responses import Response, StreamingResponse
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState

from agent_runtime.context.middleware import (
    RequestContextMiddleware,
    _extract_upstream_traceparent,
    _to_otel_trace_id,
    _write_trace_response_headers,
)
from agent_runtime.observability.otel_id_generator import (
    RequestDerivedIdGenerator,
    EntrySpanCaptureProcessor,
)
from agent_runtime.observability.otel_trace_context import (
    _request_derived_trace_id,
    clear_captured_entry_span_context,
    entry_capture_scope,
    get_captured_entry_span_context,
    is_derived_id_generator_active,
    reset_entry_capture_holder,
    reset_request_derived_trace_id,
    set_derived_id_generator_active,
    set_entry_capture_holder,
    set_request_derived_trace_id,
)


def _provider(rate: float, capture: bool = False) -> TracerProvider:
    """Build a real provider with RequestDerivedIdGenerator + ParentBased sampler."""
    provider = TracerProvider(
        sampler=ParentBasedTraceIdRatio(rate=rate),
        id_generator=RequestDerivedIdGenerator(),
    )
    if capture:
        provider.add_span_processor(EntrySpanCaptureProcessor())
    return provider


def _hex32(val: int) -> str:
    return format(val, "032x")


class TestRequestDerivedIdGenerator:
    @staticmethod
    def test_generate_trace_id_uses_derived_when_bound():
        derived = _to_otel_trace_id("my-req-id")
        token = set_request_derived_trace_id(derived)
        try:
            assert RequestDerivedIdGenerator().generate_trace_id() == derived
        finally:
            reset_request_derived_trace_id(token)

    @staticmethod
    def test_generate_trace_id_random_when_unbound():
        # No derived id bound → random, distinct across calls, non-zero
        g = RequestDerivedIdGenerator()
        a, b = g.generate_trace_id(), g.generate_trace_id()
        assert a != 0
        assert b != 0
        assert a != b

    @staticmethod
    def test_is_trace_id_random_false_when_derived_bound():
        token = set_request_derived_trace_id(_to_otel_trace_id("x"))
        try:
            assert RequestDerivedIdGenerator().is_trace_id_random() is False
        finally:
            reset_request_derived_trace_id(token)

    @staticmethod
    def test_is_trace_id_random_true_when_unbound():
        assert RequestDerivedIdGenerator().is_trace_id_random() is True

    @staticmethod
    def test_generate_span_id_always_random_nonzero():
        g = RequestDerivedIdGenerator()
        for _ in range(50):
            assert 0 < g.generate_span_id() < 2 ** 64

    @staticmethod
    def test_concurrent_contexts_isolated():
        # Two contexts each bind a different derived id; the generator reads
        # its own context's value when run inside that context.
        import contextvars

        ctx_a = contextvars.copy_context()
        ctx_b = contextvars.copy_context()

        val_a = _to_otel_trace_id("aaa")
        val_b = _to_otel_trace_id("bbb")

        def bind_and_read(value):
            tok = set_request_derived_trace_id(_to_otel_trace_id(value))
            try:
                return RequestDerivedIdGenerator().generate_trace_id()
            finally:
                reset_request_derived_trace_id(tok)

        assert ctx_a.run(bind_and_read, "aaa") == val_a
        assert ctx_b.run(bind_and_read, "bbb") == val_b
        # Outside any bound context, unbound (random) — not leaked from a or b
        assert _request_derived_trace_id.get() is None


class TestContractRootAndDerivedId:
    """契约 ①②:无 traceparent 时真实根(parent 空)+ trace_id=派生值。"""

    @staticmethod
    def test_contract1_root_span_has_empty_parent_without_traceparent():
        """① 无 traceparent 时根 Span parent_span_id 为空(真实根)。"""
        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("aabbccdd11223344556677889900ff00")
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root") as span:
                sc = span.get_span_context()
                assert sc.is_valid
                # 真实根:parent 为 None(无父)
                parent = getattr(span, "parent", "UNSET")
                assert parent is None, f"root span must have no parent, got {parent}"
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_contract2_trace_id_equals_derived_from_request_id():
        """② trace_id = X-Request-Id 派生值(32 hex 直用)。"""
        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        request_id = "aabbccdd11223344556677889900ff00"
        derived = _to_otel_trace_id(request_id)
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root") as span:
                assert span.get_span_context().trace_id == derived
                assert _hex32(span.get_span_context().trace_id) == request_id
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_contract2_trace_id_md5_derived_for_non_hex_request_id():
        """② 非 32 hex 时 trace_id = md5(X-Request-Id)。"""
        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        request_id = "mytest-trace-123456"
        derived = int(hashlib.md5(request_id.encode()).hexdigest(), 16)
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root") as span:
                assert span.get_span_context().trace_id == derived
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestQaResumeOverridesUpstreamAmbient:
    """#1789 复审警告1:QA 恢复段仅当 ambient 无效时覆盖(有上游保持继承)。"""

    @staticmethod
    def test_qa_resume_with_upstream_keeps_inheritance_not_override():
        """#1789 复审警告1:有上游 traceparent 时恢复段保持继承(不覆盖),与首段同 trace。

        调生产代码路径:真实 RequestContextMiddleware.dispatch(携带 traceparent,
        middleware attach 归一化后的上游 ambient)+ 真实 TracerProvider
        (RequestDerivedIdGenerator)。在 call_next 内复刻 workflow_runner QA 恢复段
        生产逻辑(set_request_derived_trace_id(saved)+ 仅当 ambient 无效时 attach
        INVALID 覆盖)。有上游 traceparent 时 ambient 有效 → 不覆盖 → 恢复段继承
        上游 trace_id + 父(与首段同 trace,避免无条件覆盖致两段拆成两条 trace 回归)。
        """
        import asyncio
        from unittest.mock import patch
        from starlette.requests import Request
        from opentelemetry import context as otel_context

        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        upstream_tid_hex = "ffeeddccbbaa99887766554433221100"
        upstream_tid = int(upstream_tid_hex, 16)
        upstream_sid = "1122334455667788"
        saved = _to_otel_trace_id("qa-resume-saved-id")
        assert saved != upstream_tid  # 两者不同才有意义

        captured = {}
        middleware = RequestContextMiddleware(app=lambda s, r, se: None)

        async def call_next(request):
            # call_next 内:复刻 workflow_runner QA 恢复段生产逻辑
            # set_request_derived_trace_id(saved)(生产:workflow_runner.py:509)
            derived_token = set_request_derived_trace_id(saved)
            # #1789 复审警告1:仅当当前 ambient 无效时才 attach INVALID 覆盖
            # (生产:workflow_runner.py:529-545);有上游 traceparent 时 ambient
            # 有效(middleware attach 归一化后上游)→ 不覆盖 → 继承上游。
            override_token = None
            _ambient = otel_trace.get_current_span(otel_context.get_current())
            if not _ambient.get_span_context().is_valid:
                invalid_ambient = NonRecordingSpan(
                    SpanContext(trace_id=0, span_id=0, is_remote=False,
                                trace_flags=TraceFlags(0), trace_state=TraceState())
                )
                override_token = otel_context.attach(
                    otel_trace.set_span_in_context(invalid_ambient)
                )
            try:
                with tracer.start_as_current_span("resume-root") as span:
                    sc = span.get_span_context()
                    captured["parent"] = getattr(span, "parent", "UNSET")
                    captured["trace_id"] = sc.trace_id
            finally:
                if override_token is not None:
                    otel_context.detach(override_token)
                reset_request_derived_trace_id(derived_token)
            return Response("ok")

        # 携带上游 traceparent(middleware attach 归一化后的上游 ambient)
        tp = f"00-{upstream_tid_hex}-{upstream_sid}-01"

        async def _recv():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        request = Request(
            {"type": "http", "method": "POST", "path": "/v1/orchestration/ir/execute",
             "headers": [(b"traceparent", tp.encode()), (b"x-request-id", format(saved, "032x").encode())]},
            receive=_recv,
        )

        async def _run():
            with patch("agent_runtime.context.middleware.settings") as s:
                s.otel.enabled = True
                s.otel.sample_rate = 1.0
                await middleware.dispatch(request, call_next)

        asyncio.run(_run())
        # 有上游 traceparent → ambient 有效 → 不覆盖 → 继承上游 trace_id(非 saved)
        assert captured["trace_id"] == upstream_tid
        assert captured["trace_id"] != saved
        # parent 是上游 remote span(非悬空,父在上游)
        parent = captured["parent"]
        assert parent is not None
        assert parent.is_remote is True
        assert parent.trace_id == upstream_tid
        provider.shutdown()

    @staticmethod
    def test_qa_resume_without_upstream_overrides_to_saved():
        """#1789:无上游 traceparent 时恢复段覆盖 ambient(无效)→ generator 用 saved(真实根)。

        无 traceparent → middleware 不 attach → ambient INVALID → 恢复段 attach INVALID
        覆盖(保险)→ generator 用 ContextVar saved → 真实根(parent=None)+ trace_id=saved。
        """
        import asyncio
        from unittest.mock import patch
        from starlette.requests import Request
        from opentelemetry import context as otel_context

        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        saved = _to_otel_trace_id("qa-resume-saved-id-no-upstream")
        saved_hex = format(saved, "032x")

        captured = {}
        middleware = RequestContextMiddleware(app=lambda s, r, se: None)

        async def call_next(request):
            derived_token = set_request_derived_trace_id(saved)
            override_token = None
            _ambient = otel_trace.get_current_span(otel_context.get_current())
            if not _ambient.get_span_context().is_valid:
                invalid_ambient = NonRecordingSpan(
                    SpanContext(trace_id=0, span_id=0, is_remote=False,
                                trace_flags=TraceFlags(0), trace_state=TraceState())
                )
                override_token = otel_context.attach(
                    otel_trace.set_span_in_context(invalid_ambient)
                )
            try:
                with tracer.start_as_current_span("resume-root") as span:
                    sc = span.get_span_context()
                    captured["parent"] = getattr(span, "parent", "UNSET")
                    captured["trace_id"] = sc.trace_id
            finally:
                if override_token is not None:
                    otel_context.detach(override_token)
                reset_request_derived_trace_id(derived_token)
            return Response("ok")

        async def _recv():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        request = Request(
            {"type": "http", "method": "POST", "path": "/v1/orchestration/ir/execute",
             "headers": [(b"x-request-id", saved_hex.encode())]},
            receive=_recv,
        )

        async def _run():
            with patch("agent_runtime.context.middleware.settings") as s:
                s.otel.enabled = True
                s.otel.sample_rate = 1.0
                await middleware.dispatch(request, call_next)

        asyncio.run(_run())
        # 无上游 → ambient INVALID → 覆盖 → generator saved → 真实根(parent=None)
        assert captured["parent"] is None
        assert captured["trace_id"] == saved
        provider.shutdown()


class TestContractUpstreamTraceparent:
    """契约 ③:有合法 traceparent 时沿用上游 trace_id 与父关系。"""

    @staticmethod
    def test_contract3_upstream_traceparent_inherited_as_parent():
        """③ 有 traceparent 时根 Span 沿用上游 trace_id + parent(父在上游,非悬空)。"""
        provider = _provider(rate=1.0)
        tracer = provider.get_tracer("test")
        upstream_trace_id = int("ffeeddccbbaa99887766554433221100", 16)
        upstream_span_id = int("1122334455667788", 16)
        upstream_sc = SpanContext(
            trace_id=upstream_trace_id,
            span_id=upstream_span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
            trace_state=TraceState(),
        )
        upstream_ctx = otel_trace.set_span_in_context(NonRecordingSpan(upstream_sc))

        with tracer.start_as_current_span("child", context=upstream_ctx) as span:
            sc = span.get_span_context()
            # 沿用上游 trace_id
            assert sc.trace_id == upstream_trace_id
            # parent 是上游 remote span(非悬空,父存在于上游)
            parent = getattr(span, "parent", None)
            assert parent is not None
            assert parent.span_id == upstream_span_id
            assert parent.is_remote is True
            assert parent.trace_id == upstream_trace_id
        provider.shutdown()


class TestContractSamplingNotBypassed:
    """契约 ④:采样率 0 时不被父 flags 绕过(真实根走根采样器 → DROP)。"""

    @staticmethod
    def test_contract4_rate_zero_drops_root_not_bypassed():
        """④ rate=0 + 无 traceparent → 真实根 DROP(NonRecordingSpan,未采样)。"""
        provider = _provider(rate=0.0)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("rate-zero-guard")
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root") as span:
                # rate=0 → 根采样器 DROP → 不记录(NonRecordingSpan)
                assert span.is_recording() is False
                # trace_id 仍为派生值(IdGenerator 在采样决策前已设 trace_id)
                assert span.get_span_context().trace_id == derived
                # 未采样 → trace_flags 无 SAMPLED(不被注入父 flags 绕过)
                assert int(span.get_span_context().trace_flags) & TraceFlags.SAMPLED == 0
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_contract4_upstream_sampled_bypasses_not_when_rate_zero():
        """#1789 评论2:有上游 traceparent(sampled=01)+ rate=0 → 归一化后未采样。

        SDK ParentBased 对 remote parent 用 remote_parent_sampled(默认 ALWAYS_ON),
        不经过 root TraceIdRatioBased(rate);若直接 attach 上游 flags(sampled=01),
        rate=0 被绕过。middleware 在 attach 前按 OTEL_SAMPLE_RATE 归一化上游 flags
        (rate<=0 清未采样),保证 rate=0 不被上游 flags 绕过(#1644/#1713 契约④)。
        """
        from unittest.mock import patch
        from starlette.requests import Request

        upstream_tid = "ffeeddccbbaa99887766554433221100"
        upstream_sid = "1122334455667788"
        # traceparent: sampled=01
        tp = f"00-{upstream_tid}-{upstream_sid}-01"

        async def _recv():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/v1/orchestration/ir/execute",
                "headers": [(b"traceparent", tp.encode())],
            },
            receive=_recv,
        )
        # rate=0 → 归一化后上游 flags 应清成未采样(无 SAMPLED)
        # patch 目标(#1789 review):_extract_upstream_traceparent 调
        # resolve_explicit_parent_trace_flags(函数内 from agent_runtime.common.config
        # import settings),故 patch agent_runtime.common.config.settings 有效;
        # 与 L254/L598 patch agent_runtime.context.middleware.settings(测 dispatch 的
        # enabled gate,middleware 用 from ...common.config import settings 绑定到
        # middleware 模块)不同——两者测不同函数读不同 settings 绑定,均有效。
        with patch("agent_runtime.common.config.settings") as s:
            s.otel.sample_rate = 0.0
            # 直接验证 patch 对 resolve_explicit_parent_trace_flags 生效(非假绿):
            # resolve 函数内 from agent_runtime.common.config import settings,
            # patch common.config.settings 后 resolve 读到 patch 值。
            from agent_runtime.observability.otel_explicit_parent_bridge import (
                resolve_explicit_parent_trace_flags,
            )

            direct_flags = resolve_explicit_parent_trace_flags(
                int(upstream_tid, 16), "01"
            )
            assert int(direct_flags) & TraceFlags.SAMPLED == 0, (
                "patch common.config.settings 对 resolve 无效(假绿)"
            )
            ctx = _extract_upstream_traceparent(request)
        assert ctx is not None
        sc = otel_trace.get_current_span(ctx).get_span_context()
        # 归一化后 trace_id 仍是上游(可检索),但 flags 无 SAMPLED(rate=0 不被绕过)
        assert sc.trace_id == int(upstream_tid, 16)
        assert int(sc.trace_flags) & TraceFlags.SAMPLED == 0

    @staticmethod
    def test_upstream_unsampled_preserved_not_overwritten_to_sampled():
        """#1789 Medium:上游 flags=00(未采样)+ rate>0 → 保持未采样,不改写 SAMPLED。

        违背 ParentBased remote_parent_not_sampled=ALWAYS_OFF 语义:上游明确未采样的
        Trace 不应被本地改写为 SAMPLED 导出。归一化用 resolve_explicit_parent_trace_flags:
        上游显式 flags=00 → 透传未采样(rate>0 时不强制清,尊重上游决策)。
        """
        from unittest.mock import patch
        from starlette.requests import Request

        upstream_tid = "ffeeddccbbaa99887766554433221100"
        upstream_sid = "1122334455667788"
        tp = f"00-{upstream_tid}-{upstream_sid}-00"  # flags=00(未采样)

        async def _recv():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        request = Request(
            {"type": "http", "method": "POST", "path": "/v1/orchestration/ir/execute",
             "headers": [(b"traceparent", tp.encode())]},
            receive=_recv,
        )
        # rate=1.0(>0)+ 上游 flags=00 → 归一化保持未采样(不改写 SAMPLED)
        # patch 目标同 L352(见该处注释):_extract_upstream_traceparent 调
        # resolve_explicit_parent_trace_flags(函数内 import common.config.settings)。
        with patch("agent_runtime.common.config.settings") as s:
            s.otel.sample_rate = 1.0
            # 直接验证 patch 对 resolve_explicit_parent_trace_flags 生效(非假绿):
            # rate=1.0 + 上游 flags=00 → resolve 透传未采样(尊重上游决策)。
            from agent_runtime.observability.otel_explicit_parent_bridge import (
                resolve_explicit_parent_trace_flags,
            )

            direct_flags = resolve_explicit_parent_trace_flags(
                int(upstream_tid, 16), "00"
            )
            assert int(direct_flags) & TraceFlags.SAMPLED == 0, (
                "patch common.config.settings 对 resolve 无效(假绿)"
            )
            ctx = _extract_upstream_traceparent(request)
        assert ctx is not None
        sc = otel_trace.get_current_span(ctx).get_span_context()
        assert sc.trace_id == int(upstream_tid, 16)
        # 上游未采样 → 保持未采样(不被本地 rate 改写为 SAMPLED)
        assert int(sc.trace_flags) & TraceFlags.SAMPLED == 0


class TestEntrySpanCaptureProcessor:
    """#1789 巡检测试用例。"""
    # EntrySpanCaptureProcessor 捕获本服务首个 Span 上下文(供响应头)。

    @staticmethod
    def test_captures_first_root_span_context():
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("capture-root-req")
        token = set_request_derived_trace_id(derived)
        try:
            with entry_capture_scope():  # on_start 需 holder 才能 record
                assert get_captured_entry_span_context() is None
                with tracer.start_as_current_span("root"):
                    captured = get_captured_entry_span_context()
                    assert captured is not None
                    assert captured.trace_id == derived
                # 捕获后 holder 仍持有入口上下文(供响应头读取)
                assert get_captured_entry_span_context() is not None
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_on_start_never_raises_on_bad_span():
        """on_start 不得抛出(span 创建热路径)。"""
        proc = EntrySpanCaptureProcessor()

        class _BadSpan:
            @staticmethod
            def get_span_context():
                raise RuntimeError("boom")

        # 不应抛出
        proc.on_start(_BadSpan(), parent_context=None)
        proc.shutdown()

    @staticmethod
    def test_first_span_captured_nested_children_do_not_overwrite():
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("skip-non-root")
        token = set_request_derived_trace_id(derived)
        try:
            with entry_capture_scope():
                with tracer.start_as_current_span("root"):
                    first = get_captured_entry_span_context()
                    # 已捕获首个入口 Span 后,嵌套子 Span 不覆盖
                    with tracer.start_as_current_span("child"):
                        assert get_captured_entry_span_context() is first
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestResponseHeaderConsistencyOnQaResume:
    """#1789 巡检测试用例。"""
    # #1789：QA 恢复覆盖派生 trace_id 后，响应头取实际根 trace_id（可检索）。 时序：call_next 前定格 
    # fallback（本次 request_id 派生）；call_next 内 QA 恢复 覆盖 derived ContextVar 为 saved_trace_id；根 Span 
    # trace_id = saved。捕获经 可变 holder 回传，X-OTel-Trace-Id 取捕获值（saved），非 fallback——客户端按 
    # 此头可检索恢复段 Trace（硬检索契约成立）。

    @staticmethod
    def test_response_header_matches_captured_root_not_fallback():
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        # 本次请求的 fallback（middleware call_next 前定格）
        fallback = _to_otel_trace_id("this-request-id")
        # QA 恢复在 call_next 内覆盖：复用上一次的 trace_id
        saved = _to_otel_trace_id("previous-saved-trace-id")
        assert fallback != saved  # 两者不同才有意义

        fallback_hex = format(fallback, "032x")

        class _Resp:

            def __init__(self):
                self.headers = {}

        # 模拟 middleware call_next 前先绑定 fallback（本请求派生值）
        fb_token = set_request_derived_trace_id(fallback)
        try:
            # call_next 内：QA 恢复覆盖 ContextVar 为 saved_trace_id
            resume_token = set_request_derived_trace_id(saved)
            try:
                with entry_capture_scope():  # 捕获经 holder 回传
                    with tracer.start_as_current_span("root"):
                        root_sc = get_captured_entry_span_context()
                        assert root_sc is not None
                        assert root_sc.trace_id == saved  # 根 = 覆盖后的值
                        # 写头：取捕获值（saved），非 fallback
                        resp = _Resp()
                        _write_trace_response_headers(resp, fallback_hex)
                        # X-OTel-Trace-Id = 实际根 trace_id（saved），可检索
                        assert resp.headers["X-OTel-Trace-Id"] == format(saved, "032x")
                        assert resp.headers["X-OTel-Trace-Id"] != fallback_hex
                        # traceresponse 与 X-OTel-Trace-Id 同源（同一 trace_id）
                        assert resp.headers["traceresponse"].startswith(
                            f"00-{format(saved, '032x')}-"
                        )
            finally:
                reset_request_derived_trace_id(resume_token)
        finally:
            reset_request_derived_trace_id(fb_token)
        provider.shutdown()

    @staticmethod
    def test_response_header_falls_back_when_no_captured_root():
        """无捕获根（未采样/无根 Span）时降级回 fallback，响应头总有值。"""
        fallback_hex = format(_to_otel_trace_id("no-capture-req"), "032x")
        # 无捕获（未创建任何根 Span，无 holder）→ get 返回 None
        assert get_captured_entry_span_context() is None

        class _Resp:

            def __init__(self):
                self.headers = {}

        resp = _Resp()
        _write_trace_response_headers(resp, fallback_hex)
        assert resp.headers["X-OTel-Trace-Id"] == fallback_hex
        assert "traceresponse" not in resp.headers  # 无真实根，不写 traceresponse

    @staticmethod
    def test_holder_reset_prevents_cross_request_leak():
        """#1789：holder token reset 防捕获泄漏给复用同一 task 的下一个请求。

        middleware 每个 request set 一个新 holder（token），finally reset 回 None；
        下一请求 get 不到上一请求的捕获。entry_capture_scope 复刻此生命周期。
        """
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        token = set_request_derived_trace_id(_to_otel_trace_id("leak-req1"))
        try:
            with entry_capture_scope():  # req1 holder
                with tracer.start_as_current_span("req1-root"):
                    assert get_captured_entry_span_context() is not None  # req1 捕获了根
            # req1 scope 退出 → holder reset 回 None（不泄漏给 req2）
            assert get_captured_entry_span_context() is None
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_streaming_qa_resume_known_limitation_uses_fallback():
        """#1789:流式(SSE)QA 恢复 X-OTel-Trace-Id 走 fallback(已知 Starlette 时序限制)。

        生产时序:record_effective_trace_id_hex(saved)在 run_streaming 生成器体内
        (workflow_runner.py:517),第一个 yield 前;但 StreamingResponse 的 body 是
        该生成器,Starlette BaseHTTPMiddleware 在 call_next 返回后(写头时)body 尚未
        消费,生成器未执行 → holder 空 → X-OTel-Trace-Id 走 fallback(本次 X-Request-Id
        派生),非 saved 派生。这是 Starlette BaseHTTPMiddleware + StreamingResponse 的
        固有时序限制(body 消费在响应头写出之后),holder 机制对非流式(run_blocking
        body 在 call_next 内消费)有效,对流式(QA 恢复段 record 在生成器体内)无效。

        已知限制:流式 QA 恢复的 X-OTel-Trace-Id 指向 fallback(本次 request_id 派生),
        非实际 saved 派生;按此头检索恢复段 Trace 为 0 条。非流式 QA 恢复不受影响(holder
        有效,X-OTel-Trace-Id = saved)。彻底修复需把 saved 读取 + record 提前到
        StreamingResponse 返回前(重构 server.py get_stream_result + workflow_runner),
        超出本 PR 范围。
        """
        import asyncio
        from unittest.mock import patch
        from starlette.requests import Request
        from agent_runtime.observability.otel_trace_context import (
            record_effective_trace_id_hex,
        )

        provider = _provider(rate=1.0, capture=True)
        provider.get_tracer("test")
        set_derived_id_generator_active(True)

        fallback = "aabbccdd11223344556677889900ff00"  # 本次 x-request-id(32hex 直用)
        saved_hex = "ffeeddccbbaa99887766554433221100"  # saved 派生 hex

        async def stream_handler(request):
            # 真复刻生产时序:record 在生成器 gen() 体内(第一个 yield 前),
            # 对应 workflow_runner.run_streaming 生成器体内 L517。
            async def gen():
                record_effective_trace_id_hex(saved_hex)
                yield b"chunk1"
                yield b"chunk2"

            return StreamingResponse(gen())

        middleware = RequestContextMiddleware(app=lambda s, r, se: None)

        async def call_next(request):
            async def _recv():
                return {"type": "http.request", "body": b"{}", "more_body": False}

            inner = Request(
                {"type": "http", "method": "POST",
                 "path": "/v1/orchestration/ir/execute",
                 "headers": [(b"x-request-id", fallback.encode())]},
                receive=_recv,
            )
            return await stream_handler(inner)

        async def _recv():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        request = Request(
            {"type": "http", "method": "POST", "path": "/v1/orchestration/ir/execute",
             "headers": [(b"x-request-id", fallback.encode())]},
            receive=_recv,
        )

        async def _run():
            with patch("agent_runtime.context.middleware.settings") as s:
                s.otel.enabled = True
                s.otel.sample_rate = 1.0
                response = await middleware.dispatch(request, call_next)
                return response

        response = asyncio.run(_run())
        # 未走异常收口(确为 StreamingResponse,非 err_response)
        assert isinstance(response, StreamingResponse), (
            f"走异常收口了,response={type(response).__name__}"
        )
        # 流式已知限制:X-OTel-Trace-Id = fallback(record 在 gen() 体内,body 消费时
        # 才执行,头已写完,holder 空)。非 saved 派生。
        assert response.headers["X-OTel-Trace-Id"] == fallback
        assert response.headers["X-OTel-Trace-Id"] != saved_hex
        # 流式 entry_sc None → 不写 traceresponse
        assert "traceresponse" not in response.headers
        provider.shutdown()

    @staticmethod
    def test_streaming_non_resume_falls_back_correctly():
        """#1789 warning1：非恢复流式(无 effective holder)走 fallback,且 fallback=实际根 trace_id。

        非恢复流式不 record_effective_trace_id_hex → holder 空 → 走 fallback(本次
        request_id 派生 = 实际根 trace_id,无上游时正确)。traceresponse 不写。
        """
        from agent_runtime.observability.otel_trace_context import (
            set_effective_trace_id_holder,
            reset_effective_trace_id_holder,
        )
        fallback_hex = format(_to_otel_trace_id("non-resume-stream-req"), "032x")

        class _Resp:

            def __init__(self):
                self.headers = {}

        eff_token = set_effective_trace_id_holder()  # 空 holder,无 record
        try:
            assert get_captured_entry_span_context() is None
            resp = _Resp()
            _write_trace_response_headers(resp, fallback_hex)
            assert resp.headers["X-OTel-Trace-Id"] == fallback_hex
            assert "traceresponse" not in resp.headers
        finally:
            reset_effective_trace_id_holder(eff_token)


class TestPostInitIdGeneratorMounting:
    """#1789 巡检测试用例。"""
    # #1789 巡检 P2：生产用 post-init 赋值挂载 id_generator（tracer.id_generator=...）， 与测试默认的 provider 
    # 级构造参数挂载等价——start_span 实时读 tracer.id_generator。 本类直接复刻生产挂载路径，防 SDK 未来把 
    # id_generator 改为 provider 级 property 时 生产静默失效而测试仍绿。

    @staticmethod
    def test_post_init_mount_takes_effect_for_root_span():
        # provider 不带 id_generator（用 SDK 默认 Random），事后挂到 tracer 实例
        provider = TracerProvider(sampler=ParentBasedTraceIdRatio(rate=1.0))
        tracer = provider.get_tracer("test")
        # 生产路径：post-init 赋值
        tracer.id_generator = RequestDerivedIdGenerator()

        derived = _to_otel_trace_id("postinit-mount-req")
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root") as span:
                sc = span.get_span_context()
                assert sc.trace_id == derived  # 挂载生效
                assert getattr(span, "parent", "UNSET") is None  # 真实根
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestDerivedTraceIdZeroGuard:
    """#1789 巡检 P3：generate_trace_id 派生分支与随机分支防御 0 值一致 （INVALID_TRACE_ID == 0）。"""

    @staticmethod
    def test_derived_zero_falls_back_to_nonzero():
        # 直接塞 0 进 ContextVar（模拟未来 _to_otel_trace_id 改动引入 0 值）
        token = set_request_derived_trace_id(0)
        try:
            tid = RequestDerivedIdGenerator().generate_trace_id()
            assert tid != 0  # 不得返回 INVALID_TRACE_ID
        finally:
            reset_request_derived_trace_id(token)


class TestProductionSpanProcessorMounting:
    """#1789 巡检测试用例。"""
    # #1789 巡检：生产用 tracer 级挂载（otel_tracer.span_processor.add_span_processor）， 与测试默认的 provider 
    # 级（provider.add_span_processor）等价——get_tracer 把 provider 的 _active_span_processor 透传给 
    # Tracer.span_processor，二者同一对象。本类直接复刻生产 挂载路径，验证 EntrySpanCaptureProcessor 真实挂载且 
    # on_start 真实触发（反驳 "span_processor 单数属性不存在导致永不挂载"的误判）。

    @staticmethod
    def test_tracer_level_mount_triggers_on_start():
        # provider 不带 capture（验证生产 tracer 级挂载，非 provider 级）
        provider = TracerProvider(sampler=ParentBasedTraceIdRatio(rate=1.0))
        tracer = provider.get_tracer("test")
        # 铁证：Tracer.span_processor 是 SynchronousMultiSpanProcessor（单数），有 add_span_processor
        assert hasattr(tracer, "span_processor")
        assert not hasattr(tracer, "span_processors")  # 复数属性不存在（误判来源）
        assert hasattr(tracer.span_processor, "add_span_processor")
        # 生产路径：tracer 级挂载 id_generator + span_processor（与 tracer_otel.py 一致）
        tracer.id_generator = RequestDerivedIdGenerator()
        tracer.span_processor.add_span_processor(EntrySpanCaptureProcessor())

        derived = _to_otel_trace_id("tracer-level-mount")
        token = set_request_derived_trace_id(derived)
        try:
            with entry_capture_scope():  # on_start 需 holder 才能 record
                assert get_captured_entry_span_context() is None  # 挂载前未捕获
                with tracer.start_as_current_span("root"):
                    # on_start 真实触发：入口 span 被捕获（反驳"永不挂载"）
                    captured = get_captured_entry_span_context()
                    assert captured is not None
                    assert captured.trace_id == derived
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestEntrySpanCaptureWithUpstream:
    """#1789 巡检测试用例。"""
    # #1789：有上游 traceparent 时本服务首个 Span 是入口子 Span（父在上游，非悬空）， EntrySpanCaptureProcessor 
    # 须捕获它——旧逻辑（parent valid 即跳过）致有上游时不捕获。 捕获经可变 holder 回传，响应头 traceresponse + 
    # X-OTel-Trace-Id 回写入口子 Span 上下文。

    @staticmethod
    def test_captures_entry_child_span_with_upstream_traceparent():
        provider = TracerProvider(
            sampler=ParentBasedTraceIdRatio(rate=1.0),
            id_generator=RequestDerivedIdGenerator(),
        )
        provider.add_span_processor(EntrySpanCaptureProcessor())
        tracer = provider.get_tracer("test")

        upstream_trace_id = int("ffeeddccbbaa99887766554433221100", 16)
        upstream_span_id = int("1122334455667788", 16)
        upstream_sc = SpanContext(
            trace_id=upstream_trace_id,
            span_id=upstream_span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
            trace_state=TraceState(),
        )
        upstream_ctx = otel_trace.set_span_in_context(NonRecordingSpan(upstream_sc))

        try:
            with entry_capture_scope():
                with tracer.start_as_current_span("entry", context=upstream_ctx) as span:
                    captured = get_captured_entry_span_context()
                    # 有上游：入口子 Span 被捕获（不再因 parent valid 跳过）
                    assert captured is not None
                    # 捕获的是本服务入口 Span（trace_id 沿用上游），非上游 NonRecordingSpan
                    assert captured.trace_id == upstream_trace_id
                    assert captured.span_id == span.get_span_context().span_id
                # 响应头回写：有上游也写 traceresponse（与 X-OTel-Trace-Id 同 trace_id）

                class _Resp:

                    def __init__(self):
                        self.headers = {}

                resp = _Resp()
                _write_trace_response_headers(resp, format(upstream_trace_id, "032x"))
                assert resp.headers["X-OTel-Trace-Id"] == format(upstream_trace_id, "032x")
                assert "traceresponse" in resp.headers  # 有上游也回写 traceresponse
                assert resp.headers["traceresponse"].startswith(
                    f"00-{format(upstream_trace_id, '032x')}-"
                )
        finally:
            pass
        provider.shutdown()


class TestChildTaskCapturePropagatesToParent:
    """#1789 巡检测试用例。"""
    # #1789：可变 holder 让子任务捕获回传父任务（Starlette BaseHTTPMiddleware 子任务模型）。 
    # 父任务（middleware）call_next 前 set holder；子任务（app）on_start 向 holder in-place append；父任务 
    # call_next 后读 holder → traceresponse + X-OTel-Trace-Id 取实际根 trace_id（可检索）。
    # 这是子→父回传的唯一通道（ContextVar .set 在子任务 不回传，in-place mutate 共享对象才回传）。

    @staticmethod
    def test_child_task_capture_propagates_to_parent_headers():
        import anyio

        provider = TracerProvider(
            sampler=ParentBasedTraceIdRatio(rate=1.0),
            id_generator=RequestDerivedIdGenerator(),
        )
        provider.add_span_processor(EntrySpanCaptureProcessor())
        tracer = provider.get_tracer("test")

        # 子任务（QA 恢复）覆盖 derived 为 saved；根 span trace_id = saved
        saved = _to_otel_trace_id("child-task-resume")
        # 父任务 fallback（本次 request_id 派生），与 saved 不同
        fallback = _to_otel_trace_id("this-request-id")
        assert fallback != saved
        fallback_hex = format(fallback, "032x")

        captured = {}

        async def child():
            # 子任务：模拟 app（openjiuwen handler）在 call_next 子任务内覆盖 derived + 创建根 span
            token = set_request_derived_trace_id(saved)
            try:
                with tracer.start_as_current_span("root"):
                    captured["child_captured"] = get_captured_entry_span_context()
            finally:
                reset_request_derived_trace_id(token)

        async def parent():
            # 父任务：模拟 middleware call_next 前 set holder + 绑定 fallback
            fb_token = set_request_derived_trace_id(fallback)
            holder_token = set_entry_capture_holder()
            try:
                async with anyio.create_task_group() as tg:
                    tg.start_soon(child)
                # 子任务结束后，父任务读 holder（经 in-place mutate 回传）
                captured["parent_captured"] = get_captured_entry_span_context()
                # 写响应头（用 fallback 作降级值，但应被 captured 覆盖）

                class _Resp:

                    def __init__(self):
                        self.headers = {}

                resp = _Resp()
                _write_trace_response_headers(resp, fallback_hex)
                captured["x_otel_trace_id"] = resp.headers.get("X-OTel-Trace-Id")
                captured["has_traceresponse"] = "traceresponse" in resp.headers
            finally:
                reset_entry_capture_holder(holder_token)
                reset_request_derived_trace_id(fb_token)

        anyio.run(parent)
        provider.shutdown()
        # 子任务内捕获了（同任务可见）
        assert captured["child_captured"] is not None
        # 父任务经可变 holder 读到子任务的捕获（in-place mutate 回传，非降级）
        assert captured["parent_captured"] is not None
        assert captured["parent_captured"].trace_id == saved
        # traceresponse 回写（捕获回传，非 None）
        assert captured["has_traceresponse"] is True
        # X-OTel-Trace-Id = 实际根 trace_id（saved），非 fallback——硬检索契约成立
        assert captured["x_otel_trace_id"] == format(saved, "032x")
        assert captured["x_otel_trace_id"] != fallback_hex


class TestUpstreamTracestatePreserved:
    """#1789 巡检测试用例。"""
    # #1789 巡检（跨服务传播完整性）：_extract_upstream_traceparent 须一并携带 tracestate，否则上游 vendor 
    # 采样/传播状态被丢弃。

    @staticmethod
    def _make_request(traceparent: str, tracestate: str | None):
        from unittest.mock import MagicMock

        req = MagicMock()
        headers = {"traceparent": traceparent}
        if tracestate is not None:
            headers["tracestate"] = tracestate
        # MagicMock headers.get 走 dict
        req.headers = headers
        return req

    @staticmethod
    def test_tracestate_carried_into_extracted_context():

        tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
        ts = "vendor1=value1,vendor2=value2"
        req = TestUpstreamTracestatePreserved._make_request(tp, ts)
        ctx = _extract_upstream_traceparent(req)
        assert ctx is not None
        sc = otel_trace.get_current_span(ctx).get_span_context()
        assert sc.is_valid
        assert sc.trace_id == int("0af7651916cd43dd8448eb211c80319c", 16)
        # tracestate 被携带（非空，含两个 vendor 条目）
        assert len(list(sc.trace_state)) == 2  # vendor1 + vendor2

    @staticmethod
    def test_absent_tracestate_still_extracts_traceparent():

        tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
        # 无 tracestate 头（W3C 允许缺失）
        req = TestUpstreamTracestatePreserved._make_request(tp, None)
        ctx = _extract_upstream_traceparent(req)
        assert ctx is not None
        sc = otel_trace.get_current_span(ctx).get_span_context()
        assert sc.is_valid
        assert len(list(sc.trace_state)) == 0  # 无 tracestate，空 trace_state


def _mock_request(headers: dict[str, str]):
    """构造 headers.get 走 dict 的最小 Request mock。"""
    from unittest.mock import MagicMock

    req = MagicMock()
    req.headers = headers
    return req


class TestUpstreamTraceparentMalformedDegrades:
    """#1789 巡检测试用例。"""
    # #1789 巡检（降级边界）：_extract_upstream_traceparent 对非法/截断/格式错误 的 traceparent 须降级返回 
    # None（走 X-Request-Id 派生根），不抛、不误用。

    @staticmethod
    def _extract(tp: str | None):

        headers = {}
        if tp is not None:
            headers["traceparent"] = tp
        return _extract_upstream_traceparent(_mock_request(headers))

    @staticmethod
    def test_missing_traceparent_returns_none():
        assert TestUpstreamTraceparentMalformedDegrades._extract(None) is None

    @staticmethod
    def test_empty_traceparent_returns_none():
        assert TestUpstreamTraceparentMalformedDegrades._extract("") is None

    @staticmethod
    def test_truncated_traceparent_returns_none():
        # 缺字段（不足 4 段）→ 传播器解析出 INVALID → 降级 None
        assert TestUpstreamTraceparentMalformedDegrades._extract(
            "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331"
        ) is None

    @staticmethod
    def test_extra_segments_returns_none():
        # 多余字段（5 段，W3C 只允许 4 段）→ 传播器解析出 INVALID → 降级 None
        assert TestUpstreamTraceparentMalformedDegrades._extract(
            "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01-extra"
        ) is None

    @staticmethod
    def test_all_zero_span_id_returns_none():
        # span_id 全 0 = INVALID_SPAN_ID → is_valid False → 降级 None
        assert TestUpstreamTraceparentMalformedDegrades._extract(
            "00-0af7651916cd43dd8448eb211c80319c-0000000000000000-01"
        ) is None


class TestWriteTraceHeadersEmptyFallback:
    """#1789 巡检测试用例。"""
    # #1789 巡检（降级边界）：_write_trace_response_headers 在 fallback 为空且 无捕获入口 Span 
    # 时不写任何头（不报错）。

    @staticmethod
    def test_empty_fallback_no_capture_writes_nothing():
        clear_captured_entry_span_context()
        assert get_captured_entry_span_context() is None

        class _Resp:

            def __init__(self):
                self.headers = {}

        resp = _Resp()
        # fallback 空字符串 + entry_sc None → 直接 return，不写任何头
        _write_trace_response_headers(resp, "")
        assert resp.headers == {}

    @staticmethod
    def test_empty_fallback_with_capture_writes_traceresponse():
        # 有捕获入口 Span 时，即使 fallback 空，也用捕获值写头
        provider = TracerProvider(
            sampler=ParentBasedTraceIdRatio(rate=1.0),
            id_generator=RequestDerivedIdGenerator(),
        )
        provider.add_span_processor(EntrySpanCaptureProcessor())
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("empty-fb-with-capture")
        token = set_request_derived_trace_id(derived)
        try:

            class _Resp:

                def __init__(self):
                    self.headers = {}

            with entry_capture_scope():  # on_start 需 holder 才能 record
                with tracer.start_as_current_span("root"):
                    # 此时 EntrySpanCaptureProcessor.on_start 已捕获入口 Span
                    resp = _Resp()
                    _write_trace_response_headers(resp, "")  # fallback 空
                    # 用捕获值写头（非空 fallback）
                    assert resp.headers["X-OTel-Trace-Id"] == format(derived, "032x")
                    assert "traceresponse" in resp.headers
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestMiddlewareExceptionPathHeaders:
    """#1789 巡检测试用例。"""
    # #1789 巡检（异常路径）：middleware dispatch 的 except Exception 分支也须 回写响应头（err_response），
    # 与成功路径一致。call_next 抛普通异常，验证收口 返回的 err_response 带 X-Request-Id + X-OTel-Trace-Id 
    # 头（OTel 启用时）。

    @staticmethod
    def test_exception_path_writes_x_request_id_and_trace_headers():
        import asyncio

        from agent_runtime.common.config import settings
        from starlette.requests import Request

        middleware = RequestContextMiddleware(app=lambda scope, receive, send: None)
        hex_trace_id = "11223344556677889900aabbccddeeff"

        async def call_next(request):
            # 模拟下游抛普通异常（触发 except Exception 收口）
            raise RuntimeError("downstream boom")

        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/v1/orchestration/ir/execute",
                "headers": [
                    (b"x-request-id", hex_trace_id.encode()),
                ],
            },
            # body receiver：dispatch 对 POST 会 await request.body()
            receive=_empty_body_receiver(),
        )

        # 开启 OTel + 置 derived-id-generator-active flag，让异常路径的
        # _write_trace_response_headers 也执行（middleware gate: enabled && active）
        prev_enabled = settings.otel.enabled
        prev_active = is_derived_id_generator_active()
        settings.otel.enabled = True
        set_derived_id_generator_active(True)
        try:

            async def _run():
                return await middleware.dispatch(request, call_next)

            # dispatch 捕获 RuntimeError → 返回 err_response（不向外抛）
            err_response = asyncio.run(_run())
        finally:
            settings.otel.enabled = prev_enabled
            set_derived_id_generator_active(prev_active)
        # 异常路径也回写 X-Request-Id（与成功路径一致）
        assert err_response.headers.get("X-Request-Id") == hex_trace_id
        # OTel 启用时 X-OTel-Trace-Id 也回写（走 fallback = X-Request-Id 派生值，
        # hex_trace_id 是 32 hex → 派生值即其 int，可检索；异常路径无捕获→fallback）
        assert err_response.headers.get("X-OTel-Trace-Id") == format(
            _to_otel_trace_id(hex_trace_id), "032x"
        )


def _empty_body_receiver():
    """ASGI receive callable returning an empty body then disconnect."""
    sent = {"body": False}

    async def receive():
        if not sent["body"]:
            sent["body"] = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    return receive


class TestDerivedIdGeneratorActiveFlag:
    """#1789 巡检测试用例。"""
    # #1789 巡检（挂载验证）：middleware 按 is_derived_id_generator_active() gate X-OTel-Trace-Id。挂载失败（flag 
    # False）→ 根 Span 用随机 trace_id → 抑制 header （不写误导值，提供失败信号）；挂载成功（flag True）→ 写头。

    @staticmethod
    def test_flag_false_suppresses_trace_headers():
        import asyncio

        from agent_runtime.common.config import settings
        from starlette.requests import Request

        middleware = RequestContextMiddleware(app=lambda scope, receive, send: None)
        hex_trace_id = "aabbccdd11223344556677889900ff00"

        async def call_next(request):
            return Response("ok")

        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/v1/orchestration/ir/execute",
                "headers": [(b"x-request-id", hex_trace_id.encode())],
            },
            receive=_empty_body_receiver(),
        )

        # OTel enabled 但 id_generator 未挂载（flag False）→ 抑制 X-OTel-Trace-Id
        prev_enabled = settings.otel.enabled
        prev_active = is_derived_id_generator_active()
        settings.otel.enabled = True
        set_derived_id_generator_active(False)
        try:

            async def _run():
                return await middleware.dispatch(request, call_next)

            response = asyncio.run(_run())
        finally:
            settings.otel.enabled = prev_enabled
            set_derived_id_generator_active(prev_active)
        # X-Request-Id 仍回写（与 OTel 挂载无关）
        assert response.headers.get("X-Request-Id") == hex_trace_id
        # flag False → 抑制 X-OTel-Trace-Id（不写误导的派生值；真实根用随机 trace_id）
        assert "X-OTel-Trace-Id" not in response.headers

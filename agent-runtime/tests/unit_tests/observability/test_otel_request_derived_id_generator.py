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
from unittest.mock import patch

from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags, TraceState
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

from agent_runtime.context.middleware import _to_otel_trace_id, _write_trace_response_headers
from agent_runtime.observability.otel_id_generator import (
    RequestDerivedIdGenerator,
    RootSpanCaptureProcessor,
)
from agent_runtime.observability.otel_trace_context import (
    _captured_root_span_context,
    _request_derived_trace_id,
    clear_captured_root_span_context,
    get_captured_root_span_context,
    reset_request_derived_trace_id,
    set_request_derived_trace_id,
)


def _provider(rate: float, capture: bool = False) -> TracerProvider:
    """Build a real provider with RequestDerivedIdGenerator + ParentBased sampler."""
    provider = TracerProvider(
        sampler=ParentBasedTraceIdRatio(rate=rate),
        id_generator=RequestDerivedIdGenerator(),
    )
    if capture:
        provider.add_span_processor(RootSpanCaptureProcessor())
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


class TestRootSpanCaptureProcessor:
    """RootSpanCaptureProcessor 捕获真实根 Span 上下文(供响应头)。"""

    @staticmethod
    def test_captures_first_root_span_context():
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("capture-root-req")
        assert get_captured_root_span_context() is None
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root"):
                captured = get_captured_root_span_context()
                assert captured is not None
                assert captured.trace_id == derived
            # 捕获后 contextvar 仍持有根上下文(供响应头读取)
            assert get_captured_root_span_context() is not None
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()

    @staticmethod
    def test_on_start_never_raises_on_bad_span():
        """on_start 不得抛出(span 创建热路径)。"""
        proc = RootSpanCaptureProcessor()

        class _BadSpan:
            def get_span_context(self):
                raise RuntimeError("boom")

        # 不应抛出
        proc.on_start(_BadSpan(), parent_context=None)
        proc.shutdown()

    @staticmethod
    def test_skips_non_root_span():
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        derived = _to_otel_trace_id("skip-non-root")
        token = set_request_derived_trace_id(derived)
        try:
            with tracer.start_as_current_span("root"):
                first = get_captured_root_span_context()
                # 子 span 不覆盖已捕获的根
                with tracer.start_as_current_span("child"):
                    assert get_captured_root_span_context() is first
        finally:
            reset_request_derived_trace_id(token)
        provider.shutdown()


class TestResponseHeaderConsistencyOnQaResume:
    """#1789 巡检 P1：QA 恢复覆盖派生 trace_id 后，响应头与实际根 trace_id 一致。

    复刻真实时序：middleware 在 call_next 前用本次 request_id 派生值定格
    fallback；call_next 内 QA 恢复用 saved_trace_id 覆盖 ContextVar；真实根
    Span 的 trace_id 由覆盖后的 ContextVar（saved_trace_id）决定。响应头
    X-OTel-Trace-Id 必须取实际根 trace_id（与 traceresponse 同源），而非
    call_next 前定格的 fallback——否则客户端拿 X-OTel-Trace-Id 检索不到 trace。
    """

    @staticmethod
    def test_response_header_matches_captured_root_not_fallback():
        clear_captured_root_span_context()  # 干净起点（防前测残留）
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
                with tracer.start_as_current_span("root"):
                    root_sc = get_captured_root_span_context()
                    assert root_sc is not None
                    assert root_sc.trace_id == saved  # 实际根 = 覆盖后的值
                    # call_next 后写响应头：以捕获的根为准，而非 fallback
                    resp = _Resp()
                    _write_trace_response_headers(resp, fallback_hex)
                    # X-OTel-Trace-Id = 实际根 trace_id（saved），不是 fallback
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
            clear_captured_root_span_context()  # 末尾清理，防泄漏给后续测试
        provider.shutdown()

    @staticmethod
    def test_response_header_falls_back_when_no_captured_root():
        """无捕获根（未采样/无根 Span）时降级回 fallback，响应头总有值。"""
        clear_captured_root_span_context()  # 干净起点：无任何捕获根
        fallback_hex = format(_to_otel_trace_id("no-capture-req"), "032x")
        # 无捕获根（未创建任何根 Span）
        assert get_captured_root_span_context() is None

        class _Resp:
            def __init__(self):
                self.headers = {}

        resp = _Resp()
        _write_trace_response_headers(resp, fallback_hex)
        assert resp.headers["X-OTel-Trace-Id"] == fallback_hex
        assert "traceresponse" not in resp.headers  # 无真实根，不写 traceresponse

    @staticmethod
    def test_clear_prevents_cross_request_leak():
        """#1789 巡检 P4：clear 防捕获根泄漏给复用同一 task 的下一个请求。

        processor 在 call_next 内 set 但无请求边界信号；middleware finally 须
        clear，否则复用同一 async task 的下一请求的 traceresponse 会回写上一
        请求的根 Span。
        """
        clear_captured_root_span_context()
        provider = _provider(rate=1.0, capture=True)
        tracer = provider.get_tracer("test")
        token = set_request_derived_trace_id(_to_otel_trace_id("leak-req1"))
        try:
            with tracer.start_as_current_span("req1-root"):
                assert get_captured_root_span_context() is not None  # req1 捕获了根
            # req1 结束但未 clear → 泄漏（复现 bug）
            assert get_captured_root_span_context() is not None
            # 模拟 middleware finally 的 clear：req2 不应再看到 req1 的根
            clear_captured_root_span_context()
            assert get_captured_root_span_context() is None  # 清理后干净
        finally:
            reset_request_derived_trace_id(token)
            clear_captured_root_span_context()
        provider.shutdown()


class TestPostInitIdGeneratorMounting:
    """#1789 巡检 P2：生产用 post-init 赋值挂载 id_generator（tracer.id_generator=...），
    与测试默认的 provider 级构造参数挂载等价——start_span 实时读 tracer.id_generator。
    本类直接复刻生产挂载路径，防 SDK 未来把 id_generator 改为 provider 级 property 时
    生产静默失效而测试仍绿。"""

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
    """#1789 巡检 P3：generate_trace_id 派生分支与随机分支防御 0 值一致
    （INVALID_TRACE_ID == 0）。"""

    @staticmethod
    def test_derived_zero_falls_back_to_nonzero():
        # 直接塞 0 进 ContextVar（模拟未来 _to_otel_trace_id 改动引入 0 值）
        token = set_request_derived_trace_id(0)
        try:
            tid = RequestDerivedIdGenerator().generate_trace_id()
            assert tid != 0  # 不得返回 INVALID_TRACE_ID
        finally:
            reset_request_derived_trace_id(token)

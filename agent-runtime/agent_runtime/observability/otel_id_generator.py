#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request-derived OTel trace_id generator + entry span capture — issue #1789.

Replaces the NonRecordingSpan ambient-parent injection that produced a
dangling parent_span_id (missing root). When no upstream W3C traceparent is
present, the OTel SDK creates a real root span with no parent;
``RequestDerivedIdGenerator`` feeds the X-Request-Id-derived trace_id into
that root via ``generate_trace_id()``, so the trace is retrievable by business
request id while the root span has an empty parent_span_id.

A ContextVar (in ``otel_trace_context.py``) carries the derived trace_id for
the duration of a request (set by the middleware / runner). When unset (no
request scope, e.g. a background task), ``generate_trace_id`` falls back to a
random id — the SDK default — so unrelated background spans still get fresh
trace ids.

``EntrySpanCaptureProcessor`` captures the first span this service creates per
request (a real root when no upstream traceparent is present, else the entry
child of the upstream) so the middleware can emit a ``traceresponse`` (real
span_id + sampled flags) and an accurate ``X-OTel-Trace-Id``. The capture uses
a mutable holder (set by the middleware in the parent task, mutated in place by
``on_start`` in the child task) so it propagates child→parent under Starlette's
``BaseHTTPMiddleware`` task-group model (a plain ContextVar ``set`` in the child
would not propagate back).

This module imports ``opentelemetry.sdk`` at module load; it is only imported
on the OTel setup path (``tracer_otel.setup_otel_tracer``), where the SDK is
guaranteed available (the openjiuwen tracer_otel extension requires it).
"""

from __future__ import annotations

import secrets

from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace.id_generator import IdGenerator

from agent_runtime.observability.otel_trace_context import (
    _request_derived_trace_id,
    record_entry_span_context,
)


class RequestDerivedIdGenerator(IdGenerator):
    """IdGenerator that honors a per-request derived trace_id for real roots.

    - ``generate_trace_id()``: returns the request-derived trace_id when one
      is bound (real root span for an HTTP/runner request); otherwise a fresh
      random id (SDK default for background/unscoped spans).
    - ``is_trace_id_random()``: False when a derived id is bound (deterministic
      — no W3C random-trace-id flag), True otherwise.
    - ``generate_span_id()``: always random — span ids are never derived.

    Concurrency: the generator is a singleton on the shared tracer, but it
    reads a ContextVar, so concurrent requests each see their own value.
    """

    def generate_trace_id(self) -> int:
        derived = _request_derived_trace_id.get()
        if derived is not None:
            # trace_id must be non-zero (INVALID_TRACE_ID == 0). _to_otel_trace_id
            # already guards 0, but defend here too so a future caller change can't
            # produce an INVALID trace_id via the derived branch (parity with the
            # random branch's `or 1`).
            return derived or 1
        # Fallback for unscoped/background spans: fresh random id (SDK default).
        trace_id = secrets.randbits(128)
        return trace_id or 1  # trace_id must be non-zero (INVALID_TRACE_ID == 0)

    def generate_span_id(self) -> int:
        span_id = secrets.randbits(64)
        while span_id == 0:  # span_id must be non-zero
            span_id = secrets.randbits(64)
        return span_id

    def is_trace_id_random(self) -> bool:
        # Deterministic when a derived trace_id is bound; random otherwise.
        return _request_derived_trace_id.get() is None


class EntrySpanCaptureProcessor(SpanProcessor):
    """Capture the first span this service creates per request (for response headers).

    Captures the first span whose ``on_start`` fires in a request scope — that
    is the entry span this service creates:

    - No upstream ``traceparent``: the SDK creates a real root (no valid
      parent) → this captures that root's context.
    - Upstream ``traceparent`` present: the SDK creates the entry span as a
      child of the upstream → this captures that child's context (the parent
      lives upstream, so the relationship is never dangling).

    The captured context lets the middleware emit a ``traceresponse`` (real
    span_id + sampled flags) and an accurate ``X-OTel-Trace-Id``. The capture
    propagates child→parent under Starlette ``BaseHTTPMiddleware``'s task-group
    model via a **mutable holder**: the middleware (parent task) sets a fresh
    ``list`` before ``call_next``; ``on_start`` (child task) appends to it in
    place; the parent reads it after ``call_next`` (a plain ContextVar ``set``
    in the child would not propagate back, so in-place mutation of the shared
    holder is used instead). See ``otel_trace_context.set_entry_capture_holder``.

    Runs on the span-creation hot path, so ``on_start`` MUST never raise — a
    failure only loses the captured context, never breaks tracing.

    Note: by capturing the *first* span seen, nested child spans created in the
    same request do not overwrite the entry span. Concurrency relies on the
    ContextVar: concurrent requests each get their own holder (set per request
    by the middleware).
    """

    def on_start(self, span, parent_context=None):  # noqa: D401
        try:
            # #1789 review:仅捕获 recording span。SDK 对 DROP 采样(rate=0/比例未命中)
            # 创建 NonRecordingSpan 不调 start(不触发 on_start),但加 is_recording 防御
            # SDK 版本差异 + 确保 traceresponse 只指向真实导出的 Span(不写永不导出的
            # 非 recording Span 的 span_id,避免误导下游以不存在的父续链)。
            if not span.is_recording():
                return
            # Capture the first span this service creates — do NOT skip on a
            # valid parent. With an upstream traceparent the entry span is a
            # child of the upstream (parent lives upstream, not dangling), and
            # its context is exactly what ``traceresponse`` should return.
            span_sc = span.get_span_context()
            if span_sc is not None and span_sc.is_valid:
                # record_entry_span_context mutates the shared holder in place
                # (no-op when no holder is bound, or when already captured).
                record_entry_span_context(span_sc)
        except Exception:  # noqa: BLE001 — never break span creation
            pass

    def on_end(self, span):  # noqa: D401
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Request-derived OTel trace_id generator + root capture — issue #1789.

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
span_id + sampled flags) **on a best-effort basis** (Starlette
``BaseHTTPMiddleware`` runs the app in a child task whose ContextVar writes
do not propagate back to the parent task that writes response headers, so in
the production path ``traceresponse`` is often absent; ``X-OTel-Trace-Id``
still works via the derived trace_id fallback).

This module imports ``opentelemetry.sdk`` at module load; it is only imported
on the OTel setup path (``tracer_otel.setup_otel_tracer``), where the SDK is
guaranteed available (the openjiuwen tracer_otel extension requires it).
"""

from __future__ import annotations

import secrets

from opentelemetry.sdk.trace import SpanProcessor
from opentelemetry.sdk.trace.id_generator import IdGenerator

from agent_runtime.observability.otel_trace_context import (
    _captured_entry_span_context,
    _request_derived_trace_id,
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
    span_id + sampled flags) **as a best-effort header, not a hard contract**
    (see middleware ``_write_trace_response_headers``): the capture is a
    ContextVar ``set`` in ``on_start``, which runs in Starlette
    ``BaseHTTPMiddleware``'s child task (the app runs in a separate task from
    the parent that writes response headers). ContextVar writes in a child
    task do not propagate back to the parent task, so in the Starlette
    production path the parent task reads ``None`` and ``traceresponse`` is
    not written. Streaming responses compound this: the root span is created
    only when the response body is consumed, after headers are written. In all
    these degraded cases ``X-OTel-Trace-Id`` still works (it falls back to the
    derived/derived-or-upstream trace_id, retrievable by business request id),
    only the precise span_id/flags in ``traceresponse`` are absent.

    Runs on the span-creation hot path, so ``on_start`` MUST never raise — a
    failure only loses the captured context, never breaks tracing.

    Note: by capturing the *first* span seen, nested child spans created in the
    same request do not overwrite the entry span. Concurrency relies on the
    ContextVar: concurrent requests each see their own (None until their entry
    span starts).
    """

    def on_start(self, span, parent_context=None):  # noqa: D401
        try:
            if _captured_entry_span_context.get() is not None:
                return  # already captured this request's entry span
            # Capture the first span this service creates — do NOT skip on a
            # valid parent. With an upstream traceparent the entry span is a
            # child of the upstream (parent lives upstream, not dangling), and
            # its context is exactly what ``traceresponse`` should return.
            span_sc = span.get_span_context()
            if span_sc is not None and span_sc.is_valid:
                _captured_entry_span_context.set(span_sc)
        except Exception:  # noqa: BLE001 — never break span creation
            pass

    def on_end(self, span):  # noqa: D401
        pass

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

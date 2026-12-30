#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-request OTel trace correlation channels — issue #1789.

This module holds the request-scoped state that decouples the OTel trace_id
control from the "real root" control:

- ``_request_derived_trace_id``: the X-Request-Id-derived 128-bit trace_id,
  bound for the duration of a request. ``RequestDerivedIdGenerator``
  (in ``otel_id_generator.py``) reads it so a real root span created with no
  upstream traceparent inherits the derived trace_id — retrievable by business
  request id, while the root span has no parent.

- ``_captured_entry_span_context``: a **mutable holder** (list) carrying the
  first span this service creates for a request (root when no upstream
  traceparent, else the entry child of the upstream). The middleware (parent
  task) sets a fresh ``[]`` before ``call_next``; ``EntrySpanCaptureProcessor``
  .on_start (child task) appends to it **in place**; the parent reads it after
  ``call_next`` to emit ``traceresponse`` + an accurate ``X-OTel-Trace-Id``.

  Why a mutable holder rather than a plain ContextVar ``set`` of the
  SpanContext: Starlette ``BaseHTTPMiddleware`` runs the app in a child task.
  A ContextVar ``set`` in the child task does NOT propagate back to the parent
  task that writes response headers — so a plain set/get would read ``None`` in
  the parent and ``traceresponse`` would never be written. A mutable holder
  works: the child task inherits the same list object (by reference) and mutates
  it in place; the parent, sharing that object, sees the mutation. This is the
  one channel that propagates child→parent under the task-group model.

- ``_derived_id_generator_active``: True once ``RequestDerivedIdGenerator`` is
  mounted on the active tracer (set by ``tracer_otel.setup_otel_tracer``). When
  False (mount failed / OTel disabled), the real root span uses a random
  trace_id, so an ``X-OTel-Trace-Id`` derived from the request id would be
  wrong — the middleware MUST NOT write it (avoids a false retrieval promise
  with no failure signal, #1789).

All request-scoped state is ContextVar-backed, so concurrent requests each see
their own value; values do not leak across requests (per-coroutine scope, plus
the parent resets the holder token per request). No ``opentelemetry.sdk`` import
here — only the base ``opentelemetry.trace`` types under TYPE_CHECKING — so
this module is safe to import even when the SDK is not installed.
"""

from __future__ import annotations

import contextlib
import contextvars
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from opentelemetry.trace import SpanContext

# Per-request derived trace_id (128-bit int). None outside a request scope.
_request_derived_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "agent_runtime_otel_request_derived_trace_id", default=None
)

# Per-request mutable holder for the captured entry span context (a list with
# at most one SpanContext). None outside a request scope (no holder set); a
# fresh [] is set per request by the middleware (parent task) and mutated in
# place by EntrySpanCaptureProcessor.on_start (child task).
_captured_entry_span_context: contextvars.ContextVar[list["SpanContext"] | None] = contextvars.ContextVar(
    "agent_runtime_otel_captured_entry_span_context", default=None
)

# Process-wide flag: True once RequestDerivedIdGenerator is mounted on the
# active tracer. Read by the middleware to decide whether X-OTel-Trace-Id is
# trustworthy (mount ok → real root trace_id == derived → header correct) or
# should be suppressed (mount failed → real root trace_id random → header
# would mislead, #1789).
_derived_id_generator_active: bool = False

# Per-request mutable holder for an effective trace_id hex (a list with at
# most one str). The middleware (parent task) sets a fresh [] before
# ``call_next``; the QA-resume path (child task, workflow_runner) appends the
# saved_trace_id-derived hex in place. NOTE (#1789 known limitation): this
# holder is effective only for NON-streaming (run_blocking consumes body in
# call_next). For streaming (SSE), record_effective_trace_id_hex runs inside
# the run_streaming generator, whose body is consumed AFTER call_next returns
# and response headers are written → the holder is still empty at write time
# → X-OTel-Trace-Id falls back to this-request X-Request-Id-derived, NOT the
# saved-derived actual trace_id. Fixing streaming requires moving saved-trace
# read + record before StreamingResponse construction (server.py refactor,
# tracked as a follow-up issue). Non-resume streaming leaves it empty →
# fallback applies (and the fallback == the real root trace_id, so
# X-OTel-Trace-Id stays correct).
_effective_trace_id_hex: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "agent_runtime_otel_effective_trace_id_hex", default=None
)


def set_request_derived_trace_id(trace_id_int: int) -> contextvars.Token:
    """Bind a derived trace_id to the current context; return a reset token.

    The token MUST be reset (``reset_request_derived_trace_id``) in the same
    scope's finally, restoring the caller's value (copy-on-write semantics).
    """
    return _request_derived_trace_id.set(trace_id_int)


def reset_request_derived_trace_id(token: contextvars.Token | None) -> None:
    """Reset the derived trace_id; pass the token from ``set_request_derived_trace_id``."""
    if token is not None:
        _request_derived_trace_id.reset(token)


# --- entry span capture (mutable holder, child→parent propagation) ---


def set_entry_capture_holder() -> contextvars.Token:
    """Parent task: set a fresh mutable holder before ``call_next``; return a reset token.

    The holder (a ``list``) is shared by reference with the child task that
    Starlette ``BaseHTTPMiddleware`` runs the app in (the child copies the
    context, inheriting the same list object). ``EntrySpanCaptureProcessor
    .on_start`` (child) appends to it in place; the parent reads it after
    ``call_next``. In-place mutation of a shared object is the one channel that
    propagates child→parent under the task-group model — a ContextVar ``set``
    in the child does NOT propagate back.

    The token MUST be reset (``reset_entry_capture_holder``) in the same
    scope's finally, restoring the caller's value (None by default) so a
    captured entry span never leaks into the next request on a reused task.
    """
    return _captured_entry_span_context.set([])


def reset_entry_capture_holder(token: contextvars.Token | None) -> None:
    """Parent task: reset the holder (end-of-request); pass the token from ``set_entry_capture_holder``."""
    if token is not None:
        _captured_entry_span_context.reset(token)


def record_entry_span_context(span_context: "SpanContext") -> None:
    """``on_start`` (child task): append the entry span context to the shared holder (in place).

    MUST mutate in place, never ``.set()`` — ``.set()`` in the child task would
    not propagate to the parent. No-op when no holder is bound (background span
    with no request scope) or when this request's entry span is already
    captured (first span wins; nested children do not overwrite).
    """
    holder = _captured_entry_span_context.get()
    if holder is None:
        return  # no request scope (background span) — nothing to record into
    if holder:
        return  # already captured this request's entry span
    holder.append(span_context)


def get_captured_entry_span_context() -> "SpanContext | None":
    """The entry span context captured for this request, if any (for response headers)."""
    holder = _captured_entry_span_context.get()
    return holder[0] if holder else None


def clear_captured_entry_span_context() -> None:
    """Clear the captured entry span context in place (cleanup / test reset, #1789).

    Clears the current holder's list in place (any task sharing the holder sees
    it emptied). No-op when no holder is bound. Prefer the token-based
    ``set_entry_capture_holder`` / ``reset_entry_capture_holder`` for request
    lifecycle; this is kept for ad-hoc cleanup (e.g. between test assertions).
    """
    holder = _captured_entry_span_context.get()
    if holder:
        holder.clear()


@contextlib.contextmanager
def entry_capture_scope():
    """Context manager: set a fresh holder, yield, reset (test convenience).

    Wraps span creation so ``EntrySpanCaptureProcessor.on_start`` has a holder
    to record into and ``get_captured_entry_span_context`` can read it back
    within the same task.
    """
    token = set_entry_capture_holder()
    try:
        yield
    finally:
        reset_entry_capture_holder(token)


# --- effective trace_id hex holder (QA-resume streaming, #1789 warning1) ---


def set_effective_trace_id_holder() -> contextvars.Token:
    """Parent task: set a fresh mutable holder before ``call_next``; return a reset token."""
    return _effective_trace_id_hex.set([])


def reset_effective_trace_id_holder(token: contextvars.Token | None) -> None:
    """Parent task: reset the holder (end-of-request)."""
    if token is not None:
        _effective_trace_id_hex.reset(token)


def record_effective_trace_id_hex(trace_id_hex: str) -> None:
    """Child task (QA-resume): append the effective trace_id hex to the shared holder (in place).

    Effective for NON-streaming (run_blocking consumes body in call_next, so
    the holder is read before reset). For streaming (SSE), this runs inside
    the run_streaming generator whose body is consumed AFTER call_next returns
    and response headers are written → the holder is still empty at write time
    → X-OTel-Trace-Id falls back to this-request-derived, NOT saved-derived
    (#1789 known limitation; fix needs server.py refactor, tracked as follow-up
    issue). No-op when no holder is bound.
    """
    holder = _effective_trace_id_hex.get()
    if holder is None:
        return
    if holder:
        return  # already recorded (first writer wins)
    holder.append(trace_id_hex)


def get_effective_trace_id_hex() -> str | None:
    """The effective trace_id hex for this request, if any (QA-resume override)."""
    holder = _effective_trace_id_hex.get()
    return holder[0] if holder else None


# --- derived id generator active flag (mount verification, #1789) ---


def is_derived_id_generator_active() -> bool:
    """True once ``RequestDerivedIdGenerator`` is mounted on the active tracer.

    The middleware consults this to decide whether ``X-OTel-Trace-Id`` is
    trustworthy. When False, the real root span uses a random trace_id, so the
    derived header would mislead — the middleware suppresses it.
    """
    return _derived_id_generator_active


def set_derived_id_generator_active(value: bool) -> None:
    """Set the mount-verified flag (called by ``tracer_otel.setup_otel_tracer``)."""
    global _derived_id_generator_active
    _derived_id_generator_active = value

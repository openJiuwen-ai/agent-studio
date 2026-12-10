#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-request OTel trace correlation channels — issue #1789.

This module holds the request-scoped ContextVars that decouple the OTel
trace_id control from the "real root" control:

- ``_request_derived_trace_id``: the X-Request-Id-derived 128-bit trace_id,
  bound for the duration of a request. ``RequestDerivedIdGenerator``
  (in ``otel_id_generator.py``) reads it so a real root span created with no
  upstream traceparent inherits the derived trace_id — retrievable by business
  request id, while the root span has no parent.

- ``_captured_entry_span_context``: the first span this service creates for
  a request (root when no upstream traceparent, else the entry child of the
  upstream). Captured by ``EntrySpanCaptureProcessor`` so the middleware can
  emit a ``traceresponse`` (real span_id + sampled flags) **on a best-effort
  basis** — Starlette ``BaseHTTPMiddleware`` runs the app in a child task, and
  ContextVar writes there do not propagate back to the parent task that writes
  response headers, so in the production path ``traceresponse`` is often absent;
  ``X-OTel-Trace-Id`` still works (falls back to the derived trace_id).

Both are ContextVars, so concurrent requests each see their own value; values
do not leak across requests (per-coroutine scope). No ``opentelemetry.sdk``
import here — only the base ``opentelemetry.trace`` types under TYPE_CHECKING —
so this module is safe to import even when the SDK is not installed.
"""

from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from opentelemetry.trace import SpanContext

# Per-request derived trace_id (128-bit int). None outside a request scope.
_request_derived_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "agent_runtime_otel_request_derived_trace_id", default=None
)

# Per-request captured entry span context (for response headers). None until
# the first span this service creates starts in this request scope.
_captured_entry_span_context: contextvars.ContextVar["SpanContext | None"] = contextvars.ContextVar(
    "agent_runtime_otel_captured_entry_span_context", default=None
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


def get_captured_entry_span_context() -> "SpanContext | None":
    """The entry span context captured for this request, if any (for response headers)."""
    return _captured_entry_span_context.get()


def clear_captured_entry_span_context() -> None:
    """Clear the captured entry span context (end-of-request cleanup, #1789).

    ``EntrySpanCaptureProcessor`` sets this per request but does not reset it
    (the processor has no request boundary signal). The middleware / runner
    MUST call this in their finally so a captured entry span never leaks into
    the next request sharing the same async task — without it, a reused task's
    second request would emit the first request's span in ``traceresponse``.

    Unlike the derived-trace_id reset, this is a plain ``set(None)`` (not
    token-based): the captured entry span has no producer token to restore,
    and the desired post-request state is unconditionally empty.
    """
    _captured_entry_span_context.set(None)

#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""Bridge openjiuwen ``_explicit_parent_context`` for #1713.

上游缺省 ``parent_trace_flags or "1"``（强制 SAMPLED）会让
``ParentBasedTraceIdRatio`` 在 ``OTEL_SAMPLE_RATE=0`` 时仍跟随父采样。
本桥在 setup 时覆写该函数：采样率 0 强制未采样；有真实 flags 则透传；
缺省时按 ``resolve_injected_trace_flags`` 决策。
"""

from __future__ import annotations

from agent_runtime.observability.otel_parent_flags import (
    _normalize_sample_rate,
    resolve_injected_trace_flags,
)
from openjiuwen.core.common.logging import workflow_logger as logger
from opentelemetry import trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags


def resolve_explicit_parent_trace_flags(
    trace_id: int, parent_trace_flags: str | None, sample_rate: float | None = None
) -> TraceFlags:
    """Decide TraceFlags for embedded-ref logical parents.

    - ``sample_rate <= 0`` → 未采样（验收：rate=0 不采）
    - 显式合法 flags → 透传真实采样位
    - 缺省/非法 → 按 ``OTEL_SAMPLE_RATE`` 对 ``trace_id`` 决策（禁止默认 SAMPLED）
    """
    if sample_rate is None:
        from agent_runtime.common.config import settings

        sample_rate = float(settings.otel.sample_rate)

    sample_rate = _normalize_sample_rate(sample_rate)

    if sample_rate <= 0.0:
        return TraceFlags(0x00)

    raw = None if parent_trace_flags is None else str(parent_trace_flags).strip()
    if raw:
        try:
            return TraceFlags(int(raw, 16) & TraceFlags.SAMPLED)
        except ValueError:
            pass
    return resolve_injected_trace_flags(trace_id, sample_rate=sample_rate)


def build_explicit_parent_context(instance_info: dict | None):
    """Studio 版 ``_explicit_parent_context``：不强制缺省 SAMPLED。"""
    info = instance_info or {}
    # #1789 review：严格校验 parent_trace_id/parent_span_id 为固定宽度小写 hex
    # （trace_id 32 位 / span_id 16 位，非 0），不匹配返回 None + warning。原 str() 强转
    # 整数会被 int(..., 16) 当十六进制误解析得到错误但数值在范围内的 id；截断/补错的
    # hex 只要能解析就通过校验，会构造不存在的父 → 悬空 parent_span_id（#1789/#1685 要
    # 消除的链路缺根症状）。固定宽度校验让数值/宽度错误显式失败，不静默通过。
    # 兼容 manager 下发整数（JSON 序列化值）：整数先 format 成固定宽度 hex 字符串再校验，
    # 既防 str(int) + int(...,16) 误解析，又不丢弃合法整数 ID（避免 manager 链路断根）。
    trace_hex = _coerce_to_hex_id(info.get("parent_trace_id"), 32)
    span_hex = _coerce_to_hex_id(info.get("parent_span_id"), 16)
    if not _is_valid_hex_id(trace_hex, 32) or not _is_valid_hex_id(span_hex, 16):
        logger.warning(
            "otel explicit-parent bridge skipped: invalid parent_trace_id/parent_span_id "
            "(trace_id=%r, span_id=%r); expected 32/16 lowercase hex, non-zero",
            info.get("parent_trace_id"), info.get("parent_span_id"),
        )
        return None
    trace_id = int(trace_hex, 16)
    span_id = int(span_hex, 16)

    flags = resolve_explicit_parent_trace_flags(
        trace_id, info.get("parent_trace_flags")
    )
    ctx = SpanContext(
        trace_id=trace_id,
        span_id=span_id,
        is_remote=True,
        trace_flags=flags,
    )
    return trace.set_span_in_context(NonRecordingSpan(ctx))


def _coerce_to_hex_id(value, width: int) -> str | None:
    """把 value 归一化为固定宽度小写 hex 字符串（#1789 review，兼容 manager 整数下发）。

    - ``int``：format 成 ``width`` 位 hex（manager JSON 序列化整数 → 合法 hex 字符串，
      避免 ``str(int)`` + ``int(..., 16)`` 把十进制字面量当十六进制误解析）。
    - ``str``：原样返回（已是 hex 字符串，由 ``_is_valid_hex_id`` 校验宽度/字符）。
    - 其它（None/bool/list…）：返回 None，由 ``_is_valid_hex_id`` 拒绝。
    """
    if isinstance(value, bool):  # bool 是 int 子类，单独拒绝
        return None
    if isinstance(value, int):
        try:
            return format(value, f"0{width}x")
        except (ValueError, OverflowError):
            return None
    if isinstance(value, str):
        return value
    return None


def _is_valid_hex_id(value, width: int) -> bool:
    """校验 value 为固定宽度小写 hex 字符串且数值非 0（#1789 review）。

    拒绝非字符串（整数经 ``_coerce_to_hex_id`` 归一化后传入）、长度不符、含非 hex
    字符、全 0 的值，避免 ``int(..., 16)`` 把十进制字面量或截断 hex 静默解析为错误但
    范围内的 id。
    """
    if not isinstance(value, str):
        return False
    if len(value) != width:
        return False
    try:
        num = int(value, 16)
    except ValueError:
        return False
    return num != 0


def install_explicit_parent_bridge() -> bool:
    """Monkey-patch openjiuwen handler if ``_explicit_parent_context`` exists.

    Returns True when patched; False when symbol absent (e.g. newer package
    without this helper) or import failed.
    """
    try:
        import openjiuwen.extensions.tracer_otel.handler as otel_handler
    except ImportError:
        logger.warning(
            "otel explicit-parent bridge skipped: tracer_otel.handler unavailable"
        )
        return False

    # 上游符号名以下划线开头；经模块 __dict__ / setattr 桥接，避免
    # otel_handler._xxx 点号访问触发 G.CLS.11。
    symbol = "_explicit_parent_context"
    handler_ns = getattr(otel_handler, "__dict__", {})
    if symbol not in handler_ns:
        logger.info(
            "otel explicit-parent bridge skipped: "
            "_explicit_parent_context not present in this openjiuwen build"
        )
        return False

    setattr(otel_handler, symbol, build_explicit_parent_context)
    logger.info(
        "otel explicit-parent bridge installed: "
        "embedded refs honor OTEL_SAMPLE_RATE (no default SAMPLED)"
    )
    return True

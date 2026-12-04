# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""指标采集工具（Issue #1475 上下文压缩基准）。

token 口径与 openjiuwen 字符估算一致：len(text) // 4（ASCII），消息级附加固定开销。
两次基准运行必须使用同一口径，结果才可比。
"""

import time
from typing import Any, Dict, Iterable, List, Optional

# 与 openjiuwen _count_single_message_tokens 的字符估算口径保持一致
_CHARS_PER_TOKEN = 4
_ROLE_OVERHEAD_TOKENS = 4


def estimate_tokens_text(text: str) -> int:
    if not text:
        return 0
    return max(1, len(text) // _CHARS_PER_TOKEN)


def estimate_tokens_messages(messages: Iterable[Dict[str, Any]]) -> int:
    total = 0
    for msg in messages:
        total += _ROLE_OVERHEAD_TOKENS
        content = msg.get("content") or ""
        if isinstance(content, str):
            total += estimate_tokens_text(content)
        else:
            total += estimate_tokens_text(str(content))
        function_call = msg.get("function_call")
        if function_call:
            total += estimate_tokens_text(str(function_call))
    return total


def base_message_texts(messages: Iterable[Any]) -> List[str]:
    """抽取 openjiuwen BaseMessage 的可检索文本（content + tool_calls 摘要）。"""
    texts: List[str] = []
    for msg in messages:
        content = getattr(msg, "content", "") or ""
        if isinstance(content, list):
            parts: List[str] = []
            for part in content:
                parts.append(str(part))
            content = " ".join(parts)
        texts.append(str(content))
        tool_calls = getattr(msg, "tool_calls", None)
        if tool_calls:
            call_summaries: List[Dict[str, Any]] = []
            for call in tool_calls:
                call_summaries.append({"name": call.name, "id": call.id})
            texts.append(str(call_summaries))
    return texts


def dict_message_texts(messages: Iterable[Dict[str, Any]]) -> List[str]:
    texts: List[str] = []
    for msg in messages:
        texts.append(str(msg.get("content") or ""))
    return texts


def retention_ratio(window_texts: List[str], sentinels: List[str]) -> float:
    """哨兵事实保留率：window_texts 中可检索到的哨兵占比。"""
    if not sentinels:
        return 1.0
    haystack = "\n".join(window_texts)
    hit = 0
    for sentinel in sentinels:
        if sentinel in haystack:
            hit += 1
    return hit / len(sentinels)


def rss_mb() -> Optional[float]:
    """进程 RSS（MB）；psutil 不可用时返回 None（不阻塞其余指标）。"""
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 2)
    except Exception:
        return None


class Timer:
    """毫秒级计时上下文。"""

    def __init__(self) -> None:
        self.ms: float = 0.0
        self._t0: float = 0.0

    def __enter__(self) -> "Timer":
        self._t0 = time.perf_counter()
        return self

    def __exit__(self, *args: Any) -> None:
        self.ms = round((time.perf_counter() - self._t0) * 1000, 3)


def summarize_rounds(per_round: List[Dict[str, Any]]) -> Dict[str, Any]:
    """汇总逐轮指标。"""
    if not per_round:
        return {}
    last = per_round[-1]

    def _values(key: str) -> List[Any]:
        """逐轮指标中该键的非 None 取值（显式循环，避免推导式）。"""
        values: List[Any] = []
        for record in per_round:
            value = record.get(key)
            if value is not None:
                values.append(value)
        return values

    def _avg(key: str) -> float:
        values = _values(key)
        return round(sum(values) / len(values), 3) if values else 0.0

    def _max(key: str) -> Any:
        values = _values(key)
        return max(values) if values else None

    rss_values = _values("rss_mb")
    return {
        "rounds": len(per_round),
        "window_total_tokens_max": _max("window_total_tokens"),
        "window_total_tokens_avg": _avg("window_total_tokens"),
        "window_total_tokens_last": last.get("window_total_tokens"),
        "window_messages_max": _max("window_messages"),
        "context_total_messages_last": last.get("context_total_messages"),
        "tool_tokens_last": last.get("window_tool_tokens"),
        "user_tokens_last": last.get("window_user_tokens"),
        "assistant_tokens_last": last.get("window_assistant_tokens"),
        "sentinel_retention_last": last.get("sentinel_retention"),
        "dropped_rounds_last": last.get("dropped_rounds"),
        "add_messages_latency_ms_max": _max("add_messages_latency_ms"),
        "get_window_latency_ms_max": _max("get_window_latency_ms"),
        "get_window_latency_ms_last": last.get("get_window_latency_ms"),
        "rss_mb_delta": (
            round(rss_values[-1] - rss_values[0], 2) if len(rss_values) >= 2 else None
        ),
    }

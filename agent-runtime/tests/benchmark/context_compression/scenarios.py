# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""确定性对话轮生成器（Issue #1475 上下文压缩基准）。

设计原则：
- 无随机性：所有内容由 round_idx 确定性推导，前后两次运行严格可比；
- token 可控：filler 文本按目标"估算 token"（len(text)//4）精确生成；
- 哨兵事实：每轮埋入唯一可检索事实，用于量化上下文"截断即丢失"程度。
"""

from typing import List, Dict, Any

# 固定词表（确定性填充用，勿改动——改动会导致前后两轮基准数据不可比）
_FILLER_WORDS = [
    "alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel",
    "india", "juliet", "kilo", "lima", "mike", "november", "oscar", "papa",
    "quebec", "romeo", "sierra", "tango", "uniform", "victor", "whiskey",
    "xray", "yankee", "zulu", "report", "analysis", "section", "module",
    "service", "cluster", "review", "summary", "detail", "record", "policy",
    "invoice", "deploy", "runtime", "message", "session", "context", "engine",
]

SCENARIOS = ("chat", "tool_light", "tool_heavy", "long_doc")

# 场景参数：每轮用户输入 / 每个工具结果 / 每轮工具调用次数 / 终答（均为估算 token）
SCENARIO_PARAMS = {
    "chat": {"user_tokens": 100, "tool_result_tokens": 0, "tool_calls": 0, "assistant_tokens": 200},
    "tool_light": {"user_tokens": 100, "tool_result_tokens": 500, "tool_calls": 1, "assistant_tokens": 200},
    "tool_heavy": {"user_tokens": 100, "tool_result_tokens": 3000, "tool_calls": 3, "assistant_tokens": 200},
    "long_doc": {"user_tokens": 100, "tool_result_tokens": 0, "tool_calls": 0, "assistant_tokens": 200},
}

LONG_DOC_TOKENS = 20000


def filler_text(target_tokens: int, seed: int) -> str:
    """按目标估算 token（len//4）确定性生成 ASCII 填充文本。"""
    if target_tokens <= 0:
        return ""
    target_chars = target_tokens * 4
    parts: List[str] = []
    total = 0
    idx = seed * 13
    while total < target_chars:
        word = _FILLER_WORDS[(idx * 7 + total) % len(_FILLER_WORDS)]
        parts.append(word)
        total += len(word) + 1
        idx += 1
    return " ".join(parts)


def sentinel_fact(round_idx: int) -> str:
    """第 round_idx 轮哨兵事实：内容唯一且可全文检索。"""
    return (
        f"[SENTINEL-R{round_idx:03d}] order ORD-2026-{round_idx:04d} "
        f"delivery date is 2026-12-{round_idx % 28 + 1:02d} "
        f"and owner is member-{round_idx % 7}."
    )


def _user_content(round_idx: int, params: Dict[str, Any]) -> str:
    return sentinel_fact(round_idx) + " " + filler_text(params["user_tokens"], round_idx)


def react_round_messages(scenario: str, round_idx: int) -> List[Any]:
    """生成 ReAct 管道一轮对话消息（openjiuwen BaseMessage 结构）。

    一轮 = user -> (assistant+tool_calls -> tool 结果)*k -> assistant 终答（无 tool_calls）。
    """
    from openjiuwen.core.foundation.llm import AssistantMessage, ToolMessage, UserMessage
    from openjiuwen.core.foundation.llm.schema.tool_call import ToolCall

    if scenario not in SCENARIO_PARAMS:
        raise ValueError(f"unknown scenario: {scenario}")
    params = SCENARIO_PARAMS[scenario]

    messages: List[Any] = []
    if scenario == "long_doc" and round_idx == 0:
        doc = (
            f"CONTRACT DOC {sentinel_fact(round_idx)} "
            f"{filler_text(LONG_DOC_TOKENS, round_idx)}"
        )
        messages.append(UserMessage(role="user", content=doc))
    else:
        messages.append(UserMessage(role="user", content=_user_content(round_idx, params)))

    tool_calls_num = params["tool_calls"]
    if tool_calls_num > 0:
        calls: List[Any] = []
        for i in range(tool_calls_num):
            calls.append(
                ToolCall(
                    id=f"call_r{round_idx:03d}_{i}",
                    type="function",
                    name=f"tool_{i}",
                    arguments='{"query": "review"}',
                )
            )
        messages.append(AssistantMessage(role="assistant", content="", tool_calls=calls))
        for call in calls:
            messages.append(
                ToolMessage(
                    role="tool",
                    tool_call_id=call.id,
                    name=call.name,
                    content=filler_text(params["tool_result_tokens"], round_idx * 10 + int(call.id[-1])),
                )
            )

    messages.append(
        AssistantMessage(
            role="assistant",
            content=f"[FINAL-R{round_idx:03d}] " + filler_text(params["assistant_tokens"], round_idx + 5),
        )
    )
    return messages


def controller_round_dicts(scenario: str, round_idx: int) -> List[Dict[str, Any]]:
    """生成 Controller 管道一轮对话消息（jiwen ConversationHistory dict 格式）。

    与 react_round_messages 内容同构，保证两条管道指标可比：
    - user -> assistant(function_call) -> tool 结果(k 条) -> assistant 终答
    - function 结果角色使用 controller 的 FUNCTION_ROLE("tool")
    """
    if scenario not in SCENARIO_PARAMS:
        raise ValueError(f"unknown scenario: {scenario}")
    params = SCENARIO_PARAMS[scenario]

    dicts: List[Dict[str, Any]] = []
    if scenario == "long_doc" and round_idx == 0:
        dicts.append(
            {
                "role": "user",
                "content": f"CONTRACT DOC {sentinel_fact(round_idx)} "
                f"{filler_text(LONG_DOC_TOKENS, round_idx)}",
            }
        )
    else:
        dicts.append({"role": "user", "content": _user_content(round_idx, params)})

    tool_calls_num = params["tool_calls"]
    if tool_calls_num > 0:
        function_call: List[Dict[str, Any]] = []
        for i in range(tool_calls_num):
            function_call.append(
                {
                    "name": f"tool_{i}",
                    "args": {"query": "review"},
                    "tool_call_id": f"call_r{round_idx:03d}_{i}",
                }
            )
        dicts.append({"role": "assistant", "content": "", "function_call": function_call})
        for call in function_call:
            dicts.append(
                {
                    "role": "tool",
                    "name": call["name"],
                    "content": filler_text(
                        params["tool_result_tokens"],
                        round_idx * 10 + int(str(call["tool_call_id"])[-1]),
                    ),
                    "tool_call_id": call["tool_call_id"],
                }
            )

    dicts.append(
        {
            "role": "assistant",
            "content": f"[FINAL-R{round_idx:03d}] "
            f"{filler_text(params['assistant_tokens'], round_idx + 5)}",
        }
    )
    return dicts

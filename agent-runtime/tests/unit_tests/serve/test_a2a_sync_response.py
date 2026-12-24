# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a._handle_sync_response 文本累加与终态帧对账单测。

覆盖评审建议（PR #2787）：MESSAGE 增量分片需累加；DONE 终态帧自带文本时
（完整答案 / 仅最后一个分片 / 新的尾部分片）不得丢字也不得重复。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agent_runtime.serve.apis.a2a import _handle_sync_response
from agent_runtime.serve.a2a.event_mapper import A2aEventMapper
from agent_runtime.serve.execution_events import ExecutionEventStream

REQUEST_ID = 7


def _stream(events):
    """构造携带预取事件列表的 ExecutionEventStream（dict 事件，无需 SSE 编码）。"""
    async def _iter():
        for event in events:
            yield event

    return ExecutionEventStream(body_iterator=_iter())


def _run(events) -> dict:
    """消费事件流并返回最终 JSON-RPC 帧。"""
    response = asyncio.run(
        _handle_sync_response(_stream(events), A2aEventMapper(task_id="task-1"), REQUEST_ID)
    )
    return json.loads(response.body)


def _artifact_text(frame: dict) -> str:
    return frame["result"]["artifact"]["parts"][0]["text"]


def _message(text: str) -> dict:
    return {"event": "MESSAGE", "data": {"text": text}}


@pytest.mark.parametrize(
    "done_event, expected",
    [
        ({"event": "DONE", "data": {}}, "Part1Part2"),  # 空 DONE：由累加文本合成终态帧
        ({"event": "DONE", "data": {"text": "Part1Part2"}}, "Part1Part2"),  # done 携带完整答案：不重复
        ({"event": "DONE", "data": {"text": "Part2"}}, "Part1Part2"),  # done 仅携带最后一个分片：不丢字
        ({"event": "DONE", "data": {"text": "Part3"}}, "Part1Part2Part3"),  # done 携带新的尾部分片：拼接
    ],
    ids=["empty_done", "done_full_answer", "done_last_fragment", "done_new_fragment"],
)
def test_sync_text_accumulation(done_event, expected):
    frame = _run([
        {"event": "START"},
        _message("Part1"),
        _message("Part2"),
        done_event,
    ])

    assert frame["id"] == REQUEST_ID
    assert frame["result"]["status"] == "COMPLETED"
    assert _artifact_text(frame) == expected


def test_sync_done_only_without_intermediate_text():
    """无中间分片、done 直接携带答案时，终态文本原样返回。"""
    frame = _run([
        {"event": "START"},
        {"event": "DONE", "data": {"text": "full answer"}},
    ])

    assert _artifact_text(frame) == "full answer"


def test_sync_missing_terminal_synthesizes_completed():
    """仅有中间分片、缺少终态事件时，按累加文本合成 COMPLETED 帧。"""
    frame = _run([
        {"event": "START"},
        _message("abc"),
    ])

    assert frame["id"] == REQUEST_ID
    assert frame["result"]["status"] == "COMPLETED"
    assert _artifact_text(frame) == "abc"


def test_sync_error_event_not_reconciled():
    """ERROR 终态帧携带 error 而非 artifact，中间文本不得拼入错误信息。"""
    frame = _run([
        {"event": "START"},
        _message("partial"),
        {"event": "ERROR", "data": {"message": "boom"}},
    ])

    assert frame["id"] == REQUEST_ID
    assert frame["error"]["message"] == "boom"
    assert "result" not in frame


def test_sync_done_text_disjoint_from_accumulated():
    """done 文本与累加文本无包含关系时直接拼接。"""
    frame = _run([
        {"event": "START"},
        _message("a"),
        {"event": "DONE", "data": {"text": "b"}},
    ])

    assert frame["result"]["status"] == "COMPLETED"
    assert _artifact_text(frame) == "ab"


def test_sync_structured_snapshot_not_stringified():
    """#1855：AGENT 链路的 answer 为消息对象列表时，不得把 repr 拼进最终文本。"""
    snapshot = [{"role": "assistant", "content": "Hi Lihua!"}]
    frame = _run([
        {"event": "START"},
        {"event": "MESSAGE", "data": {"text": "Hi Lihua!"}},
        {"event": "MESSAGE", "data": {"answer": snapshot}},
        {"event": "DONE", "data": {"answer": snapshot}},
    ])

    assert frame["id"] == REQUEST_ID
    assert _artifact_text(frame) == "Hi Lihua!"
    assert "[" not in _artifact_text(frame)


def test_sync_duplicate_terminal_events_single_response():
    """#1856：多个结束类事件携带相同文本时，终态帧只产出一次且文本不重复。"""
    frame = _run([
        {"event": "START"},
        _message("final"),
        {"event": "DONE", "data": {"text": "final"}},
        {"event": "workflow_end", "data": {"text": "final"}},
    ])

    assert frame["id"] == REQUEST_ID
    assert _artifact_text(frame) == "final"


def test_sync_questioner_should_interrupt_returns_input_required():
    """#1857：提问节点 message + should_interrupt=True → COMPLETED 终态帧带 input_required 标记。"""
    frame = _run([
        {"event": "START"},
        {"event": "message", "data": {"answer": "你的名字？", "should_interrupt": True}},
        {"event": "workflow_end", "data": {}},
    ])

    assert frame["id"] == REQUEST_ID
    assert frame["result"]["status"] == "COMPLETED"
    assert frame["result"]["artifact"]["metadata"] == {"input_required": True}
    assert _artifact_text(frame).startswith("你的名字？")

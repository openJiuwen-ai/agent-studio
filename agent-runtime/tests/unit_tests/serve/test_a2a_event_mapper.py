# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A2A event_mapper 协议帧契约单测。

覆盖评审警告（PR #2787）：
- 警告2: SUBMITTED 帧必须为 notification（无 id），仅终态帧带 id
- 警告3: _handle_sync_response 应从 result/params 两种帧提取文本
"""
from __future__ import annotations

from agent_runtime.serve.a2a.event_mapper import A2aEventMapper


def test_submitted_frame_is_notification_without_id():
    """SUBMITTED 帧必须为 notification 形态（无 id），避免与终态帧重复 id。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.make_task_submitted_frame()

    assert "id" not in frame, "SUBMITTED frame must NOT carry 'id' (notification form)"
    assert frame["jsonrpc"] == "2.0"
    assert frame["method"] == "notification"
    assert frame["params"]["id"] == "task-1"
    assert frame["params"]["status"] == "SUBMITTED"


def test_completed_frame_carries_id():
    """终态 COMPLETED 帧必须带 id，作为 JSON-RPC 响应。"""
    mapper = A2aEventMapper(task_id="task-1")
    mapper.make_task_submitted_frame()  # 先推进状态
    frame = mapper.make_completed_frame("done", request_id="req-1")

    assert frame["id"] == "req-1"
    assert frame["result"]["status"] == "COMPLETED"
    assert frame["result"]["artifact"]["parts"][0]["text"] == "done"


def test_failed_frame_carries_id():
    """终态 FAILED 帧必须带 id。"""
    mapper = A2aEventMapper(task_id="task-1")
    mapper.make_task_submitted_frame()
    frame = mapper.make_failed_frame("boom", request_id="req-1")

    assert frame["id"] == "req-1"
    assert frame["error"]["code"] == -32003


def test_artifact_update_frame_is_notification():
    """中间 MESSAGE 帧为 notification（无 id）。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.make_artifact_update_frame("hello")

    assert "id" not in frame
    assert frame["method"] == "notification"
    assert frame["params"]["artifact"]["parts"][0]["text"] == "hello"


def test_map_event_start_produces_notification():
    """START 事件映射为 SUBMITTED notification（非 response）。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event({"event": "START"}, request_id="req-1")

    assert frame is not None
    assert "id" not in frame, "START event must produce notification, not response"


def test_map_event_done_produces_response_with_id():
    """DONE 事件映射为 COMPLETED response（带 id）。"""
    mapper = A2aEventMapper(task_id="task-1")
    mapper.make_task_submitted_frame()  # 推进到 WORKING
    frame = mapper.map_event({"event": "DONE", "data": {"text": "result"}}, request_id="req-1")

    assert frame is not None
    assert frame["id"] == "req-1"
    assert frame["result"]["status"] == "COMPLETED"


def test_only_one_response_frame_per_request():
    """同一 request_id 的整条事件流中，只有终态帧带 id（SUBMITTED 不带）。"""
    mapper = A2aEventMapper(task_id="task-1")
    rid = "req-unique"
    frames_with_id = []

    # 模拟完整事件流
    for event in [
        {"event": "START"},
        {"event": "MESSAGE", "data": {"text": "partial"}},
        {"event": "MESSAGE", "data": {"text": "more"}},
        {"event": "DONE", "data": {"text": "final"}},
    ]:
        frame = mapper.map_event(event, request_id=rid)
        if frame and "id" in frame:
            frames_with_id.append(frame)

    # 只有终态 DONE 帧带 id
    assert len(frames_with_id) == 1, f"Expected exactly 1 frame with id, got {len(frames_with_id)}"
    assert frames_with_id[0]["result"]["status"] == "COMPLETED"


def test_empty_done_marks_terminal_without_frame():
    """空 DONE 事件标记终态但不产生帧，由调用方合成 COMPLETED。"""
    mapper = A2aEventMapper(task_id="task-1")
    mapper.make_task_submitted_frame()  # 推进到 WORKING

    # 产出中间文本
    frame = mapper.map_event({"event": "MESSAGE", "data": {"text": "partial"}}, request_id="req-1")
    assert frame is not None
    assert "id" not in frame  # notification

    # 空 DONE：标记终态，返回 None
    frame = mapper.map_event({"event": "DONE", "data": {}}, request_id="req-1")
    assert frame is None
    assert mapper.is_terminal() is True


# ── #1856 重复帧：SUBMITTED / 终态帧唯一 ─────────────────────────────────

def test_duplicate_start_events_emit_single_submitted():
    """成对出现的开始类事件（workflow_start + start）只产出一次 SUBMITTED。"""
    mapper = A2aEventMapper(task_id="task-1")
    submitted_frames = []
    for event in ({"event": "workflow_start"}, {"event": "start"}, {"event": "START"}):
        frame = mapper.map_event(event, request_id="req-1")
        if frame is not None:
            submitted_frames.append(frame)

    assert len(submitted_frames) == 1
    assert submitted_frames[0]["params"]["status"] == "SUBMITTED"


def test_duplicate_terminal_events_emit_single_terminal_frame():
    """多个携带文本的结束类事件只产出一次终态帧（issue #1856 的 COMPLETED 重复）。"""
    mapper = A2aEventMapper(task_id="task-1")
    mapper.map_event({"event": "START"}, request_id="req-1")
    terminal_events = (
        {"event": "DONE", "data": {"text": "final"}},
        {"event": "workflow_end", "data": {"text": "final"}},
        {"event": "workflow_finished", "data": {"text": "final"}},
    )
    frames_with_id = []
    for event in terminal_events:
        frame = mapper.map_event(event, request_id="req-1")
        if frame is not None and "id" in frame:
            frames_with_id.append(frame)

    assert len(frames_with_id) == 1
    assert frames_with_id[0]["result"]["artifact"]["parts"][0]["text"] == "final"


def test_events_after_terminal_frame_are_ignored():
    """终态帧产出后忽略晚到事件（含空 DONE），终态不被改写。"""
    mapper = A2aEventMapper(task_id="task-1")
    failed = mapper.map_event({"event": "ERROR", "data": {"message": "boom"}}, request_id="req-1")
    assert failed is not None
    assert failed["error"]["data"]["code"] == "TASK_FAILED"

    assert mapper.map_event({"event": "DONE", "data": {"text": "late"}}, request_id="req-1") is None
    assert mapper.map_event({"event": "end", "data": {}}, request_id="req-1") is None
    assert mapper.map_event({"event": "MESSAGE", "data": {"text": "late"}}, request_id="req-1") is None
    assert mapper.is_terminal() is True


def test_empty_terminal_event_does_not_block_later_text_terminal():
    """空终态事件只标记终态，不占用终态帧位：后续带文本的终态事件仍可产出帧。"""
    mapper = A2aEventMapper(task_id="task-1")
    assert mapper.map_event({"event": "end", "data": {}}, request_id="req-1") is None
    assert mapper.is_terminal() is True

    frame = mapper.map_event({"event": "DONE", "data": {"text": "final"}}, request_id="req-1")
    assert frame is not None
    assert frame["result"]["artifact"]["parts"][0]["text"] == "final"


# ── #1855 list repr 污染：非 str 文本不得 str() 化写入 artifact ───────────

def test_structured_message_content_is_not_stringified():
    """中间事件携带消息对象列表（全量快照）时跳过，不得把 Python repr 当文本累加。"""
    mapper = A2aEventMapper(task_id="task-1")
    snapshot = [{"role": "assistant", "content": "OK"}]

    assert mapper.map_event({"event": "MESSAGE", "data": {"answer": snapshot}}, request_id="req-1") is None
    assert mapper.map_event({"event": "MESSAGE", "data": {"message": {"role": "assistant", "content": "OK"}}},
                            request_id="req-1") is None
    assert mapper.map_event({"event": "MESSAGE", "data": {"text": 123}}, request_id="req-1") is None


def test_terminal_structured_content_is_extracted():
    """终态事件仅携带结构化消息时提取 content 作为最终文本。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event(
        {"event": "DONE", "data": {"answer": [{"role": "assistant", "content": "Hi Lihua!"}]}},
        request_id="req-1",
    )

    assert frame is not None
    assert frame["result"]["artifact"]["parts"][0]["text"] == "Hi Lihua!"


def test_terminal_malformed_structured_content_falls_back():
    """结构化内容无法提取文本时回退到其他文本字段 / 默认错误信息。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event(
        {"event": "DONE", "data": {"answer": [{"role": "assistant"}], "message": "fallback"}},
        request_id="req-1",
    )
    assert frame["result"]["artifact"]["parts"][0]["text"] == "fallback"

    mapper = A2aEventMapper(task_id="task-2")
    frame = mapper.map_event({"event": "ERROR", "data": {"message": {"role": "assistant"}}}, request_id="req-2")
    assert frame["error"]["message"] == "Internal error"


# ── #1857 提问器：should_interrupt 的 message 事件降级为 INPUT_REQUIRED ─────

def test_message_with_should_interrupt_emits_input_required_terminal():
    """chat 型工作流提问节点发 message + should_interrupt=True：产出带 input_required 标记的终态帧。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event(
        {"event": "message", "data": {"answer": "你的名字？", "should_interrupt": True}},
        request_id="req-1",
    )

    assert frame is not None
    assert frame["id"] == "req-1"
    assert frame["result"]["status"] == "COMPLETED"
    assert frame["result"]["artifact"]["metadata"] == {"input_required": True}
    assert frame["result"]["artifact"]["parts"][0]["text"].startswith("你的名字？")
    assert "需要补充输入" in frame["result"]["artifact"]["parts"][0]["text"]
    assert mapper.is_terminal() is True
    # 终态已产出：后续事件（如 workflow_end）不得再产出第二帧
    assert mapper.map_event({"event": "workflow_end", "data": {}}, request_id="req-1") is None


def test_message_without_should_interrupt_stays_intermediate():
    """普通 message 事件（should_interrupt 缺省/false）仍为 WORKING 中间帧。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event({"event": "message", "data": {"text": "partial", "should_interrupt": False}},
                             request_id="req-1")

    assert frame is not None
    assert "id" not in frame
    assert frame["params"]["status"] == "WORKING"


def test_waiting_user_input_frame_carries_input_required_metadata():
    """WAITING_USER_INPUT 降级帧同样携带 input_required 标记。"""
    mapper = A2aEventMapper(task_id="task-1")
    frame = mapper.map_event({"event": "WAITING_USER_INPUT", "data": {"text": "Q?"}}, request_id="req-1")

    assert frame["result"]["artifact"]["metadata"] == {"input_required": True}

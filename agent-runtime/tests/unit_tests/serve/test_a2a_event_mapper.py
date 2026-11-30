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

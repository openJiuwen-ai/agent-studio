# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a._parse_stream_event 协议解析单测。

覆盖评审建议（PR #2787）：dict / SSE bytes / str / 非法帧 的解析行为。
"""
from __future__ import annotations

import json

from agent_runtime.serve.apis.a2a import _parse_stream_event


def test_dict_chunk_passthrough():
    """dict 事件原样返回，不做二次解析。"""
    event = {"type": "node", "status": "running"}
    assert _parse_stream_event(event) is event


def test_sse_bytes_frame_parsed():
    """SSE bytes 帧（data: 前缀 + JSON）应剥去帧头并解析为 dict。"""
    frame = ("data: " + json.dumps({"type": "end", "status": "DONE"})).encode("utf-8")
    assert _parse_stream_event(frame) == {"type": "end", "status": "DONE"}


def test_plain_json_str_parsed():
    """不带 SSE 帧头的 JSON str 同样可解析。"""
    assert _parse_stream_event(json.dumps({"a": 1})) == {"a": 1}


def test_invalid_frames_return_none():
    """非法帧（非 JSON、非 dict JSON、非 UTF-8、不支持的类型、空帧）返回 None 由调用方跳过。"""
    assert _parse_stream_event(b"data: not-json") is None
    assert _parse_stream_event(b"data: [1, 2]") is None
    assert _parse_stream_event(b"\xff\xfe") is None
    assert _parse_stream_event(12345) is None
    assert _parse_stream_event("data: ") is None

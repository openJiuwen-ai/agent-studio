# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""HTTP 出口的帧编号/心跳注释帧不能被进程内解析链路当成非法帧丢掉（#1881）。"""

from agent_runtime.event_handler.event_handler import EventHandler
from agent_runtime.serve.apis.a2a import _parse_stream_event


class TestParseSseLineTolerant:
    """EventHandler.parse_sse_line：id:/event:/retry:/注释行一律跳过，只取 data:。"""

    @staticmethod
    def test_plain_frame_still_parsed():
        assert EventHandler.parse_sse_line(b'data: {"event":"message"}') == {
            "event": "message"
        }

    @staticmethod
    def test_frame_with_id_prefix_parsed():
        frame = b'id: 7\ndata: {"event":"message","data":{"answer":"hi"}}\n\n'
        assert EventHandler.parse_sse_line(frame) == {
            "event": "message",
            "data": {"answer": "hi"},
        }

    @staticmethod
    def test_heartbeat_comment_returns_none():
        assert EventHandler.parse_sse_line(b": keep-alive\n\n") is None

    @staticmethod
    def test_event_and_retry_fields_are_ignored():
        frame = b'event: message\nretry: 3000\ndata: {"event":"done"}\n\n'
        assert EventHandler.parse_sse_line(frame) == {"event": "done"}

    @staticmethod
    def test_multiline_data_is_joined():
        frame = b'id: 1\ndata: {"event":\ndata: "message"}\n\n'
        assert EventHandler.parse_sse_line(frame) == {"event": "message"}

    @staticmethod
    def test_non_json_payload_is_ignored():
        assert EventHandler.parse_sse_line(b"data: not-json") is None

    @staticmethod
    def test_payload_with_line_separator_chars_survives():
        """payload 里带 U+2028 时不能被当行分隔切开：serialize_sse 用 ensure_ascii=False。"""
        frame = 'id: 1\ndata: {"text":"a\u2028b\u2029c"}\n\n'.encode("utf-8")
        assert EventHandler.parse_sse_line(frame) == {"text": "a\u2028b\u2029c"}


class TestA2aStreamEventTolerant:
    """a2a 消费上游 StreamingResponse 时同样要容忍编号与心跳帧。"""

    @staticmethod
    def test_id_prefixed_chunk_parsed():
        assert _parse_stream_event(b'id: 3\ndata: {"event":"message"}\n\n') == {
            "event": "message"
        }

    @staticmethod
    def test_heartbeat_chunk_skipped():
        assert _parse_stream_event(b": keep-alive\n\n") is None

    @staticmethod
    def test_raw_json_chunk_still_supported():
        assert _parse_stream_event('{"event":"done"}') == {"event": "done"}

    @staticmethod
    def test_bad_json_returns_none():
        assert _parse_stream_event(b"data: not-json") is None

    @staticmethod
    def test_payload_with_line_separator_chars_survives():
        chunk = 'id: 2\ndata: {"text":"x\u2028y"}\n\n'.encode("utf-8")
        assert _parse_stream_event(chunk) == {"text": "x\u2028y"}

#  !/usr/bin/env python
#  -*- coding: UTF-8 -*-
#  Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""FlowRemoteAgent 组件单测。

背景: 远程智能体节点（低码调用远端 A2A Agent）在 ir_converter 路径上以
FlowRemoteAgent(configs, metadata=metadata) 构造，曾因 __init__ 不接受 kwargs 直接 TypeError。
本测试锁定构造契约、SSE 解析、输出映射与流式末帧行为。

测试覆盖:
1. 构造: 支持 metadata 关键字参数，contextId 存储键按 node_id 隔离。
2. 输入序列化: dict/list 转 JSON，None/空串跳过。
3. 输出映射: result（或第一个输出参数）与 taskId 的填充。
4. SSE 解析: 多行 data、事件边界、末尾无空行、非 JSON 跳过、非 2xx 报错。
5. 流式帧: 产出带 __stream_metadata__ 的字典帧，末帧 messages_type=finish，并写入末帧通道；
   远端未下发终态帧时兜底写入末帧通道。
6. 非流式调用: httpx 超时映射为 TIMEOUT_ERROR(102003)。
7. contextId: follow_lowcode 按节点隔离并在同一会话内复用，always_new 每次生成新值。
"""

# pylint: disable=protected-access  # 单测需直接调用组件内部方法（仓库既有惯例）

import functools

import httpx
import pytest

from jiuwen.extension.workflow.execution_session_ctx import get_stream_final_output
from jiuwen.extension.workflow_node import flow_remote_agent
from jiuwen.extension.workflow_node.flow_remote_agent import FlowRemoteAgent
from jiuwen.extension.workflow_node.utils import JiuWenBaseException, WorkflowMetadata

USER_FIELDS = "userFields"


def _artifact_event(text: str, artifact_id: str = "a1", append=None) -> str:
    artifact = {"artifactId": artifact_id, "parts": [{"kind": "text", "text": text}]}
    if append is not None:
        artifact["append"] = append
    return "data: %s\n\n" % _json(
        {
            "result": {
                "kind": "artifact-update",
                "taskId": "t1",
                "artifact": artifact,
            }
        }
    )


def _status_event(state: str, message: str = "") -> str:
    status = {"state": state}
    if message:
        status["message"] = {"parts": [{"kind": "text", "text": message}]}
    return "data: %s\n\n" % _json({"result": {"kind": "status-update", "taskId": "t1", "status": status}})


def _json(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)


def _component(outputs=None) -> FlowRemoteAgent:
    if outputs is None:
        outputs = [{"name": "result"}, {"name": "taskId"}]
    return FlowRemoteAgent({"userFields": {"outputs": outputs}})


class TestConstruction:
    @staticmethod
    def test_accepts_metadata_keyword_as_called_by_ir_converter():
        metadata = WorkflowMetadata(node_id="node-1", node_type="RemoteAgent", node_name="remote")
        component = FlowRemoteAgent({"id": "node-1"}, metadata=metadata)

        assert component._workflow_metadata is metadata
        assert component._context_storage_key().endswith(":node-1")

    @staticmethod
    def test_without_metadata_falls_back_to_conf_id():
        component = FlowRemoteAgent({"id": "node-2"})

        assert component._workflow_metadata is None
        assert component._context_storage_key().endswith(":node-2")


class TestInputsToParts:
    @staticmethod
    def test_dict_and_list_are_serialized_as_json():
        parts = _component()._inputs_to_parts(
            {"q": "hello", "n": 3, "d": {"a": 1}, "l": [1, 2], "none": None, "empty": ""}
        )

        texts = [p["text"] for p in parts]
        assert all(p["kind"] == "text" for p in parts)
        assert texts == ["hello", "3", '{"a": 1}', "[1, 2]"]

    @staticmethod
    def test_all_empty_inputs_yield_single_empty_part():
        assert _component()._inputs_to_parts({"x": None}) == [{"kind": "text", "text": ""}]


class TestBuildOutput:
    @staticmethod
    def test_fills_result_and_task_id():
        assert _component()._build_output("answer", "task-1") == {
            "result": "answer",
            "taskId": "task-1",
        }

    @staticmethod
    def test_falls_back_to_first_output():
        component = _component(outputs=[{"name": "custom"}])

        assert component._build_output("answer", "") == {"custom": "answer"}


class TestIterSseEvents:
    @pytest.fixture
    def mock_transport(self, monkeypatch):
        def _install(sse_text: str, status_code: int = 200):
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(status_code, text=sse_text, headers={"content-type": "text/event-stream"})

            transport = httpx.MockTransport(handler)
            monkeypatch.setattr(
                flow_remote_agent.httpx,
                "AsyncClient",
                functools.partial(httpx.AsyncClient, transport=transport),
            )

        return _install

    @pytest.mark.asyncio
    @staticmethod
    async def test_parses_events_boundaries_and_trailing_event(mock_transport):
        sse = (
            _artifact_event("He", append=True)
            + "data: not-json\n\n"
            + _artifact_event("llo", append=True)
            + _status_event("TASK_STATE_COMPLETED")  # 末尾无空行
        )
        mock_transport(sse)

        events = [e async for e in _component()._iter_sse_events("https://agent.example.com/a2a", {}, {}, 5)]

        assert [e["result"]["kind"] for e in events] == [
            "artifact-update",
            "artifact-update",
            "status-update",
        ]

    @pytest.mark.asyncio
    @staticmethod
    async def test_multiline_data_is_joined(mock_transport):
        sse = 'data: {"result":\ndata: {"kind": "status-update"}}\n\n'
        mock_transport(sse)

        events = [e async for e in _component()._iter_sse_events("https://agent.example.com/a2a", {}, {}, 5)]

        assert events == [{"result": {"kind": "status-update"}}]

    @pytest.mark.asyncio
    @staticmethod
    async def test_non_2xx_raises_business_error(mock_transport):
        mock_transport("unauthorized", status_code=401)

        with pytest.raises(JiuWenBaseException) as exc_info:
            async for _ in _component()._iter_sse_events("https://agent.example.com/a2a", {}, {}, 5):
                pass

        assert "[102002]" in str(exc_info.value)


@pytest.fixture
def patched_target(monkeypatch):
    monkeypatch.setattr(
        FlowRemoteAgent,
        "_resolve_target",
        lambda self, session, streaming=False: ("https://agent.example.com/a2a", {}),
    )
    monkeypatch.setattr(FlowRemoteAgent, "_resolve_context_id", lambda self, session: "ctx-1")
    monkeypatch.setattr(FlowRemoteAgent, "_build_jsonrpc_body", lambda self, **kwargs: {"jsonrpc": "2.0"})


class TestStream:
    @pytest.fixture
    def mock_transport(self, monkeypatch):
        def _install(sse_text: str):
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, text=sse_text, headers={"content-type": "text/event-stream"})

            monkeypatch.setattr(
                flow_remote_agent.httpx,
                "AsyncClient",
                functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
            )

        return _install

    @pytest.mark.asyncio
    @staticmethod
    async def test_yields_dict_frames_and_sets_final_output(patched_target, mock_transport):
        mock_transport(
            _artifact_event("He", append=True)
            + _artifact_event("llo", append=True)
            + _status_event("TASK_STATE_COMPLETED")
        )

        inputs = {USER_FIELDS: {"query": "hi"}}
        frames = [f async for f in _component().stream(inputs=inputs, session=None, context=None)]

        assert all(isinstance(f, dict) for f in frames)
        assert [f["__stream_metadata__"]["messages_type"] for f in frames] == ["streaming", "streaming", "finish"]
        # 中间帧必须是增量（End 节点会丢弃末帧、按增量拼接其余帧），只有末帧是聚合结果
        assert [f[USER_FIELDS]["result"] for f in frames] == ["He", "llo", "Hello"]
        assert frames[-1][USER_FIELDS] == {"result": "Hello", "taskId": "t1"}
        assert get_stream_final_output() == {USER_FIELDS: {"result": "Hello", "taskId": "t1"}}

    @pytest.mark.asyncio
    @staticmethod
    async def test_snapshot_artifact_replaces_instead_of_duplicating(patched_target, mock_transport):
        mock_transport(
            _artifact_event("Hel", append=True)
            + _artifact_event("Hello", append=False)  # 全量快照
            + _status_event("TASK_STATE_COMPLETED")
        )

        frames = [f async for f in _component().stream(inputs={USER_FIELDS: {}}, session=None, context=None)]

        # 快照只发相对上一累计新增的差值，不重复发送已有内容
        assert [f[USER_FIELDS]["result"] for f in frames] == ["Hel", "lo", "Hello"]
        assert get_stream_final_output()[USER_FIELDS]["result"] == "Hello"

    @pytest.mark.asyncio
    @staticmethod
    async def test_status_message_used_when_no_artifact(patched_target, mock_transport):
        mock_transport(_status_event("TASK_STATE_COMPLETED", message="done"))

        frames = [f async for f in _component().stream(inputs={USER_FIELDS: {}}, session=None, context=None)]

        assert len(frames) == 1
        assert frames[-1][USER_FIELDS] == {"result": "done", "taskId": "t1"}

    @pytest.mark.asyncio
    @staticmethod
    async def test_stream_without_completed_status_falls_back_to_last_artifact(patched_target, mock_transport):
        # 远端下发两段增量后直接关闭流，没有终态帧
        mock_transport(_artifact_event("He", append=True) + _artifact_event("llo", append=True))

        frames = [f async for f in _component().stream(inputs={USER_FIELDS: {}}, session=None, context=None)]

        # 兜底只写入末帧通道，不额外追加输出帧（避免正文重复）
        assert [f[USER_FIELDS]["result"] for f in frames] == ["He", "llo"]
        assert all(f["__stream_metadata__"]["messages_type"] == "streaming" for f in frames)
        assert get_stream_final_output() == {USER_FIELDS: {"result": "Hello", "taskId": "t1"}}


class TestInvoke:
    @pytest.fixture
    def timeout_transport(self, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("read timed out", request=request)

        monkeypatch.setattr(
            flow_remote_agent.httpx,
            "AsyncClient",
            functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(handler)),
        )

    @pytest.mark.asyncio
    @staticmethod
    async def test_non_streaming_timeout_maps_to_timeout_error(patched_target, timeout_transport):
        with pytest.raises(JiuWenBaseException) as exc_info:
            await _component().invoke(inputs={USER_FIELDS: {"query": "hi"}}, session=None, context=None)

        assert "[102003]" in str(exc_info.value)


class _FakeSession:
    """最小化的会话桩：只提供 global_state 读写，用于验证 contextId 的存储与复用"""

    def __init__(self):
        self._state = {}

    def get_global_state(self, key=None):
        return self._state.get(key) if key is not None else dict(self._state)

    def update_global_state(self, update):
        self._state.update(update)


class TestResolveContextId:
    @staticmethod
    def test_follow_lowcode_reuses_context_id_per_node():
        session = _FakeSession()
        node_a = FlowRemoteAgent({"id": "node-a"})
        node_b = FlowRemoteAgent({"id": "node-b"})

        first = node_a._resolve_context_id(session)
        second = node_a._resolve_context_id(session)
        other = node_b._resolve_context_id(session)

        # 同一节点在同一会话内复用 contextId；不同节点互不串用
        assert first == second
        assert first != other
        assert set(session.get_global_state()) == {node_a._context_storage_key(), node_b._context_storage_key()}

    @staticmethod
    def test_always_new_generates_fresh_context_id():
        session = _FakeSession()
        node = FlowRemoteAgent({"id": "node-c", "session_strategy": "always_new"})

        assert node._resolve_context_id(session) != node._resolve_context_id(session)
        assert session.get_global_state() == {}

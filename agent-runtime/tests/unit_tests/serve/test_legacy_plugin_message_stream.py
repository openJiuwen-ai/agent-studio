# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from types import SimpleNamespace

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.extension.workflow_node.flow_api import FlowApi
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.session.stream import BaseStreamMode
from openjiuwen.core.workflow import create_workflow_session


class _FakeApi:
    """插件工具替身：按批产出原始片段，不发起真实 API 调用。"""

    def __init__(self, fragments):
        self.params = []
        self.fragments = fragments

    def astream(self, inputs, **kwargs):
        async def responses():
            for fragment in self.fragments:
                yield SimpleNamespace(content=fragment)

        return responses()


@pytest.mark.asyncio
async def test_legacy_plugin_message_streams_only_deltas(monkeypatch):
    answers = [{"AIANSWER": "A"}, {"AIANSWER": "B"}]
    fragments = [json.dumps(answer) for answer in answers]
    plugin_final_outputs = []

    original_get_stream_output = FlowApi.get_stream_output

    def record_stream_output(self):
        result = original_get_stream_output(self)
        plugin_final_outputs.append(result)
        return result

    # 按名替换内部成员（G.CLS.11：不在类外直接访问受保护成员；monkeypatch 自动还原）。
    # 只把插件工具换成替身，_init_api 与 stream 保持真实实现。
    monkeypatch.setattr(FlowApi, "_build_api_from_ir", lambda self: _FakeApi(fragments))
    monkeypatch.setattr(FlowApi, "get_stream_output", record_stream_output)

    plugin_output = "${plugin.userFields.raw_output}"
    ir = {
        "workflowId": "legacy-plugin-message-stream",
        "components": [
            {"id": "start", "type": "jiuwen.start"},
            {
                "id": "plugin",
                "type": "jiuwen.plugin",
                "configs": {
                    "streaming": True,
                    "userFields": {"outputs": [{"id": "raw_output", "required": True}]},
                },
            },
            {
                "id": "message",
                "type": "jiuwen.message",
                "configs": {"template": "{{text}}"},
                "inputs": {"userFields": {"text": plugin_output}},
            },
            {
                "id": "end",
                "type": "jiuwen.end",
                "configs": {"responseTemplate": "{{result}}", "isStreamOut": False},
                "inputs": {"userFields": {"result": "${message.result}"}},
            },
        ],
        "connections": [
            {"source": {"componentId": source}, "target": {"componentId": target}}
            for source, target in [("start", "plugin"), ("plugin", "message"), ("message", "end")]
        ],
    }
    workflow = await IRConverter.async_ir_to_workflow(ir)
    chunks = []
    async for chunk in workflow.stream(
        {"query": "test"},
        create_workflow_session(session_id="legacy-plugin-message-stream"),
        stream_modes=[BaseStreamMode.OUTPUT, BaseStreamMode.CUSTOM],
    ):
        chunks.append(chunk)

    wrapper = WorkflowStreamDataWrapper()
    message_events = []
    for chunk in chunks:
        for event in wrapper.wrap_stream_data(chunk):
            if event["data"].get("node_id") == "message":
                message_events.append(event)
    assert [json.loads(event["data"]["answer"]) for event in message_events if event["event"] == "message"] == answers
    assert [event["data"]["answer"] for event in message_events if event["event"] == "message_end"] == [
        "".join(fragments)
    ]
    assert plugin_final_outputs == [{"userFields": {"raw_output": "".join(fragments)}}]
    assert [chunk.payload["answer"] for chunk in chunks if chunk.type == "workflow_final"] == [
        "".join(fragments)
    ]

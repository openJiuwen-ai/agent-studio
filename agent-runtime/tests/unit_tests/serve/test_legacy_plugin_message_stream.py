# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from types import SimpleNamespace

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.extension.workflow_node.flow_api import FlowApi
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.session.stream import BaseStreamMode
from openjiuwen.core.workflow import create_workflow_session


@pytest.mark.asyncio
async def test_legacy_plugin_message_streams_only_deltas(monkeypatch):
    answers = [{"AIANSWER": "A"}, {"AIANSWER": "B"}]
    fragments = [json.dumps(answer) for answer in answers]
    plugin_final_outputs = []

    async def plugin_responses():
        for fragment in fragments:
            yield SimpleNamespace(content=fragment)

    async def stream_plugin(self, inputs, session, context):
        async for frame in self._transform_async_stream_data(plugin_responses(), session):
            yield frame
        plugin_final_outputs.append(self.get_stream_output())

    monkeypatch.setattr(FlowApi, "_init_api", lambda self: None)
    monkeypatch.setattr(FlowApi, "stream", stream_plugin)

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
    chunks = [
        chunk
        async for chunk in workflow.stream(
            {"query": "test"},
            create_workflow_session(session_id="legacy-plugin-message-stream"),
            stream_modes=[BaseStreamMode.OUTPUT, BaseStreamMode.CUSTOM],
        )
    ]

    wrapper = WorkflowStreamDataWrapper()
    message_events = [
        event for chunk in chunks for event in wrapper.wrap_stream_data(chunk)
        if event["data"].get("node_id") == "message"
    ]
    assert [json.loads(event["data"]["answer"]) for event in message_events if event["event"] == "message"] == answers
    assert [event["data"]["answer"] for event in message_events if event["event"] == "message_end"] == [
        "".join(fragments)
    ]
    assert plugin_final_outputs == [{"userFields": {"raw_output": "".join(fragments)}}]
    assert [chunk.payload["answer"] for chunk in chunks if chunk.type == "workflow_final"] == [
        "".join(fragments)
    ]

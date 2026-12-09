# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from types import SimpleNamespace

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.extension.workflow_node.flow_api import RAW_OUTPUT_DELTA, FlowApi, strip_internal_delta
from jiuwen.serve.controllers.execution.ir_converter import IRConverter, _legacy_raw_output_ref_source
from openjiuwen.core.session.stream import BaseStreamMode
from openjiuwen.core.workflow import create_workflow_session

ANSWERS = [{"AIANSWER": "A"}, {"AIANSWER": "B"}]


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


def _install_fake_api(monkeypatch):
    """只把插件工具换成替身，_init_api 与 stream 保持真实实现；返回 (fragments, 插件累计输出列表)。"""
    fragments = [json.dumps(answer) for answer in ANSWERS]
    plugin_final_outputs = []
    original_get_stream_output = FlowApi.get_stream_output

    def record_stream_output(self):
        result = original_get_stream_output(self)
        plugin_final_outputs.append(result)
        return result

    # 按名替换内部成员（G.CLS.11：不在类外直接访问受保护成员；monkeypatch 自动还原）
    monkeypatch.setattr(FlowApi, "_build_api_from_ir", lambda self: _FakeApi(fragments))
    monkeypatch.setattr(FlowApi, "get_stream_output", record_stream_output)
    return fragments, plugin_final_outputs


def _plugin_component():
    return {
        "id": "plugin",
        "type": "jiuwen.plugin",
        "configs": {
            "streaming": True,
            "userFields": {"outputs": [{"id": "raw_output", "required": True}]},
        },
    }


def _connections(*pairs):
    return [
        {"source": {"componentId": source}, "target": {"componentId": target}}
        for source, target in pairs
    ]


async def _execute(ir, session_id):
    workflow = await IRConverter.async_ir_to_workflow(ir)
    chunks = []
    async for chunk in workflow.stream(
        {"query": "test"},
        create_workflow_session(session_id=session_id),
        stream_modes=[BaseStreamMode.OUTPUT, BaseStreamMode.CUSTOM],
    ):
        chunks.append(chunk)

    wrapper = WorkflowStreamDataWrapper()
    events = []
    for chunk in chunks:
        events.extend(wrapper.wrap_stream_data(chunk))
    return chunks, events


async def _run_workflow(monkeypatch, message_inputs, session_id):
    """运行"旧插件分两批输出 → Message → End"工作流，返回 (fragments, chunks, events, 插件累计输出)。"""
    fragments, plugin_final_outputs = _install_fake_api(monkeypatch)
    ir = {
        "workflowId": session_id,
        "components": [
            {"id": "start", "type": "jiuwen.start"},
            _plugin_component(),
            {
                "id": "message",
                "type": "jiuwen.message",
                "configs": {"template": "{{text}}"},
                "inputs": {"userFields": message_inputs},
            },
            {
                "id": "end",
                "type": "jiuwen.end",
                "configs": {"responseTemplate": "{{result}}", "isStreamOut": False},
                "inputs": {"userFields": {"result": "${message.result}"}},
            },
        ],
        "connections": _connections(("start", "plugin"), ("plugin", "message"), ("message", "end")),
    }
    chunks, events = await _execute(ir, session_id)
    return fragments, chunks, events, plugin_final_outputs


async def _run_stream_transform_workflow(monkeypatch, session_id):
    """运行"旧插件分两批输出 → StreamTransform 整帧读取 → End"工作流，返回 (fragments, chunks, events)。"""
    fragments, _ = _install_fake_api(monkeypatch)
    ir = {
        "workflowId": session_id,
        "components": [
            {"id": "start", "type": "jiuwen.start"},
            _plugin_component(),
            {
                "id": "transform",
                "type": "jiuwen.streamTransform",
                "configs": {
                    "transformer": {
                        "variables": [{"name": "src", "src_path": "."}],
                        "frame_template": {"frame": "{{src}}"},
                    },
                    "userFields": {"inputs": [{"id": "_input"}], "outputs": [{"id": "out"}]},
                },
                "inputs": {"userFields": {"_input": "${plugin}"}},
            },
            {
                "id": "end",
                "type": "jiuwen.end",
                "configs": {"responseTemplate": "{{result}}", "isStreamOut": False},
                "inputs": {"userFields": {"result": "${transform.out}"}},
            },
        ],
        "connections": _connections(("start", "plugin"), ("plugin", "transform"), ("transform", "end")),
    }
    chunks, events = await _execute(ir, session_id)
    return fragments, chunks, events


def _message_answers(events, event_name):
    answers = []
    for event in events:
        if event["event"] == event_name and event["data"].get("node_id") == "message":
            answers.append(event["data"]["answer"])
    return answers


def _workflow_final_answers(chunks):
    answers = []
    for chunk in chunks:
        if chunk.type == "workflow_final":
            answers.append(chunk.payload["answer"])
    return answers


def _assert_internal_field_absent(events):
    for event in events:
        assert RAW_OUTPUT_DELTA not in json.dumps(event, ensure_ascii=False, default=str)


@pytest.mark.parametrize(
    "reference,expected",
    [
        ("${plugin.userFields.raw_output}", "plugin"),
        ("${plugin.userFields['raw_output']}", "plugin"),
        # 全方括号写法分段相同；它们目前进不了改绑，因为流式选路按点号取源 ID（见 PR 说明）
        ("${plugin['userFields'].raw_output}", "plugin"),
        ("${plugin['userFields']['raw_output']}", "plugin"),
        ("${plugin.userFields.rawOutput}", None),
        ("${plugin.user_fields.raw_output}", None),
        ("${plugin}", None),
        ("${plugin.userFields.raw_output[${missing}]}", None),
        ("plugin.userFields.raw_output", None),
        (None, None),
    ],
)
def test_legacy_raw_output_ref_matcher(reference, expected):
    assert _legacy_raw_output_ref_source(reference) == expected


def test_strip_internal_delta_only_touches_stream_frames():
    frame = {
        "userFields": '{"AIANSWER": "A"}',
        "__stream_metadata__": {"messages_type": "streaming"},
        RAW_OUTPUT_DELTA: '{"AIANSWER": "A"}',
    }
    stripped = strip_internal_delta(frame)
    assert RAW_OUTPUT_DELTA not in stripped
    assert stripped["userFields"] == frame["userFields"]
    # 原帧不被改写
    assert RAW_OUTPUT_DELTA in frame
    # 普通业务字典即使两个键同时存在也原样返回
    for business in (
        {RAW_OUTPUT_DELTA: "business-value"},
        {"__stream_metadata__": "business", RAW_OUTPUT_DELTA: "business-value"},
        {"__stream_metadata__": {"node_id": "x"}, RAW_OUTPUT_DELTA: "business-value"},
    ):
        assert strip_internal_delta(business) is business
    assert strip_internal_delta("text") == "text"


@pytest.mark.asyncio
async def test_legacy_plugin_message_streams_only_deltas(monkeypatch):
    fragments, chunks, events, plugin_final_outputs = await _run_workflow(
        monkeypatch,
        {"text": "${plugin.userFields.raw_output}"},
        "legacy-plugin-message-stream",
    )

    assert [json.loads(answer) for answer in _message_answers(events, "message")] == ANSWERS
    assert _message_answers(events, "message_end") == ["".join(fragments)]
    assert plugin_final_outputs == [{"userFields": {"raw_output": "".join(fragments)}}]
    assert _workflow_final_answers(chunks) == ["".join(fragments)]
    _assert_internal_field_absent(events)


@pytest.mark.asyncio
async def test_legacy_plugin_message_streams_only_deltas_with_bracket_ref(monkeypatch):
    fragments, chunks, events, plugin_final_outputs = await _run_workflow(
        monkeypatch,
        {"text": "${plugin.userFields['raw_output']}"},
        "legacy-plugin-message-stream-bracket",
    )

    assert [json.loads(answer) for answer in _message_answers(events, "message")] == ANSWERS
    assert _message_answers(events, "message_end") == ["".join(fragments)]
    assert plugin_final_outputs == [{"userFields": {"raw_output": "".join(fragments)}}]
    assert _workflow_final_answers(chunks) == ["".join(fragments)]
    _assert_internal_field_absent(events)


@pytest.mark.asyncio
async def test_legacy_plugin_whole_frame_ref_hides_internal_delta_field(monkeypatch):
    fragments, chunks, events, _ = await _run_workflow(
        monkeypatch,
        {"text": "${plugin}", "raw": "${plugin.userFields.raw_output}"},
        "legacy-plugin-message-stream-whole-frame",
    )

    messages = _message_answers(events, "message")
    assert len(messages) == 3
    # 前两条是整帧引用：保持修复前的可见形状（userFields 为当前批次裸字符串 + 流元数据）
    for message, fragment in zip(messages[:2], fragments):
        assert f"'userFields': {fragment!r}" in message
        assert "'__stream_metadata__'" in message
    # 第三条来自结束帧的累计结果
    assert messages[2] == "".join(fragments)
    _assert_internal_field_absent(events)
    assert RAW_OUTPUT_DELTA not in "".join(_message_answers(events, "message_end"))
    assert RAW_OUTPUT_DELTA not in "".join(_workflow_final_answers(chunks))


@pytest.mark.asyncio
async def test_legacy_plugin_stream_transform_whole_frame_hides_internal_delta_field(monkeypatch):
    fragments, chunks, events = await _run_stream_transform_workflow(
        monkeypatch, "legacy-plugin-stream-transform-whole-frame"
    )

    # 确认用例确实走到了整帧读取：转换输出里带有当前批次的 userFields 与流元数据
    forwarded = []
    for event in events:
        answer = event["data"].get("answer")
        if isinstance(answer, dict) and isinstance(answer.get("frame"), dict):
            forwarded.append(answer["frame"])
    assert len(forwarded) >= len(fragments)
    assert fragments[0] in [frame.get("userFields") for frame in forwarded]
    for frame in forwarded:
        assert "__stream_metadata__" in frame
        assert RAW_OUTPUT_DELTA not in frame
    _assert_internal_field_absent(events)
    for chunk in chunks:
        payload = getattr(chunk, "payload", None)
        if payload is not None:
            assert RAW_OUTPUT_DELTA not in json.dumps(payload, ensure_ascii=False, default=str)

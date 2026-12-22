# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json
from types import SimpleNamespace

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.extension.workflow.execution_session_ctx import get_stream_final_output
from jiuwen.extension.workflow_node.end import End
from jiuwen.extension.workflow_node.flow_api import RAW_OUTPUT_DELTA, FlowApi, strip_internal_delta
from jiuwen.extension.workflow_node.flow_custom_api import FlowCustomApi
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


def _custom_plugin_component():
    return {
        "id": "plugin",
        "type": "jiuwen.plugin",
        "configs": {
            "callMode": "custom",
            "streaming": True,
            "userFields": {"outputs": [{"id": "raw_output", "required": True}]},
        },
    }


def _install_fake_custom_api(monkeypatch):
    """替换自定义调用插件（FlowCustomApi）的底层工具，保留真实流式处理。"""
    fragments = [json.dumps(answer) for answer in ANSWERS]
    plugin_final_outputs = []
    original_get_stream_output = FlowCustomApi.get_stream_output

    def record_stream_output(self):
        result = original_get_stream_output(self)
        plugin_final_outputs.append(result)
        return result

    monkeypatch.setattr(FlowCustomApi, "_build_api_from_ir", lambda self: _FakeApi(fragments))
    monkeypatch.setattr(FlowCustomApi, "get_stream_output", record_stream_output)
    return fragments, plugin_final_outputs


async def _run_custom_workflow(monkeypatch, message_inputs, session_id):
    """运行"自定义调用插件分两批输出 → Message → End"工作流。"""
    fragments, plugin_final_outputs = _install_fake_custom_api(monkeypatch)
    ir = {
        "workflowId": session_id,
        "components": [
            {"id": "start", "type": "jiuwen.start"},
            _custom_plugin_component(),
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


async def _run_streaming_end_workflow(monkeypatch, session_id):
    """运行"旧插件分两批输出 → 流式 End 整帧读取"工作流，返回 (fragments, chunks, events)。"""
    fragments, _ = _install_fake_api(monkeypatch)
    ir = {
        "workflowId": session_id,
        "components": [
            {"id": "start", "type": "jiuwen.start"},
            _plugin_component(),
            {
                "id": "end",
                "type": "jiuwen.end",
                "configs": {"responseTemplate": "{{result}}", "isStreamOut": True},
                "inputs": {"userFields": {"result": "${plugin.[whole]}"}},
            },
        ],
        "connections": _connections(("start", "plugin"), ("plugin", "end")),
    }
    chunks, events = await _execute(ir, session_id)
    return fragments, chunks, events


def _workflow_final_answers(chunks):
    answers = []
    for chunk in chunks:
        if chunk.type == "workflow_final":
            answers.append(chunk.payload["answer"])
    return answers


def _flow_api_frames(fragments):
    """构造旧插件的流式帧：增量帧带内部字段，结束帧不带。"""

    async def frames():
        for fragment in fragments:
            yield {
                "userFields": fragment,
                "__stream_metadata__": {
                    "node_id": "plugin",
                    "node_type": None,
                    "messages_type": "streaming",
                },
                RAW_OUTPUT_DELTA: fragment,
            }
        yield {
            "userFields": {"raw_output": "".join(fragments)},
            "__stream_metadata__": {
                "node_id": "plugin",
                "node_type": None,
                "messages_type": "finish",
            },
        }

    return frames()


def _end_session(written=None):
    from openjiuwen.core.session.internal.workflow import NodeSession, WorkflowSession
    from openjiuwen.core.session.node import Session as EngineSession

    workflow_session = WorkflowSession(workflow_id="test_wf", session_id="test_sess")
    session = EngineSession(NodeSession(workflow_session, "node_end", "End"), True)
    if written is not None:
        original_write = session.write_custom_stream

        async def record(schema):
            written.append(schema)
            await original_write(schema)

        session.write_custom_stream = record
    return session


def _string_frames(items):
    async def frames():
        for item in items:
            yield item

    return frames()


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
async def test_legacy_custom_plugin_message_streams_only_deltas(monkeypatch):
    """callMode=custom 的旧插件（FlowCustomApi）同样输出增量字段供 Message 绑定。"""
    fragments, chunks, events, plugin_final_outputs = await _run_custom_workflow(
        monkeypatch,
        {"text": "${plugin.userFields.raw_output}"},
        "legacy-custom-plugin-message-stream",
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
        if isinstance(answer, str):
            try:
                answer = json.loads(answer)
            except (ValueError, TypeError):
                pass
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


@pytest.mark.asyncio
async def test_legacy_plugin_streaming_end_whole_frame_hides_internal_delta_field(monkeypatch):
    fragments, chunks, events = await _run_streaming_end_workflow(
        monkeypatch, "legacy-plugin-streaming-end-whole-frame"
    )

    # 确认用例确实走到了整帧读取：逐帧 answer 是带 userFields 与流元数据的字典
    frames = [
        event["data"]["answer"]
        for event in events
        if event["event"] == "message" and isinstance(event["data"].get("answer"), dict)
    ]
    assert len(frames) == len(fragments)
    for frame, fragment in zip(frames, fragments):
        assert frame["userFields"] == fragment
        assert "__stream_metadata__" in frame
        assert RAW_OUTPUT_DELTA not in frame
    # 两类结束事件各恰好一个，答案是逐帧渲染的累计结果（顺序与内容都精确匹配）
    expected_answer = "".join(str(frame) for frame in frames)
    for event_name in ("message_end", "workflow_finished"):
        answers = [event["data"]["answer"] for event in events if event["event"] == event_name]
        assert answers == [expected_answer]
    # End 的最终输出
    assert _workflow_final_answers(chunks) == [expected_answer]
    _assert_internal_field_absent(events)
    for chunk in chunks:
        payload = getattr(chunk, "payload", None)
        if payload is not None:
            assert RAW_OUTPUT_DELTA not in json.dumps(payload, ensure_ascii=False, default=str)


@pytest.mark.asyncio
async def test_end_collect_with_template_hides_internal_delta_field():
    """非流式 End 的 collect 路径：整帧渲染进 answer 时不能带内部字段。"""
    fragments = [json.dumps(answer) for answer in ANSWERS]
    end = End({"name": "end", "outputMode": "direct", "responseTemplate": "{{result}}"})
    written = []

    result = await end.collect(
        {"userFields": {"result": _flow_api_frames(fragments)}}, _end_session(written), None
    )

    # 确认用例确实渲染了整帧：两批增量与流元数据都在答案里
    for fragment in fragments:
        assert fragment in result["answer"]
    assert "__stream_metadata__" in result["answer"]
    # 返回值、两个结束事件载荷与最终输出缓存都不带内部字段，且答案是同一份
    assert [schema.type for schema in written] == ["message_end", "workflow_end"]
    final_output = get_stream_final_output()
    assert final_output is not None
    assert [schema.data["answer"] for schema in written] == [result["answer"]] * 2
    assert final_output["answer"] == result["answer"]
    for payload in [result, *[schema.data for schema in written], final_output]:
        assert RAW_OUTPUT_DELTA not in json.dumps(payload, ensure_ascii=False, default=str)


@pytest.mark.asyncio
async def test_end_collect_keeps_shared_generator_alias_for_output_fields():
    """两个 #end_ 键共享同一生成器时，过滤包装不能破坏别名去重。"""
    end = End(None)
    shared = _string_frames(["one", "two"])

    result = await end.collect(
        {"userFields": {"#end_a": shared, "#end_b": shared}}, _end_session(), None
    )

    assert result["userFields"]["a"] == "onetwo"
    assert result["userFields"]["b"] == "onetwo"


@pytest.mark.asyncio
async def test_end_transform_shared_generator_hides_internal_delta_field():
    """多个键共享同一生成器实例时，任何键都不能绕过过滤。"""
    fragments = [json.dumps(answer) for answer in ANSWERS]
    end = End({"name": "end", "outputMode": "direct", "responseTemplate": "{{raw}}"})
    shared = _flow_api_frames(fragments)

    payloads = []
    async for chunk in end.transform(
        {"userFields": {"result": shared, "raw": shared, "#end_out": shared}},
        _end_session(),
        None,
    ):
        payloads.append(getattr(chunk, "payload", chunk))

    text = json.dumps(payloads, ensure_ascii=False, default=str)
    assert RAW_OUTPUT_DELTA not in text
    # 确认用例确实渲染了整帧：逐帧 answer 是带 userFields 与流元数据的字典
    frame_answers = [
        payload["answer"] for payload in payloads if isinstance(payload.get("answer"), dict)
    ]
    assert len(frame_answers) == len(fragments) + 1
    assert [frame["userFields"] for frame in frame_answers[:2]] == fragments
    assert all("__stream_metadata__" in frame for frame in frame_answers)
    # 结束帧恰好一条、内容正确，同样经过过滤，并进入累计答案
    finish_frame = frame_answers[-1]
    assert finish_frame["__stream_metadata__"]["messages_type"] == "finish"
    assert finish_frame["userFields"] == {"raw_output": "".join(fragments)}
    assert payloads[-1]["answer"] == "".join(str(frame) for frame in frame_answers)
    # #end_ 声明的输出由同一包装实例回填
    assert payloads[-1]["userFields"]["out"] == "".join(str(frame) for frame in frame_answers)

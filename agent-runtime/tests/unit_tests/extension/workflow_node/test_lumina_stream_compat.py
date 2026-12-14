# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression tests for subworkflow streams, card output and terminal trace handling."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.graph.vertex import Vertex
from openjiuwen.core.session.internal.workflow import NodeSession, WorkflowSession
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.stream.base import OutputSchema

from agent_runtime.event_handler.base.trace import Trace
from agent_runtime.event_handler.events.workflow_events import WorkflowEventsProcessor
from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.extension.workflow_node.end import End, get_output_data_with_metadata
from jiuwen.extension.workflow_node.flow_card import FlowCard, FlowCardConfig
from jiuwen.extension.workflow_node.sub_workflow import SubWorkflow

from .test_sub_workflow_stateless import (
    _conf,
    _FakeChildWorkflow,
    _inputs,
    _mock_session,
)


async def fragments():
    yield "A"
    yield "B"


@pytest.fixture
def card_session():
    session = MagicMock()
    session.get_component_id.return_value = "card"
    session.get_session_id.return_value = "session"
    session.get_env.return_value = 10
    session.write_custom_stream = AsyncMock()
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize("check", ["fields", "boundary"])
async def test_child_end(check):
    vertex = MagicMock()
    vertex.__trace_component_stream_output__ = AsyncMock()
    channel = (
        vertex._session.actor_manager.return_value.sub_workflow_stream.return_value
    )
    channel.send = AsyncMock()
    payload = get_output_data_with_metadata(
        "AB", node_id="child_end", node_type="jiuwen.end", outputs={"count": 0}
    )
    for index, kind in enumerate(("message_end", "workflow_end")):
        frame = OutputSchema(type=kind, index=index, payload=payload.copy())
        await Vertex._process_chunk(vertex, frame, True, index, True, None)
    chunks = [call.args[0] for call in channel.send.await_args_list]
    assert len(chunks) == 2
    component = SubWorkflow(_conf(), sub_workflow=_FakeChildWorkflow(chunks=chunks))
    results = [
        item async for item in component.stream(_inputs(), _mock_session(), None)
    ]
    if check == "fields":
        assert results[-1]["userFields"] == {"count": 0}
    else:
        assert not [item for item in results[:-1] if item.get("node_id") == "child_end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("summary", [True, False])
async def test_child_delta_with_or_without_summary(summary):
    chunks = [{"answer": "A"}, {"answer": "B"}]
    if summary:
        chunks.append({"answer": "AB", "node_type": "jiuwen.end"})
    component = SubWorkflow(_conf(), sub_workflow=_FakeChildWorkflow(chunks=chunks))
    results = [
        item async for item in component.stream(_inputs(), _mock_session(), None)
    ]
    assert results[-1]["responseContent"] == "AB"


def convert(wrapper, kind, data):
    return wrapper.wrap_stream_data(OutputSchema(type=kind, index=2, payload=data))


def test_terminal_trace():
    wrapper = WorkflowStreamDataWrapper(execution_id="e1", start_time=123)
    trace = Trace()
    events = convert(wrapper, "workflow_end", {"answer": "AB"})
    events += convert(
        wrapper, "workflow_final", {"answer": "AB", "user_fields": {"count": 0}}
    )
    assert [event["event"] for event in events] == ["workflow_finished"]
    WorkflowEventsProcessor.process_event(events[0], trace)
    assert (trace.dialogue_end, trace.end_time) == (True, events[0]["data"]["end_time"])


@pytest.mark.asyncio
async def test_card_collect(card_session):
    card = FlowCard(FlowCardConfig(template="Hi {{x}}"))
    result = await card.collect({"x": fragments()}, card_session, None)
    assert result["result"] == "Hi AB"
    assert [
        c.args[0].type for c in card_session.write_custom_stream.await_args_list
    ] == ["partial_content", "message_end"]


@pytest.mark.asyncio
async def test_card_nested_input(card_session):
    card = FlowCard(FlowCardConfig(template="Hi {{x}}"))
    result = await card.collect({"userFields": {"x": fragments()}}, card_session, None)
    assert result["result"] == "Hi AB"


@pytest.mark.asyncio
async def test_card_transform(card_session):
    card = FlowCard(FlowCardConfig(template="Hi {{x}}"))
    frames = [
        f.payload["response"]
        async for f in card.transform({"x": fragments()}, card_session, None)
    ]
    events = [
        call.args[0].type for call in card_session.write_custom_stream.await_args_list
    ]
    assert ("".join(frames), events.count("message_end")) == ("Hi AB", 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["stream", "transform"])
async def test_nested_end_preserves_deltas_without_replaying_summary(method):
    workflow = WorkflowSession(workflow_id="child", session_id="nested")
    parent = NodeSession(workflow, "sub", "SubWorkflow")
    session = Session(NodeSession(parent, "end", "End"), True)
    end = End({"responseTemplate": "Hi {{name}}"})
    inputs = {"name": "AB" if method == "stream" else fragments(), "count": 0}
    frames = [f async for f in getattr(end, method)(inputs, session, None)]
    assert [f.type for f in frames[-2:]] == ["message_end", "workflow_end"]
    component = SubWorkflow(
        _conf(), sub_workflow=_FakeChildWorkflow(chunks=[f.payload for f in frames])
    )
    outer = _mock_session()
    results = [item async for item in component.stream(_inputs(), outer, None)]
    assert "".join(item["answer"] for item in results[:-1]) == "Hi AB"
    assert all("__sub_end_delta" not in item for item in results)
    assert results[-1]["responseContent"] == "Hi AB"
    assert results[-1]["userFields"]["count"] == 0
    outer.write_custom_stream.assert_awaited_once()
    assert (
        outer.write_custom_stream.await_args.args[0].data["node_type"]
        == "jiuwen.workflowComposite"
    )


def test_waiting_trace_preserves_original_event():
    from agent_runtime.event_handler.base.enums import EventStatus

    trace = Trace(status=EventStatus.WAITING.value)
    event = {
        "event": "workflow_finished",
        "data": {"answer": "question", "end_time": 10},
    }
    assert WorkflowEventsProcessor.process_event(event, trace) is event
    assert trace.end_time is None and not trace.dialogue_end


@pytest.mark.asyncio
async def test_card_write_failure_does_not_replay(card_session):
    card_session.write_custom_stream.side_effect = RuntimeError("stream closed")
    card = FlowCard(FlowCardConfig(template="Hi {{x}}"))
    with pytest.raises(RuntimeError, match="stream closed"):
        async for _ in card.transform({"x": fragments()}, card_session, None):
            pytest.fail("unexpected fallback after write failure")
    card_session.write_custom_stream.assert_awaited_once()

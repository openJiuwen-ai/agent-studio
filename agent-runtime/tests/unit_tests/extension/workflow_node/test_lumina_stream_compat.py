# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Regression tests for subworkflow streams and card output."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.session.internal.workflow import NodeSession, WorkflowSession
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.stream.base import OutputSchema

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
    payload = get_output_data_with_metadata(
        "AB", node_id="child_end", node_type="jiuwen.end", outputs={"count": 0}
    )
    # 引擎对子图结束节点只把帧的 payload 送进子工作流流通道，帧类型不传；
    # 父图按此形状消费（agent-core Vertex 的子图结束分支）。
    chunks = [
        OutputSchema(type=kind, index=index, payload=payload.copy()).payload
        for index, kind in enumerate(("message_end", "workflow_end"))
    ]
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


@pytest.mark.asyncio
async def test_card_write_failure_does_not_replay(card_session):
    card_session.write_custom_stream.side_effect = RuntimeError("stream closed")
    card = FlowCard(FlowCardConfig(template="Hi {{x}}"))
    with pytest.raises(RuntimeError, match="stream closed"):
        async for _ in card.transform({"x": fragments()}, card_session, None):
            pytest.fail("unexpected fallback after write failure")
    card_session.write_custom_stream.assert_awaited_once()


@pytest.mark.asyncio
async def test_structured_card_stream_matches_terminal_event(card_session):
    card = FlowCard(FlowCardConfig(
        template="Hi {{x}}", enable_struct_message=True, struct_output_template="[{{_NODE_OUTPUT}}]"
    ))
    frames = [
        frame.payload["response"]
        async for frame in card.stream({"userFields": {"x": "A"}}, card_session, None)
    ]
    events = [call.args[0] for call in card_session.write_custom_stream.await_args_list]
    assert [event.type for event in events] == ["partial_content", "message_end"]
    assert "".join(frames) == events[0].data["answer"] == events[1].data["answer"] == "[Hi A]"

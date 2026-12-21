from unittest.mock import AsyncMock

import pytest

from jiuwen.orchestration.flow.components.flow_card import (
    CARD_RUNTIME_KEYWORD,
    FlowCard,
)
from jiuwen.orchestration.flow.components.flow_message import (
    MESSAGE_RUNTIME_KEYWORD,
    FlowMessage,
)
from jiuwen.orchestration.flow.model.workflow_data_class import WorkflowMetadata
from jiuwen.orchestration.flow.runtime_context import RuntimeContext


def _metadata(node_type: str) -> WorkflowMetadata:
    return WorkflowMetadata(node_id="node-1", node_type=node_type, node_name=node_type)


@pytest.mark.asyncio
async def test_flow_message_non_stream_ainvoke_returns_output(monkeypatch) -> None:
    runtime_context = RuntimeContext()
    component = FlowMessage(
        conf={"template": "hello {{name}}"},
        runtime_context=runtime_context,
        metadata=_metadata("message"),
    )
    monkeypatch.setattr(
        component.template, "ainvoke", AsyncMock(return_value="hello bob")
    )

    output = await component.ainvoke(
        {"userFields": {"name": "bob"}}, stream_callback=None
    )

    assert output == {"result": "hello bob"}
    outputs = runtime_context.get(MESSAGE_RUNTIME_KEYWORD)
    assert outputs and outputs[0]["output"] == "hello bob"


@pytest.mark.asyncio
async def test_flow_card_non_stream_ainvoke_returns_output(monkeypatch) -> None:
    runtime_context = RuntimeContext()
    component = FlowCard(
        conf={"template": "card {{name}}"},
        runtime_context=runtime_context,
        metadata=_metadata("card"),
    )
    monkeypatch.setattr(
        component.template, "ainvoke", AsyncMock(return_value="card bob")
    )

    output = await component.ainvoke(
        {"userFields": {"name": "bob"}}, stream_callback=None
    )

    assert output == {"result": "card bob"}
    outputs = runtime_context.get(CARD_RUNTIME_KEYWORD)
    assert outputs and outputs[0]["output"] == "card bob"

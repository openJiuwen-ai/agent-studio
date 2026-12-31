# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""插件/MCP 的 string 入参收到 dict/list 时须传标准 JSON，其他节点保持原有渲染。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from agent_runtime.runner import workflow_stream_data_wrapper  # noqa: F401
from jiuwen.orchestration.flow.bpmn_workflow import BpmnWorkflow
from jiuwen.orchestration.flow.utils import force_convert
from jiuwen.plugin.models.api_utils import transform_type
from jiuwen.serve.controllers.execution.ir_converter import _attach_node_def
from openjiuwen.core.session.workflow import create_workflow_session
from openjiuwen.core.workflow import End, Start, Workflow
from openjiuwen.core.workflow.base import WorkflowCard
from openjiuwen.core.workflow.components.component import WorkflowComponent

VALUE = {"a": 1, "ok": True, "empty": None, "名称": "it's"}


class _CaptureNode(WorkflowComponent):
    """记录引擎实际交给节点的入参。"""

    def __init__(self):
        super().__init__()
        self.received = None

    async def invoke(self, inputs, session, context):
        self.received = inputs["userFields"]["payload"]
        return {"userFields": {"done": "1"}}


async def _run(node_type):
    configs = {"userFields": {"inputs": [{"id": "payload", "type": "string"}], "outputs": []}}
    node = _CaptureNode()
    _attach_node_def(node, {"name": "n", "type": node_type}, configs)
    workflow = Workflow(card=WorkflowCard(id="wf", name="wf", version="1"))
    workflow.set_start_comp("start", Start(), inputs_schema={"payload": "${payload}"})
    workflow.add_workflow_comp("n", node, inputs_schema={"userFields": {"payload": "${start.payload}"}})
    workflow.set_end_comp("end", End(), inputs_schema={"done": "${n.userFields.done}"})
    workflow.add_connection("start", "n")
    workflow.add_connection("n", "end")
    await workflow.invoke({"payload": VALUE}, create_workflow_session())
    return node.received


@pytest.mark.asyncio
@pytest.mark.parametrize("node_type", ["jiuwen.plugin", "jiuwen.mcp"])
async def test_plugin_and_mcp_receive_json(node_type):
    received = await _run(node_type)
    assert json.loads(received) == VALUE
    assert "名称" in received


@pytest.mark.asyncio
async def test_other_nodes_keep_existing_rendering():
    assert await _run("jiuwen.message") == str(VALUE)


@pytest.mark.asyncio
@pytest.mark.parametrize("node_type", ["jiuwen.plugin", "jiuwen.mcp"])
async def test_single_node_debug_receives_json(node_type):
    """单节点调试走独立的入参转换分支，结果须与完整流程一致。"""
    fake_workflow = SimpleNamespace(
        runtime_context={"single_node_inputs": {"payload": VALUE}},
        _pre_process_single_component_inputs=MagicMock(return_value={"userFields": {"payload": VALUE}}),
        _pre_execution_debug_info=AsyncMock(),
    )
    invokable = MagicMock(
        id="n",
        type=node_type,
        configs={"userFields": {"inputs": [{"id": "payload", "type": "string"}]}},
    )
    invokable.name = "n"
    method_name = "_pre_process"
    result = await getattr(BpmnWorkflow, method_name)(fake_workflow, invokable, {}, MagicMock())
    assert json.loads(result["userFields"]["payload"]) == VALUE


@pytest.mark.parametrize("value", [VALUE, [1, None, {"b": False}]])
def test_transform_type_string_uses_json(value):
    assert json.loads(transform_type(value, "string", "p")) == value


def test_transform_type_scalar_unchanged():
    assert transform_type("plain", "string", "p") == "plain"
    assert transform_type(5, "string", "p") == "5"


def test_nested_string_field_uses_json():
    definition = [{"id": "o", "type": "object", "schema": [{"id": "s", "type": "string"}]}]
    converted, errors = force_convert({"o": {"s": [True]}}, definition, json_strings=True)
    assert errors == []
    assert converted == {"o": {"s": "[true]"}}

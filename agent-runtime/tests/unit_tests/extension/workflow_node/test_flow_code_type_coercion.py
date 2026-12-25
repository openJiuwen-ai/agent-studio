# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from SpiffWorkflow.task import TaskState

from agent_runtime.common.config import settings
from agent_runtime.extension.workflow_node.flow_code import FlowCode
from agent_runtime.runner import workflow_stream_data_wrapper  # noqa: F401
from jiuwen.extension.workflow_node.utils import JiuWenBaseException
from jiuwen.orchestration import Invokable
from jiuwen.orchestration.flow.base_workflow import Node
from jiuwen.orchestration.flow.bpmn_workflow import BpmnWorkflow
from jiuwen.orchestration.flow.constant import WORKFLOW_CHAT_MANAGER
from jiuwen.serve.controllers.execution.ir_converter import _attach_node_def
from openjiuwen.core.session.internal.workflow import NodeSession
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.workflow import create_workflow_session
from openjiuwen.core.workflow import End, Start, Workflow
from openjiuwen.core.workflow.base import WorkflowCard


async def _invoke_code(script, fields, inputs, outputs, *, use_workflow_callbacks=True):
    configs = {"exec_env": "local", "code": script, "userFields": {"inputs": inputs, "outputs": outputs}}
    node = FlowCode(configs)
    _attach_node_def(node, {"name": "Code", "type": "jiuwen.code"}, configs)

    session = MagicMock(spec=NodeSession)
    session.node_config.return_value = None
    session.node_type.return_value = "FlowCode"  # 与引擎一致：传入的是组件类名
    session.node_id.return_value = "code"
    session.workflow_id.return_value = "workflow"
    session.session_id.return_value = "session"
    session.skip_trace.return_value = True
    with patch.object(settings.code_execution, "allow_local_exec", True), patch.object(
        settings.code_execution, "local_exec_mode", "inprocess"
    ):
        if not use_workflow_callbacks:
            return await node.invoke({"userFields": fields}, session=Session(session), context=None)
        return await node.to_executable().on_invoke({"userFields": fields}, session=session)


@pytest.mark.asyncio
async def test_legacy_script_can_parse_object_input_without_child_schema():
    raw = json.dumps({"transactionList": []})
    result = await _invoke_code(
        """
import json

def main(args):
    return {"result": json.dumps(json.loads(args["outPrivate"]))}
""",
        {"outPrivate": raw},
        [{"id": "outPrivate", "type": "object", "schema": []}],
        [{"id": "result", "type": "object"}],
    )
    assert result["userFields"] == {"result": raw}


@pytest.mark.parametrize(
    ("definition", "value", "expected"),
    [
        ({"type": "string"}, "[]", "[]"),
        ({"type": "integer"}, "1", 1),
        ({"type": "number"}, "1.5", 1.5),
        ({"type": "array", "schema": {"type": "integer"}}, '["1"]', [1]),
        (
            {"type": "object", "schema": [{"id": "count", "type": "integer"}]},
            '{"count":"2"}',
            {"count": 2},
        ),
        ({"type": "object"}, {"count": 2}, {"count": 2}),
        ({}, '{"count":"2"}', '{"count":"2"}'),
    ],
)
@pytest.mark.asyncio
async def test_code_uses_legacy_conversion_for_inputs_and_outputs(definition, value, expected):
    result = await _invoke_code(
        "def main(args): return {'seen': args['value'], 'converted': args['raw']}",
        {"value": value, "raw": value},
        [{"id": "value", **definition}, {"id": "raw"}],
        [{"id": "seen"}, {"id": "converted", **definition}],
    )
    assert result["userFields"] == {"seen": expected, "converted": expected}
    assert type(result["userFields"]["seen"]) is type(expected)
    assert type(result["userFields"]["converted"]) is type(expected)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("false", False),
        ("0", False),
        ("no", False),
        ("False", False),
        ("true", True),
        ("1", True),
        ("yes", True),
    ],
)
@pytest.mark.asyncio
async def test_code_parses_boolean_output_strings(value, expected):
    result = await _invoke_code(
        "def main(args): return {'flag': args['raw'], 'flags': [args['raw']]}",
        {"raw": value},
        [{"id": "raw"}],
        [
            {"id": "flag", "type": "boolean"},
            {"id": "flags", "type": "array", "schema": {"type": "boolean"}},
        ],
    )
    assert result["userFields"]["flag"] is expected
    assert result["userFields"]["flags"][0] is expected


@pytest.mark.parametrize("use_workflow_callbacks", [True, False])
@pytest.mark.asyncio
async def test_code_fills_missing_and_null_object_children(use_workflow_callbacks):
    original = {"name": None, "enabled": False, "extra": 7}
    result = await _invoke_code(
        "def main(args): return args",
        {"details": original},
        [{"id": "details", "type": "object", "schema": [
            {"id": "name", "type": "string"},
            {"id": "label", "type": "string"},
            {"id": "enabled", "type": "boolean"},
        ]}],
        [],
        use_workflow_callbacks=use_workflow_callbacks,
    )
    expected = {"name": "", "label": "", "enabled": False}
    if not use_workflow_callbacks:
        expected["extra"] = 7
    assert result["userFields"]["details"] == expected
    assert original == {"name": None, "enabled": False, "extra": 7}


@pytest.mark.parametrize("use_workflow_callbacks", [True, False])
@pytest.mark.asyncio
async def test_code_applies_null_input_defaults(use_workflow_callbacks):
    result = await _invoke_code(
        "def main(args): return {'inputs': args, 'text_length': len(args['text'])}",
        {"text": None, "items": None, "data": None, "details": None, "untyped": None},
        [
            {"id": "text", "type": "string"},
            {"id": "items", "type": "array", "schema": {"type": "string"}},
            {"id": "data", "type": "object"},
            {"id": "details", "type": "object", "schema": [{"id": "name", "type": "string"}]},
            {"id": "untyped"},
        ],
        [],
        use_workflow_callbacks=use_workflow_callbacks,
    )
    assert result["userFields"] == {
        "inputs": {"text": "", "items": [], "data": {}, "details": {"name": ""}, "untyped": None},
        "text_length": 0,
    }


@pytest.mark.asyncio
async def test_code_rejects_array_without_item_schema():
    with pytest.raises(JiuWenBaseException, match="array type and should have schema"):
        await _invoke_code(
            "def main(args): return {}",
            {"value": "[]"},
            [{"id": "value", "type": "array"}],
            [],
        )


@pytest.mark.asyncio
async def test_bpmn_stores_typed_code_outputs_for_downstream_nodes():
    definitions = [{"id": "count", "type": "integer"}, {"id": "flag", "type": "boolean"}]
    engine = BpmnWorkflow()
    engine.tracer = MagicMock()
    engine.instantiate(runtime_context={WORKFLOW_CHAT_MANAGER: MagicMock(put_out=AsyncMock())})
    action = MagicMock(spec=Invokable)
    action.ainvoke = AsyncMock(return_value={"userFields": {"count": "42", "flag": "false"}})
    node = Node({"id": "code", "name": "Code", "type": "jiuwen.code",
                 "configs": {"userFields": {"outputs": definitions}}}, engine.runtime_context, invokable=action)
    engine.nodes[node.id] = node

    # Schedule one ready task and finish when the engine marks it as run.
    workflow = MagicMock(data={})
    task = MagicMock(workflow=workflow, state=TaskState.READY)
    task.task_spec.bpmn_id = node.id

    def get_tasks(state):
        return [task] if state == TaskState.READY else []

    def is_completed():
        return task.run.called

    workflow.get_tasks.side_effect = get_tasks
    workflow.is_completed.side_effect = is_completed
    engine.workflow = workflow
    await engine.ainvoke({})
    action.ainvoke.assert_awaited_once()

    for key in ("code", "final_output"):
        fields = engine.workflow.data[key]["userFields"]
        assert fields["count"] == 42
        assert fields["flag"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("raw", "expected"), [("false", False), ("true", True)])
async def test_boolean_string_output_parsed_in_real_workflow(raw, expected):
    """经真实引擎执行：字符串 "false" 不能按非空字符串转换成 True。"""
    configs = {
        "exec_env": "local",
        "code": f"def main(args):\n    return {{'flag': '{raw}'}}\n",
        "userFields": {
            "inputs": [{"id": "q", "type": "string"}],
            "outputs": [{"id": "flag", "type": "boolean"}],
        },
    }
    node = FlowCode(configs)
    _attach_node_def(node, {"name": "Code", "type": "jiuwen.code"}, configs)
    workflow = Workflow(card=WorkflowCard(id="wf", name="wf", version="1"))
    workflow.set_start_comp("start", Start(), inputs_schema={"q": "${q}"})
    workflow.add_workflow_comp("code", node, inputs_schema={"userFields": {"q": "${start.q}"}})
    workflow.set_end_comp("end", End(), inputs_schema={"flag": "${code.userFields.flag}"})
    workflow.add_connection("start", "code")
    workflow.add_connection("code", "end")

    with patch.object(settings.code_execution, "allow_local_exec", True), patch.object(
        settings.code_execution, "local_exec_mode", "inprocess"
    ):
        output = await workflow.invoke({"q": "x"}, create_workflow_session())

    assert output.result == {"output": {"flag": expected}}

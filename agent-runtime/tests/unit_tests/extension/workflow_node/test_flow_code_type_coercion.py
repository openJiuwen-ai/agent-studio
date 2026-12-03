# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

import json
from unittest.mock import MagicMock

import pytest

from agent_runtime.extension.workflow_node.code_runner.inprocess_code_runner import (
    InprocessCodeRunner,
)
from agent_runtime.extension.workflow_node.flow_code import FlowCode
from agent_runtime.runner import workflow_stream_data_wrapper  # noqa: F401
from jiuwen.extension.workflow_node.utils import JiuWenBaseException
from jiuwen.serve.controllers.execution.ir_converter import _attach_node_def
from openjiuwen.core.session.internal.workflow import NodeSession


async def _invoke_code(script, fields, inputs, outputs):
    configs = {"code": script, "userFields": {"inputs": inputs, "outputs": outputs}}
    node = FlowCode(configs)
    _attach_node_def(node, {"name": "Code", "type": "jiuwen.code"}, configs)
    node._code_runner = InprocessCodeRunner()

    session = MagicMock(spec=NodeSession)
    session.node_config.return_value = None
    session.node_type.return_value = "jiuwen.code"
    session.node_id.return_value = "code"
    session.workflow_id.return_value = "workflow"
    session.session_id.return_value = "session"
    session.skip_trace.return_value = True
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
        # The legacy converter uses Python truthiness for a nonempty string.
        ({"type": "boolean"}, "false", True),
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


@pytest.mark.asyncio
async def test_code_rejects_array_without_item_schema():
    with pytest.raises(JiuWenBaseException, match="array type and should have schema"):
        await _invoke_code(
            "def main(args): return {}",
            {"value": "[]"},
            [{"id": "value", "type": "array"}],
            [],
        )

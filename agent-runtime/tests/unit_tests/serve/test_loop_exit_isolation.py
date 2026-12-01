# -*- coding: UTF-8 -*-
"""循环分支出口不得借道其他分支的末端业务节点。"""
from __future__ import annotations

import pytest

from agent_runtime.extension.workflow_node.flow_code import FlowCode
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.workflow import create_workflow_session


def _node(node_id: str, node_type: str, **extra: dict) -> dict:
    return {"id": node_id, "type": node_type, **extra}


def _code(node_id: str) -> dict:
    return _node(node_id, "jiuwen.code", configs={"code": "def main(args): return {}"})


def _assignment(node_id: str, value: str) -> dict:
    return _node(node_id, "jiuwen.setVariable", configs={"settings": [{
        "left": {"type": "string", "value": "${loop.intermediateLoopVar.date}"},
        "right": {"type": "string", "value": value, "operator": None},
    }]})


def _edge(source: str, target: str, branch_id: str | None = None) -> dict:
    source_data = {"componentId": source}
    if branch_id:
        source_data["branchId"] = branch_id
    return {"source": source_data, "target": {"componentId": target}}


def _mixed_exit_ir() -> dict:
    loop = _node(
        "loop", "jiuwen.loop",
        configs={
            "loopType": "numLoop",
            "loopBody": ["branch", "default_assignment", "exit_assignment"],
            "breakCondition": "${loop.intermediateLoopVar.is_quit} == '1'",
        },
        inputs={
            "numLoopVar": 1,
            "intermediateLoopVar": {"date": "default", "is_quit": "1"},
        },
        outputs={"userFields": {"date": "${loop.intermediateLoopVar.date}"}},
    )
    return {
        "workflowId": "loop-exit-isolation",
        "workflowName": "loop exit isolation",
        "configs": {},
        "components": [
            _node("node_start", "jiuwen.start"),
            loop,
            _node("branch", "jiuwen.branch", configs={"branches": [
                {"id": "branch-if", "boolExpression": "True"},
                {"id": "default"},
            ]}),
            _assignment("default_assignment", "default"),
            _assignment("exit_assignment", "overwritten"),
            _node("node_end", "jiuwen.end", configs={
                "responseTemplate": "{{result}}", "isStreamOut": False,
            }, inputs={"userFields": {"result": "${loop.userFields.date}"}}),
        ],
        "connections": [
            _edge("node_start", "loop"),
            _edge("loop_input", "branch"),
            _edge("branch", "loop_output", "branch-if"),
            _edge("branch", "default_assignment", "default"),
            _edge("default_assignment", "loop_output"),
            _edge("exit_assignment", "loop_output"),
            _edge("loop", "node_end"),
        ],
    }


@pytest.mark.asyncio
async def test_branch_exit_uses_pass_through_not_another_terminal():
    """IF 直连出口时不能执行另一条 default 分支的赋值节点。"""
    ir = _mixed_exit_ir()
    calls = []

    async def fake_code(self, inputs, session, context):
        calls.append(session.get_component_id())
        return {"userFields": {"result": "ok"}}

    # setVariable 的真实实现也会留下调用证据；本用例不依赖外部执行器。
    original_assignment = IRConverter._create_component.__globals__["LoopSetVariable"].invoke

    async def traced_assignment(self, inputs, session, context):
        calls.append(session.get_component_id())
        return await original_assignment(self, inputs, session, context)

    IRConverter._create_component.__globals__["LoopSetVariable"].invoke = traced_assignment
    try:
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(ir)
        group = wf._internal._graph.get_nodes()["loop"]._executable._loop_group
        routes = {
            b.branch_id: b.target
            for branch in group._graph.branches["branch"].values()
            for b in branch.condition._branches
        }
        assert routes == {
            "branch-if": ["_loop_exit_loop"],
            "default": ["default_assignment"],
        }
        assert "exit_assignment" not in routes["branch-if"]
        finals = []
        async for chunk in wf.stream(
            {"query": "test"}, create_workflow_session(session_id="loop-exit-isolation")
        ):
            if chunk.type == "workflow_final":
                finals.append(chunk.payload["answer"])
        assert "default_assignment" not in calls
        assert "exit_assignment" not in calls
        assert finals == ["default"]
    finally:
        IRConverter._create_component.__globals__["LoopSetVariable"].invoke = original_assignment

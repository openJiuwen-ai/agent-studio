# -*- coding: UTF-8 -*-
"""循环分支出口不得借道其他分支的末端业务节点。"""
from __future__ import annotations

import pytest

from jiuwen.extension.workflow_node.loop_set_variable import LoopSetVariable
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.workflow import create_workflow_session
from openjiuwen.core.workflow.components.flow.branch_comp import BranchComponent
from openjiuwen.core.workflow.components.flow.loop.loop_comp import LoopGroup


def _node(node_id: str, node_type: str, **extra: dict) -> dict:
    return {"id": node_id, "type": node_type, **extra}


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


async def _collect_answers(workflow, session_id):
    answers = []
    async for chunk in workflow.stream(
        {"query": "test"}, create_workflow_session(session_id=session_id)
    ):
        if chunk.type == "workflow_final":
            answers.append(chunk.payload["answer"])
    return answers


@pytest.mark.asyncio
async def test_branch_exit_uses_pass_through_not_another_terminal(monkeypatch):
    """IF 直连出口时不能执行另一条 default 分支的赋值节点。"""
    calls = []
    original_assignment = LoopSetVariable.invoke

    async def traced_assignment(self, inputs, session, context):
        calls.append(session.get_component_id())
        return await original_assignment(self, inputs, session, context)

    monkeypatch.setattr(LoopSetVariable, "invoke", traced_assignment)
    workflow = await IRConverter.build_openjiuwen_workflow_from_ir(_mixed_exit_ir())
    assert await _collect_answers(workflow, "loop-exit-isolation") == ["default"]
    assert calls == []


@pytest.mark.parametrize("connection_location", ["root", "loop_config"])
@pytest.mark.parametrize("multiple_branches", [False, True])
@pytest.mark.asyncio
async def test_branch_exits_use_only_the_dedicated_terminal(monkeypatch, connection_location, multiple_branches):
    ir = _mixed_exit_ir()
    loop = next(component for component in ir["components"] if component["id"] == "loop")
    loop["configs"]["loopBody"] = ["branch"]
    ir["components"] = [
        component for component in ir["components"] if component["type"] != "jiuwen.setVariable"
    ]
    body_edges = [_edge("loop_input", "branch"), _edge("branch", "loop_output", "branch-if")]
    if multiple_branches:
        loop["configs"]["loopBody"].append("other_branch")
        ir["components"].append(_node(
            "other_branch", "jiuwen.branch", configs={
                "branches": [{"id": "other-if", "boolExpression": "True"}],
            },
        ))
        # The other branch's exit is listed first to catch order-dependent rewrites.
        body_edges = [
            _edge("other_branch", "loop_output", "other-if"),
            *body_edges,
            _edge("branch", "other_branch", "default"),
        ]
    ir["connections"] = [_edge("node_start", "loop"), _edge("loop", "node_end")]
    if connection_location == "root":
        ir["connections"].extend(body_edges)
    else:
        loop["configs"]["connections"] = body_edges

    routes = {}
    add_branch = BranchComponent.add_branch

    def record_branch(component, condition, target, branch_id=None):
        if branch_id:
            routes[branch_id] = target
        return add_branch(component, condition, target, branch_id=branch_id)

    terminals = []
    end_nodes = LoopGroup.end_nodes

    def record_terminals(group, nodes):
        terminals.extend(nodes)
        return end_nodes(group, nodes)

    monkeypatch.setattr(BranchComponent, "add_branch", record_branch)
    monkeypatch.setattr(LoopGroup, "end_nodes", record_terminals)
    workflow = await IRConverter.build_openjiuwen_workflow_from_ir(ir)
    assert routes.get("branch-if") == ["_loop_exit_loop"]
    if multiple_branches:
        assert routes.get("other-if") == ["_loop_exit_loop"]
        assert routes.get("default") == ["other_branch"]
    assert terminals == ["_loop_exit_loop"]
    session_id = f"loop-exit-{connection_location}-{multiple_branches}"
    assert await _collect_answers(workflow, session_id) == ["default"]

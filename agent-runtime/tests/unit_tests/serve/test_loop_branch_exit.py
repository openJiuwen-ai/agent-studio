# -*- coding: UTF-8 -*-
"""四场景修复 UT 测试文件（入库存档，供 CI 运行）。"""
import json
from pathlib import Path

import asyncio
import logging

import pytest

from agent_runtime.extension.workflow_node.flow_code import FlowCode

from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.extension.workflow_node.intent_detection import IntentDetection
from openjiuwen.core.graph.graph import PregelGraph
from openjiuwen.core.session import execution_session_ctx
from openjiuwen.core.workflow import Workflow, create_workflow_session
from openjiuwen.core.workflow.components.flow.branch_router import BranchRouter
from openjiuwen.core.workflow.components.flow.loop.loop_comp import LoopGroup


async def _fake_intent(self, inputs, session, context, **kwargs):
    return {
        "classificationId": 1,
        "result": "分类1",
        "reason": "stubbed",
        "name": "业务",
    }


@pytest.fixture(autouse=True)
def _stub_code(monkeypatch):
    """离线执行代码节点，记录真实调度路径，不依赖本机执行器。"""
    calls = []

    async def fake_code(self, inputs, session, context):
        calls.append(session.get_component_id())
        if "raise" in self.config.code:
            raise RuntimeError("stubbed failure")
        return {"userFields": {"result": "ok"}}

    monkeypatch.setattr(FlowCode, "invoke", fake_code)
    return calls


@pytest.fixture
def break_calls(monkeypatch):
    """记录退出条件分支的实际执行次数。"""
    from openjiuwen.core.workflow.components.flow.branch_comp import BranchComponent

    calls = []
    original = BranchComponent.invoke

    async def traced_branch(self, inputs, session, context):
        calls.append(session.get_component_id())
        return await original(self, inputs, session, context)

    monkeypatch.setattr(BranchComponent, "invoke", traced_branch)
    return calls


@pytest.fixture(autouse=True)
def _stub_intent(monkeypatch):
    monkeypatch.setattr(IntentDetection, "invoke", _fake_intent)


@pytest.fixture
def without_workflow_routing_session(monkeypatch):
    """Exercise node-owned routing with no workflow-level session fallback."""
    set_workflow_session = execution_session_ctx.set_workflow_session
    monkeypatch.setattr(
        execution_session_ctx, "set_workflow_session", lambda _: set_workflow_session(None)
    )


@pytest.fixture
def loop_intend_ir():
    return json.loads(
        (Path(__file__).resolve().parents[2] / "resource" / "loop_intend_ir.json").read_text(encoding="utf-8")
    )


@pytest.fixture
def loop_ir():
    return json.loads(
        (Path(__file__).resolve().parents[2] / "resource" / "loop_ir.json").read_text(encoding="utf-8")
    )


def _code_component(node_id: str, code: str, exception_process: dict | None = None) -> dict:
    configs = {"code": code}
    if exception_process:
        configs["exceptionProcess"] = exception_process
    return {
        "id": node_id,
        "type": "jiuwen.code",
        "configs": configs,
        "inputs": {},
        "outputs": {},
    }


def _edge(source: str, target: str, branch_id: str | None = None) -> dict:
    source_data = {"componentId": source}
    if branch_id:
        source_data["branchId"] = branch_id
    return {"source": source_data, "target": {"componentId": target}}


async def _collect(workflow, session_id: str) -> list:
    chunks = []
    async for chunk in workflow.stream(
        {"query": "test"}, create_workflow_session(session_id=session_id)
    ):
        chunks.append(chunk)
    return chunks


class TestLoopBranchExit:
    """循环体内分支出口修复回归（四场景）。"""

    @pytest.mark.asyncio
    async def test_loop_intend_all_branches_to_exit(self, loop_intend_ir):
        """循环体仅一个意图识别节点、三分支全指哨兵：应正常结束不报 101021。"""
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_intend_ir)
        chunks = []
        async for chunk in wf.stream({"query": "上海天气"}, create_workflow_session(session_id="ut-loop-intend")):
            chunks.append(chunk)
        assert chunks, "loop_intend 应有输出帧"
        assert len(chunks) > 0

    @pytest.mark.asyncio
    async def test_loop_mixed_if_else_independent(self, loop_ir, monkeypatch):
        """IF 直连出口、ELSE 经后续节点：IF 命中不误执行 ELSE 后续节点。"""
        from jiuwen.extension.workflow_node.flow_qa import FlowQA
        from jiuwen.extension.workflow_node.loop_set_variable import LoopSetVariable

        qa_calls = []
        set_var_calls = []

        async def fake_loop_code(self, inputs, session, context):
            comp_id = session.get_component_id()
            if comp_id == "node_1796034743851":
                return {"userFields": {"qDate": "2026-11"}}
            if comp_id == "node_1796034776687":
                return {"userFields": {"isValidLength": "1"}}
            return {"userFields": {"result": "ok"}}

        async def traced_qa(self, inputs, session, context):
            qa_calls.append(session.get_component_id())
            return {"userFields": {"response": ""}}

        orig_set_var = LoopSetVariable.invoke

        async def traced_set_var(self, inputs, session, context):
            set_var_calls.append(session.get_component_id())
            return await orig_set_var(self, inputs, session, context)

        monkeypatch.setattr(FlowCode, "invoke", fake_loop_code)
        monkeypatch.setattr(FlowQA, "invoke", traced_qa)
        monkeypatch.setattr(LoopSetVariable, "invoke", traced_set_var)

        for c in loop_ir["components"]:
            if c["type"] == "jiuwen.code":
                c["configs"]["exec_env"] = "local"
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = []
        async for chunk in wf.stream({"query": "查11月"}, create_workflow_session(session_id="ut-loop-mixed")):
            chunks.append(chunk)
        assert chunks, "混合场景应有输出帧"
        assert qa_calls == [], f"IF 命中不应执行 ELSE 问答节点，实际调用: {qa_calls}"
        assert set_var_calls == ["node_1796032219151"], (
            f"IF 命中不应执行 ELSE 后续赋值节点 node_1796037772482，实际调用: {set_var_calls}"
        )
        final_answers = [
            chunk.payload.get("answer", "")
            for chunk in chunks
            if getattr(chunk, "type", "") == "workflow_final" and isinstance(chunk.payload, dict)
        ]
        assert any("2026-11" in str(ans) for ans in final_answers)

    @pytest.mark.asyncio
    async def test_cid_inside_loop(self, loop_ir):
        """高级意图识别在循环内：分支不存在走默认路径不中断。"""
        comps = []
        for c in loop_ir["components"]:
            if c["type"] == "jiuwen.start":
                comps.append(c)
            elif c["type"] == "jiuwen.loop":
                c["configs"]["loopBody"] = ["node_cid"]
                comps.append(c)
            elif c["type"] == "jiuwen.end":
                comps.append(c)
        comps.append({
            "id": "node_cid", "type": "EI.ComplexIntentDetection", "name": "cid",
            "configs": {
                "intentDetectionContainerNodeId": "node_cid",
                "branches": [
                    {"id": "branch_0", "catalog": "其他"},
                    {"id": "branch_1", "catalog": "业务"},
                ],
                "groups": {"result": ["${node_cid.responseContent}"]},
                "llm": {"model": {"modelName": "m"}},
            },
            "inputs": {"input": "${node_start.systemFields.query}", "userFields": {}},
            "outputs": {"result": "", "responseContent": ""},
        })
        loop_ir["components"] = comps
        loop_ir["connections"] = [
            {"source": {"componentId": "node_start"}, "target": {"componentId": "node_1796031751835"}},
            {"source": {"componentId": "node_1796031751835"}, "target": {"componentId": "node_end"}},
            {"source": {"componentId": "node_1796031751835_input"}, "target": {"componentId": "node_cid"}},
            {"source": {"componentId": "node_cid", "branchId": "branch_0"},
             "target": {"componentId": "node_1796031751835_output"}},
            {"source": {"componentId": "node_cid", "branchId": "branch_1"},
             "target": {"componentId": "node_1796031751835_output"}},
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = []
        async for chunk in wf.stream({"query": "上海天气"}, create_workflow_session(session_id="ut-cid-loop")):
            chunks.append(chunk)
        assert chunks, "CID 循环内应有输出帧"
        assert len(chunks) > 0

    @pytest.mark.asyncio
    async def test_exception_branch_in_loop(self, loop_ir):
        """循环内异常分支：节点异常走恢复路径不中断整个循环。"""
        from jiuwen.extension.workflow_node import exception_handler
        exception_handler.register_error_recovery_handler()
        comps = []
        for c in loop_ir["components"]:
            if c["type"] == "jiuwen.start":
                comps.append(c)
            elif c["type"] == "jiuwen.loop":
                c["configs"]["loopBody"] = ["node_code"]
                comps.append(c)
            elif c["type"] == "jiuwen.end":
                comps.append(c)
        comps.append({
            "id": "node_code", "type": "jiuwen.code", "name": "code",
            "configs": {"code": "def main(args): raise RuntimeError('boom')",
                        "exceptionProcess": {"handleType": "errorBranch"}},
            "inputs": {}, "outputs": {},
        })
        loop_ir["components"] = comps
        loop_ir["connections"] = [
            {"source": {"componentId": "node_start"}, "target": {"componentId": "node_1796031751835"}},
            {"source": {"componentId": "node_1796031751835"}, "target": {"componentId": "node_end"}},
            {"source": {"componentId": "node_1796031751835_input"}, "target": {"componentId": "node_code"}},
            {"source": {"componentId": "node_code", "branchId": "node_code@@exception_1"},
             "target": {"componentId": "node_1796031751835_output"}},
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = []
        async for chunk in wf.stream({"query": "上海天气"}, create_workflow_session(session_id="ut-err-loop")):
            chunks.append(chunk)
        assert chunks, "循环内异常分支应正常结束"
        assert len(chunks) > 0

    @pytest.mark.asyncio
    async def test_intent_success_does_not_run_error_route(self, loop_intend_ir):
        """普通意图识别成功时只走分类路由，不执行异常恢复路由。"""
        intent_id = "node_1796045701630"
        loop_intend_ir["components"] = [
            component
            for component in loop_intend_ir["components"]
            if component["type"] != "jiuwen.loop"
        ]
        loop_intend_ir["connections"] = [
            {"source": {"componentId": "node_start"}, "target": {"componentId": intent_id}},
            {"source": {"componentId": intent_id, "branchId": f"{intent_id}_branch_1"},
             "target": {"componentId": "node_end"}},
            {"source": {"componentId": intent_id, "branchId": f"{intent_id}@@exception_1"},
             "target": {"componentId": "node_end"}},
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_intend_ir)
        chunks = []
        async for chunk in wf.stream(
            {"query": "上海天气"},
            create_workflow_session(session_id="ut-intent-error-success"),
        ):
            chunks.append(chunk)
        assert chunks

    @pytest.mark.asyncio
    async def test_two_loops_route_error_to_owner(self, loop_ir, monkeypatch):
        """第二个循环的异常路由和出口不得挂到第一个循环。"""
        first_loop = loop_ir["components"][2]
        first_loop["configs"]["loopBody"] = ["first_code"]
        first_loop["inputs"]["numLoopVar"] = 1
        first_loop["configs"].pop("breakCondition", None)
        second_loop = {
            "id": "second_loop", "type": "jiuwen.loop", "name": "second",
            "configs": {"loopType": "numLoop", "loopBody": ["second_code"]},
            "inputs": {"numLoopVar": 1}, "outputs": {},
        }
        components = [component for component in loop_ir["components"] if component["type"] != "jiuwen.loop"]
        components.extend([
            {"id": "first_code", "type": "jiuwen.code", "configs": {"code": "def main(args): return {}"}},
            _code_component("second_code", "raise RuntimeError('boom')", {"handleType": "errorBranch"}),
            first_loop, second_loop,
        ])
        loop_ir["components"] = components
        loop_ir["connections"] = [
            {"source": {"componentId": "node_start"}, "target": {"componentId": first_loop["id"]}},
            {"source": {"componentId": first_loop["id"]}, "target": {"componentId": "second_loop"}},
            {"source": {"componentId": "second_loop"}, "target": {"componentId": "node_end"}},
            {"source": {"componentId": f"{first_loop['id']}_input"}, "target": {"componentId": "first_code"}},
            {"source": {"componentId": "first_code"}, "target": {"componentId": f"{first_loop['id']}_output"}},
            {"source": {"componentId": "second_loop_input"}, "target": {"componentId": "second_code"}},
            {"source": {"componentId": "second_code", "branchId": "second_code@@exception_1"},
             "target": {"componentId": "second_loop_output"}},
        ]
        groups = {}
        add_component = LoopGroup.add_workflow_comp

        def record_component(group, component_id, component, *args, **kwargs):
            groups.setdefault(group, set()).add(component_id)
            return add_component(group, component_id, component, *args, **kwargs)

        monkeypatch.setattr(LoopGroup, "add_workflow_comp", record_component)
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        second_group = next(ids for ids in groups.values() if "second_code" in ids)
        first_group = next(ids for ids in groups.values() if "first_code" in ids)
        assert {"second_code_error_branch", "_loop_exit_second_loop"} <= second_group
        assert first_group.isdisjoint({"second_code_error_branch", "_loop_exit_second_loop"})
        assert await _collect(wf, "ut-two-loops")

    @pytest.mark.asyncio
    async def test_error_exit_runs_break_condition(self, loop_ir, break_calls):
        """异常恢复出口纳入循环末端，实际执行退出条件并正常结束。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code"]
        loop["configs"]["breakCondition"] = "True"
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [_code_component(
            "node_code", "raise RuntimeError('boom')", {"handleType": "errorBranch"},
        )]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
            _edge("node_code", f"{loop['id']}_output", "node_code@@exception_1"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        break_branch_id = f"_break_branch_{loop['id']}"
        assert await _collect(wf, "ut-error-break")
        assert break_calls.count(break_branch_id) == 1

    @pytest.mark.asyncio
    async def test_normal_edge_survives_error_route(self, loop_ir, _stub_code):
        """普通节点成功时，配置异常端口不会吞掉原正常出边。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code", "normal_code"]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("node_code", "return {}", {"handleType": "errorBranch"}),
            _code_component("normal_code", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
            _edge("node_code", "normal_code"),
            _edge("normal_code", f"{loop['id']}_output"),
            _edge("node_code", f"{loop['id']}_output", "node_code@@exception_1"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-normal-edge-with-error-port")
        assert _stub_code == ["node_code", "normal_code"]

    @pytest.mark.asyncio
    async def test_default_outputs_and_retry_before_error_route(
        self, loop_ir, _stub_code
    ):
        """异常节点先按配置重试，再恢复默认输出，不误走异常分支。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code", "normal_code"]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component(
                "node_code", "raise RuntimeError('boom')",
                {
                    "handleType": "defaultOutputs", "retryTimes": 2,
                    "defaultOutputs": {"result": "recovered"},
                },
            ),
            _code_component("normal_code", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
            _edge("node_code", "normal_code"),
            _edge("normal_code", f"{loop['id']}_output"),
            _edge("node_code", f"{loop['id']}_output", "node_code@@exception_1"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-default-outputs-retry")
        assert _stub_code == ["node_code"] * 3 + ["normal_code"]

    @pytest.mark.asyncio
    async def test_branch_with_error_port_keeps_normal_route(self, loop_ir):
        """IF/ELSE 分支开启异常端口时，正常分支仍使用原有条件路由。"""
        for component in loop_ir["components"]:
            if component["type"] == "jiuwen.loop":
                component["configs"]["loopBody"] = ["node_branch", "normal_code"]
                component["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            {
                "id": "node_branch", "type": "jiuwen.branch",
                "configs": {
                    "branches": [
                        {"id": "node_branch-if", "boolExpression": "True"},
                        {"id": "default"},
                    ],
                    "exceptionProcess": {"handleType": "errorBranch"},
                },
            },
            _code_component("normal_code", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop_ir["components"][2]["id"]),
            _edge(loop_ir["components"][2]["id"], "node_end"),
            _edge(f"{loop_ir['components'][2]['id']}_input", "node_branch"),
            _edge("node_branch", "normal_code", "node_branch-if"),
            _edge("node_branch", f"{loop_ir['components'][2]['id']}_output", "default"),
            _edge("node_branch", f"{loop_ir['components'][2]['id']}_output", "node_branch@@exception_1"),
            _edge("normal_code", f"{loop_ir['components'][2]['id']}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-branch-with-error-port")

    @pytest.mark.asyncio
    async def test_same_branch_dispatches_all_targets(self, loop_ir, _stub_code):
        """同一分支 ID 的两个目标必须一次分发，不能只执行第一个。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_branch", "first", "second"]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            {"id": "node_branch", "type": "jiuwen.branch", "configs": {
                "branches": [{"id": "branch_1", "boolExpression": "True"}],
            }},
            _code_component("first", "return {}"),
            _code_component("second", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_branch"),
            _edge("node_branch", "first", "branch_1"),
            _edge("node_branch", "second", "branch_1"),
            _edge("first", f"{loop['id']}_output"),
            _edge("second", f"{loop['id']}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-same-branch-two-targets")
        assert _stub_code.count("first") == 1
        assert _stub_code.count("second") == 1

    @pytest.mark.asyncio
    async def test_parallel_exits_break_once_per_round(self, loop_ir, break_calls):
        """多个并行出口先汇合，退出条件每轮只执行一次。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["first", "second"]
        loop["configs"]["breakCondition"] = "True"
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("first", "return {}"),
            _code_component("second", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "first"),
            _edge(f"{loop['id']}_input", "second"),
            _edge("first", f"{loop['id']}_output"),
            _edge("second", f"{loop['id']}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-parallel-exits")
        assert break_calls.count(f"_break_branch_{loop['id']}") == 1

    @staticmethod
    def _direct_exit_branch_ir(loop_ir, *, break_condition: str, rounds: int):
        """分支直达示例：node_branch direct -> 循环出口；default -> t_a1 / t_a2，
        业务末端同样连到循环出口。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_branch", "t_a1", "t_a2"]
        loop["configs"]["breakCondition"] = break_condition
        loop["inputs"]["numLoopVar"] = rounds
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            {"id": "node_branch", "type": "jiuwen.branch", "configs": {
                "branches": [{"id": "branch_direct", "boolExpression": "True"}],
            }},
            _code_component("t_a1", "return {}"),
            _code_component("t_a2", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_branch"),
            _edge("node_branch", f"{loop['id']}_output", "branch_direct"),
            _edge("node_branch", "t_a1", "default"),
            _edge("node_branch", "t_a2", "default"),
            _edge("t_a1", f"{loop['id']}_output"),
            _edge("t_a2", f"{loop['id']}_output"),
        ]
        return loop

    @pytest.mark.asyncio
    async def test_direct_exit_branch_runs_break_each_round(
        self, loop_ir, break_calls, _stub_code
    ):
        """分支直达循环出口时，退出条件每轮仍须执行（issue 1840 回归）。

        直达出口的路径只经过 _loop_exit。修复前 _loop_exit 被移出 OR-group，
        轮末节点在该路径下永不触发，退出条件一次都不执行。
        """
        loop = self._direct_exit_branch_ir(
            loop_ir, break_condition="False", rounds=2
        )
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-direct-exit-break-each-round")
        assert break_calls.count(f"_break_branch_{loop['id']}") == 2
        assert _stub_code == [], "直达出口路径不应执行业务末端"

    @pytest.mark.asyncio
    async def test_direct_exit_branch_breaks_loop(
        self, loop_ir, break_calls, _stub_code
    ):
        """直达出口路径上退出条件成立时，循环第一轮即退出。"""
        loop = self._direct_exit_branch_ir(
            loop_ir, break_condition="True", rounds=3
        )
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-direct-exit-break-first-round")
        assert break_calls.count(f"_break_branch_{loop['id']}") == 1
        assert _stub_code == []

    @pytest.mark.asyncio
    async def test_config_connections_error_route_executes_handler(
        self, loop_ir, _stub_code
    ):
        """configs.connections 中的异常边也必须实际执行处理节点。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code", "error_handler"]
        loop["configs"]["connections"] = [
            _edge("node_code", "error_handler", "node_code@@exception_1"),
            _edge("error_handler", f"{loop['id']}_output"),
        ]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("node_code", "raise RuntimeError('boom')", {"handleType": "errorBranch"}),
            _code_component("error_handler", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-config-error-route")
        assert _stub_code == ["node_code", "error_handler"]

    @pytest.mark.asyncio
    async def test_config_connections_select_entry(self, loop_ir, _stub_code):
        """循环入口写在 configs.connections 时，必须从指定节点启动。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["wrong_entry", "expected_entry"]
        loop["configs"]["connections"] = [
            _edge(f"{loop['id']}_input", "expected_entry"),
            _edge("expected_entry", f"{loop['id']}_output"),
        ]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("wrong_entry", "return {}"),
            _code_component("expected_entry", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-config-entry")
        assert _stub_code == ["expected_entry"]

    @pytest.mark.asyncio
    async def test_normal_error_port_dispatches_all_targets(self, loop_ir, _stub_code):
        """带异常端口的普通节点，正常边的多个目标必须全部执行。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code", "first", "second"]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("node_code", "return {}", {"handleType": "errorBranch"}),
            _code_component("first", "return {}"),
            _code_component("second", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
            _edge("node_code", "first"),
            _edge("node_code", "second"),
            _edge("first", f"{loop['id']}_output"),
            _edge("second", f"{loop['id']}_output"),
            _edge("node_code", f"{loop['id']}_output", "node_code@@exception_1"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-normal-error-multi-target")
        assert _stub_code.count("first") == 1
        assert _stub_code.count("second") == 1

    @pytest.mark.asyncio
    async def test_normal_exit_and_error_handler(
        self, loop_ir, _stub_code, without_workflow_routing_session
    ):
        """正常出口与异常处理节点并存时，成功和失败分别走对应路径。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["node_code", "error_handler"]
        loop["inputs"]["numLoopVar"] = 1
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _code_component("node_code", "return {}", {"handleType": "errorBranch"}),
            _code_component("error_handler", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_code"),
            _edge("node_code", f"{loop['id']}_output"),
            _edge("node_code", "error_handler", "node_code@@exception_1"),
            _edge("error_handler", f"{loop['id']}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-normal-exit-with-error-handler")
        assert _stub_code == ["node_code"]

    @pytest.mark.asyncio
    async def test_outer_normal_error_port(self, loop_ir, _stub_code):
        """循环外普通节点的异常端口不应改变正常执行路径。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _code_component("node_code", "return {}", {"handleType": "errorBranch"}),
            _code_component("normal_code", "return {}"),
            _code_component("error_handler", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", "node_code"),
            _edge("node_code", "normal_code"),
            _edge("normal_code", "node_end"),
            _edge("node_code", "error_handler", "node_code@@exception_1"),
            _edge("error_handler", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert await _collect(wf, "ut-outer-error-port")
        assert _stub_code == ["node_code", "normal_code"]

    @pytest.mark.asyncio
    async def test_intent_failure_uses_error_route(self, loop_intend_ir, monkeypatch):
        """识别失败并恢复后，应进入异常路由而非分类路由。"""
        async def fail_intent(self, inputs, session, context, **kwargs):
            raise RuntimeError("stubbed intent failure")

        monkeypatch.setattr(IntentDetection, "invoke", fail_intent)
        routes = []
        add_branch = BranchRouter.add_branch

        def record_branch(component, condition, target, branch_id=None):
            routes.append((branch_id, target))
            return add_branch(component, condition, target, branch_id=branch_id)

        monkeypatch.setattr(BranchRouter, "add_branch", record_branch)
        intent_id = "node_1796045701630"
        for component in loop_intend_ir["components"]:
            if component["id"] == intent_id:
                component["configs"]["exceptionProcess"] = {"handleType": "errorBranch"}
            if component["type"] == "jiuwen.loop":
                component["inputs"]["numLoopVar"] = 1
        loop_intend_ir["connections"].append(
            _edge(intent_id, "node_1796045678469_output", f"{intent_id}@@exception_1")
        )
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_intend_ir)
        assert await _collect(wf, "ut-intent-error-recovery")
        assert (f"{intent_id}@@exception_1", ["_loop_exit_node_1796045678469"]) in routes

    @pytest.mark.asyncio
    async def test_error_route_runs_handler_before_loop_exit(
        self, loop_intend_ir, _stub_code, monkeypatch
    ):
        """原检视形态：意图异常边经处理节点，再离开循环。"""
        async def fail_intent(self, inputs, session, context, **kwargs):
            raise RuntimeError("stubbed intent failure")

        monkeypatch.setattr(IntentDetection, "invoke", fail_intent)
        intent_id = "node_1796045701630"
        loop_id = "node_1796045678469"
        for component in loop_intend_ir["components"]:
            if component["id"] == intent_id:
                component["configs"]["exceptionProcess"] = {"handleType": "errorBranch"}
            if component["type"] == "jiuwen.loop":
                component["inputs"]["numLoopVar"] = 1
                component["configs"]["loopBody"] = [intent_id, "error_handler"]
        loop_intend_ir["components"].append(
            _code_component("error_handler", "return {}")
        )
        loop_intend_ir["connections"] = [
            _edge("node_start", loop_id),
            _edge(loop_id, "node_end"),
            _edge(f"{loop_id}_input", intent_id),
            _edge(intent_id, f"{loop_id}_output", f"{intent_id}_branch_1"),
            _edge(intent_id, "error_handler", f"{intent_id}@@exception_1"),
            _edge("error_handler", f"{loop_id}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_intend_ir)
        assert await _collect(wf, "ut-intent-success-with-error-handler")
        assert _stub_code == ["error_handler"]

    @pytest.mark.asyncio
    async def test_outer_cid_error_port_builds(self, loop_ir, monkeypatch):
        """外层 CID 的异常边应使用公共异常路由，不要求 add_branch。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [{
            "id": "node_cid", "type": "EI.ComplexIntentDetection",
            "configs": {
                "intentDetectionContainerNodeId": "node_cid",
                "branches": [{"id": "branch_0", "catalog": "其他"}],
                "groups": {"result": ["${node_cid.responseContent}"]},
                "exceptionProcess": {"handleType": "errorBranch"},
            },
            "inputs": {}, "outputs": {},
        }]
        loop_ir["connections"] = [
            _edge("node_start", "node_cid"),
            _edge("node_cid", "node_end"),
            _edge("node_cid", "node_end", "node_cid@@exception_1"),
        ]
        registered = []
        add_component = Workflow.add_workflow_comp

        def record_component(workflow, component_id, component, *args, **kwargs):
            registered.append(component_id)
            return add_component(workflow, component_id, component, *args, **kwargs)

        monkeypatch.setattr(Workflow, "add_workflow_comp", record_component)
        await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert "node_cid_error_branch" in registered

    @pytest.mark.asyncio
    async def test_outer_intent_registers_normal_and_error_targets_together(self, loop_intend_ir, monkeypatch):
        intent_id = "node_1796045701630"
        loop_intend_ir["components"] = [
            component for component in loop_intend_ir["components"]
            if component["id"] in {"node_start", "node_end", intent_id}
        ]
        intent = next(component for component in loop_intend_ir["components"] if component["id"] == intent_id)
        intent["configs"]["exceptionProcess"] = {"handleType": "errorBranch"}
        loop_intend_ir["components"].extend([
            _code_component("normal_code", "return {}"),
            _code_component("error_handler", "return {}"),
        ])
        loop_intend_ir["connections"] = [
            _edge("node_start", intent_id),
            _edge(intent_id, "normal_code", f"{intent_id}_branch_1"),
            _edge(intent_id, "error_handler", f"{intent_id}@@exception_1"),
            _edge("normal_code", "node_end"),
            _edge("error_handler", "node_end"),
        ]
        registrations = []
        register_targets = PregelGraph.register_branch_targets

        def record_targets(graph, source_id, targets):
            if source_id == intent_id:
                registrations.append(set(targets))
            return register_targets(graph, source_id, targets)

        monkeypatch.setattr(PregelGraph, "register_branch_targets", record_targets)
        await IRConverter.build_openjiuwen_workflow_from_ir(loop_intend_ir)
        assert registrations == [{"normal_code", "error_handler"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("normal_direct_to_end", [False, True])
    async def test_outer_error_port_runs_handler_on_failure(
        self, loop_ir, _stub_code, without_workflow_routing_session, normal_direct_to_end
    ):
        """外层普通节点失败后，异常处理节点实际执行，正常节点不执行。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _code_component("node_code", "raise RuntimeError('boom')", {"handleType": "errorBranch"}),
            _code_component("normal_code", "return {}"),
            _code_component("error_handler", "return {}"),
        ]
        end = next(component for component in loop_ir["components"] if component["id"] == "node_end")
        end["configs"].update(responseTemplate="{{result}}", isStreamOut=False)
        end["inputs"] = {"userFields": {"result": "${error_handler.userFields.result}"}}
        loop_ir["connections"] = [
            _edge("node_start", "node_code"),
            _edge("node_code", "node_end" if normal_direct_to_end else "normal_code"),
            _edge("node_code", "error_handler", "node_code@@exception_1"),
            _edge("error_handler", "node_end"),
        ]
        if not normal_direct_to_end:
            loop_ir["connections"].append(_edge("normal_code", "node_end"))
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, f"ut-outer-error-failure-{normal_direct_to_end}")
        assert [chunk.payload["answer"] for chunk in chunks if chunk.type == "workflow_final"] == ["ok"]
        assert _stub_code == ["node_code", "error_handler"]

    @pytest.mark.asyncio
    async def test_outer_error_branch_preserves_stream_connection(self, loop_ir, monkeypatch):
        """带 @@ 异常边的流式源节点：流式正常出边保留在 stream_edges，不退化为 batch 条件臂。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _code_component("node_stream_src", "return {}", {"handleType": "errorBranch"}),
            _code_component("downstream_code", "return {}"),
            _code_component("error_handler", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", "node_stream_src"),
            _edge("node_stream_src", "downstream_code"),
            _edge("node_stream_src", "error_handler", "node_stream_src@@exception_1"),
            _edge("downstream_code", "node_end"),
            _edge("error_handler", "node_end"),
        ]

        orig_is_stream = getattr(IRConverter, "_is_stream_connection")

        def fake_is_stream(components, source, target, stream_source_ids=None):
            if source == "node_stream_src" and target == "downstream_code":
                return True
            return orig_is_stream(components, source, target, stream_source_ids)

        monkeypatch.setattr(IRConverter, "_is_stream_connection", staticmethod(fake_is_stream))
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        internal = getattr(wf, "_internal")
        spec = internal.config().spec
        assert "downstream_code" in (spec.stream_edges.get("node_stream_src") or [])
        assert "node_stream_src_error_branch" in spec.comp_configs
        graph = getattr(internal, "_graph")
        error_exec = getattr(graph.nodes["node_stream_src_error_branch"], "_executable")
        router = error_exec.router()
        routed_targets = []
        for branch in getattr(router, "_branches", []):
            routed_targets.extend(branch.target)
        assert "error_handler" in routed_targets
        assert "downstream_code" not in routed_targets

    @pytest.mark.asyncio
    async def test_outer_error_branch_filters_empty_and_rewrites_parallel_target(self, loop_ir):
        """外层 @@ 异常节点的正常批出边：过滤空/锚点 target，并保留并行 lane 改写。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _code_component("lane_a", "return {}", {"handleType": "errorBranch"}),
            _code_component("lane_b", "return {}"),
            _code_component("join_node", "return {}"),
            _code_component("error_handler", "return {}"),
        ]
        loop_ir["connections"] = [
            {"source": {"componentId": "node_start", "parallelBranchId": "p1"}, "target": {"componentId": "lane_a"}},
            {"source": {"componentId": "node_start", "parallelBranchId": "p1"}, "target": {"componentId": "lane_b"}},
            {"source": {"componentId": "lane_a"}, "target": {"componentId": "join_node", "parallelBranchId": "p1"}},
            _edge("lane_a", ""),
            _edge("lane_a", "fake_loop_output"),
            _edge("lane_a", "error_handler", "lane_a@@exception_1"),
            {"source": {"componentId": "lane_b"}, "target": {"componentId": "join_node", "parallelBranchId": "p1"}},
            _edge("join_node", "node_end"),
            _edge("error_handler", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        internal = getattr(wf, "_internal")
        spec = internal.config().spec
        graph = getattr(internal, "_graph")
        error_exec = getattr(graph.nodes["lane_a_error_branch"], "_executable")
        router = error_exec.router()
        routed_targets = []
        for branch in getattr(router, "_branches", []):
            routed_targets.extend(branch.target)
        done_ids = [
            cid for cid in spec.comp_configs
            if cid.startswith("_parallel_done__") and "__join_node__" in cid and "__lane_a" in cid
        ]
        assert done_ids, f"并行 lane_a 应生成 lane-done 标记，实际 comp_configs={list(spec.comp_configs)}"
        assert done_ids[0] in routed_targets
        assert "join_node" not in routed_targets
        assert "error_handler" in routed_targets
        assert "" not in routed_targets
        assert "fake_loop_output" not in routed_targets

    @pytest.mark.asyncio
    async def test_inline_loop_body_branch_error_attaches_to_own_router(self, loop_ir, monkeypatch):
        """inline loopBody 中的 branch 节点带 @@ 异常边时，异常边挂到自身路由器而非合成独立节点。"""
        loop = next(c for c in loop_ir["components"] if c["type"] == "jiuwen.loop")
        inline_branch = {
            "id": "inline_branch",
            "type": "jiuwen.branch",
            "configs": {
                "branches": [
                    {"id": "inline_branch-if", "boolExpression": "True"},
                    {"id": "default"},
                ],
                "exceptionProcess": {"handleType": "errorBranch"},
            },
            "inputs": {},
            "outputs": {},
        }
        inline_normal = _code_component("inline_normal", "return {}")
        inline_error = _code_component("inline_error", "return {}")
        loop["configs"]["loopBody"] = [inline_branch, inline_normal, inline_error]
        loop["configs"]["connections"] = [
            _edge(f"{loop['id']}_input", "inline_branch"),
            _edge("inline_branch", "inline_normal", "inline_branch-if"),
            _edge("inline_branch", f"{loop['id']}_output", "default"),
            _edge("inline_branch", "inline_error", "inline_branch@@exception_1"),
            _edge("inline_normal", f"{loop['id']}_output"),
            _edge("inline_error", f"{loop['id']}_output"),
        ]
        loop_ir["components"] = [
            c for c in loop_ir["components"]
            if c["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [loop]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
        ]

        captured_groups = []
        orig_start = LoopGroup.start_nodes

        def capture_group(self, nodes):
            captured_groups.append(self)
            return orig_start(self, nodes)

        monkeypatch.setattr(LoopGroup, "start_nodes", capture_group)
        await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert captured_groups
        loop_group = captured_groups[0]
        group_nodes = set(getattr(loop_group, "_node_ids", []))
        assert "inline_branch" in group_nodes
        assert "inline_branch_error_branch" not in group_nodes
        branch_exec = getattr(getattr(loop_group, "_graph").nodes["inline_branch"], "_executable")
        routed_ids = [b.branch_id for b in getattr(branch_exec.router(), "_branches", [])]
        assert "inline_branch@@exception_1" in routed_ids

    @pytest.mark.asyncio
    async def test_outer_branch_error_registered_before_default(self, loop_ir):
        """外层 jiuwen.branch 同时有 if/default/@@exception 时，异常分支必须排在 default 之前。"""
        branch_node = {
            "id": "outer_branch",
            "type": "jiuwen.branch",
            "configs": {
                "branches": [
                    {"id": "outer_branch-if", "boolExpression": "(1 == 2)"},
                    {"id": "default"},
                ],
                "exceptionProcess": {"handleType": "errorBranch"},
            },
            "inputs": {},
            "outputs": {},
        }
        loop_ir["components"] = [
            c for c in loop_ir["components"]
            if c["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            branch_node,
            _code_component("if_target", "return {}"),
            _code_component("default_target", "return {}"),
            _code_component("error_target", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", "outer_branch"),
            _edge("outer_branch", "if_target", "outer_branch-if"),
            _edge("outer_branch", "default_target", "outer_branch-default"),
            _edge("outer_branch", "error_target", "outer_branch@@exception_1"),
            _edge("if_target", "node_end"),
            _edge("default_target", "node_end"),
            _edge("error_target", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        internal = getattr(wf, "_internal")
        graph = getattr(internal, "_graph")
        branch_exec = getattr(graph.nodes["outer_branch"], "_executable")
        routed_ids = [b.branch_id for b in getattr(branch_exec.router(), "_branches", [])]
        assert routed_ids == [
            "outer_branch-if",
            "outer_branch@@exception_1",
            "outer_branch-default",
        ]


class TestLoopNestedBranchDynamicBarrier:
    """loop body 嵌套分支 + 条件汇聚的动态 barrier 端到端验证。"""

    @pytest.mark.asyncio
    async def test_nested_branch_join_completes_without_deadlock(
        self, loop_ir, _stub_code, caplog,
    ):
        """loop body 嵌套分支 + 条件汇聚:动态 barrier 接管,正常完成不死锁。"""
        # _bug_fix_log 走 INFO 级（workflow_logger 是 LazyLogger 经 LogManager 代理，
        # DEBUG 级不经标准 logging.propagate 传播，caplog 捕获不到）；显式
        # set_level(INFO) 确保 caplog 捕获 INFO 记录。生产可经日志后端调到 WARNING
        # 过滤本诊断日志（消息带 [bug-fix] 前缀，便于精确过滤）。
        caplog.set_level(logging.INFO, logger="workflow")
        # 复刻生产故障拓扑(智能调阅「合并相同事件ids」):loop body 内嵌套分支,
        # round_end(wait_for_all) 的前驱归属重叠但不相同的条件集合,静态 CNF 会
        # 把它们并成大 OR 组导致 join 提前触发/重复执行。动态 barrier 接管后,
        # is_ready 等待本次运行实际激活的前驱完成,join 每轮执行一次。
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = [
            "node_branch", "inner_branch", "lane_a", "lane_b", "lane_c",
        ]
        loop["configs"]["breakCondition"] = "True"
        loop_ir["components"] = [
            c for c in loop_ir["components"]
            if c["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            {"id": "node_branch", "type": "jiuwen.branch", "configs": {
                "branches": [{"id": "nb-if", "boolExpression": "1==1"},
                             {"id": "nb-default", "boolExpression": "True"}]}},
            {"id": "inner_branch", "type": "jiuwen.branch", "configs": {
                "branches": [{"id": "ib-b0", "boolExpression": "1==1"},
                             {"id": "ib-b1", "boolExpression": "True"}]}},
            _code_component("lane_a", "return {}"),
            _code_component("lane_b", "return {}"),
            _code_component("lane_c", "return {}"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop["id"]),
            _edge(loop["id"], "node_end"),
            _edge(f"{loop['id']}_input", "node_branch"),
            _edge("node_branch", "lane_a", "nb-if"),
            _edge("node_branch", "inner_branch", "nb-default"),
            _edge("inner_branch", "lane_b", "ib-b0"),
            _edge("inner_branch", "lane_c", "ib-b1"),
            _edge("lane_a", f"{loop['id']}_output"),
            _edge("lane_b", f"{loop['id']}_output"),
            _edge("lane_c", f"{loop['id']}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        # asyncio.wait_for 兜底:动态 barrier 若死锁(reporter 不发消息→
        # join 永等)则超时失败,而非挂死测试进程。
        chunks = await asyncio.wait_for(
            _collect(wf, "ut-nested-branch-dyn-barrier"), timeout=20)
        assert chunks, "loop body 嵌套分支应产出输出帧"
        # 动态 barrier 接管 round_end join(日志锚点 dyn-barrier applied)
        assert any("dyn-barrier applied" in r.message for r in caplog.records), (
            "loop body 嵌套分支 round_end 应触发动态 barrier 接管")
        # nb-if(1==1 恒真)路径只激活 lane_a;inner_branch 未达故 lane_b/lane_c
        # 不激活。动态 barrier 只等激活的前驱(lane_a + _loop_exit),join 执行
        # 一次不重复——这正是生产故障(join 提前/重复执行)的修复验证。
        # 注（Low 1030）：本 e2e 断言对 join 重复触发的观测力有限——lane_a 是
        # join 上游、breakCondition=True 一轮即退出，join 重复触发不会让 lane_a
        # 再执行也不让循环多跑一轮，故 count("lane_a")==1 / len(_stub_code)==1
        # 对 join 提前/重复触发近乎恒真；"lane_b/lane_c not in _stub_code" 亦恒真。
        # 真正有约束力的是 dyn-barrier applied 日志（编译期 channel swap）+ 20s
        # 超时（死锁兜底）。join 恰好就绪一次的强断言由单元测试
        # test_consume_rearms_and_late_irrelevant_pred_does_not_refire 覆盖
        # （直接断言 is_ready/consume 后迟到前驱不 refire）。保留 lane_a/len
        # 断言作为路径执行锚点。
        assert _stub_code.count("lane_a") == 1, "lane_a 应执行一次"
        assert len(_stub_code) == 1, (
            f"loop body 应仅 lane_a 单次执行，实际调用={_stub_code}")
        # lane_b/lane_c 不在 nb-if 激活路径（恒真断言，但保留作为路径锚点）
        assert "lane_b" not in _stub_code, "nb-if 路径不激活 lane_b"
        assert "lane_c" not in _stub_code, "nb-if 路径不激活 lane_c"

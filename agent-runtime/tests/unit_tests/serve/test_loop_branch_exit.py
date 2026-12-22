# -*- coding: UTF-8 -*-
"""四场景修复 UT 测试文件（入库存档，供 CI 运行）。"""
import asyncio
import json
from pathlib import Path

import pytest

from agent_runtime.extension.workflow_node.flow_code import FlowCode

from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.extension.workflow_node.intent_detection import IntentDetection
from openjiuwen.core.graph.graph import PregelGraph
from openjiuwen.core.session import execution_session_ctx
from openjiuwen.core.workflow import Workflow, WorkflowComponent, create_workflow_session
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
    async def test_loop_mixed_if_else_independent(self, loop_ir):
        """IF 直连出口、ELSE 经后续节点：IF 命中不误执行 ELSE 后续节点。"""
        for c in loop_ir["components"]:
            if c["type"] == "jiuwen.code":
                c["configs"]["exec_env"] = "local"
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = []
        async for chunk in wf.stream({"query": "查今年工资"}, create_workflow_session(session_id="ut-loop-mixed")):
            chunks.append(chunk)
        assert chunks, "混合场景应有输出帧"
        assert len(chunks) > 0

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


_PARALLEL_GROUP = "pg"


@pytest.fixture
def paced_code(monkeypatch):
    """按代码标记控制节点耗时与失败，稳定复现并行车道的到达顺序。"""
    calls = []

    async def fake_code(self, inputs, session, context):
        calls.append(session.get_component_id())
        if "slow" in self.config.code:
            await asyncio.sleep(0.05)
        if "raise" in self.config.code:
            raise RuntimeError("stubbed failure")
        return {"userFields": {"result": "ok"}}

    monkeypatch.setattr(FlowCode, "invoke", fake_code)
    return calls


def _parallel_edge(
    source: str, target: str, *, branch_id: str | None = None, fork=False, join=False
) -> dict:
    """并行分支边：车道首边的 source、汇入边的 target 带 parallelBranchId。"""
    edge = _edge(source, target, branch_id)
    if fork:
        edge["source"]["parallelBranchId"] = _PARALLEL_GROUP
    if join:
        edge["target"]["parallelBranchId"] = _PARALLEL_GROUP
    return edge


def _paced_component(node_id: str, *, slow=False, raise_=False, error_branch=False):
    code = f"# {'slow' if slow else ''} {'raise' if raise_ else ''}"
    exception = {"handleType": "errorBranch"} if error_branch else None
    return _code_component(node_id, code, exception)


def _final_chunks(chunks):
    return [chunk for chunk in chunks if chunk.type == "workflow_final"]


class TestParallelJoinConvergence:
    """并行车道汇聚回归（P0-1 循环体内并行汇聚 / P0-2 车道末端异常分支）。"""

    @pytest.mark.asyncio
    async def test_lanes_inside_loop_join_after_both_lanes_each_round(
        self, loop_ir, paced_code
    ):
        """P0-1：循环体内 A | B->B1->B2 汇入 J，J 每轮只在两条车道都结束后执行一次。"""
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["A", "B", "B1", "B2", "J"]
        loop["configs"].pop("breakCondition", None)
        loop["inputs"]["numLoopVar"] = 2
        loop_id = loop["id"]
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _paced_component("A"),
            _paced_component("B", slow=True),
            _paced_component("B1", slow=True),
            _paced_component("B2", slow=True),
            _paced_component("J"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop_id),
            _edge(loop_id, "node_end"),
            _parallel_edge(f"{loop_id}_input", "A", fork=True),
            _parallel_edge(f"{loop_id}_input", "B", fork=True),
            _parallel_edge("A", "J", join=True),
            _edge("B", "B1"),
            _edge("B1", "B2"),
            _parallel_edge("B2", "J", join=True),
            _edge("J", f"{loop_id}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, "ut-parallel-join-in-loop")
        assert paced_code.count("J") == 2, "汇聚节点每轮应只执行一次"
        for round_calls in (paced_code[:5], paced_code[5:]):
            assert set(round_calls) == {"A", "B", "B1", "B2", "J"}
            assert round_calls[-1] == "J", "短车道结束时汇聚节点被提前触发"
        assert len(_final_chunks(chunks)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing", [False, True])
    async def test_error_route_of_lane_end_node_joins(
        self, loop_ir, paced_code, failing
    ):
        """P0-2：车道末端节点配异常分支，成功和失败后汇聚节点都应执行。"""
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _paced_component("T1", raise_=failing, error_branch=True),
            _paced_component("T2", slow=True),
            _paced_component("E"),
            _paced_component("J"),
        ]
        loop_ir["connections"] = [
            _parallel_edge("node_start", "T1", fork=True),
            _parallel_edge("node_start", "T2", fork=True),
            _parallel_edge("T1", "J", join=True),
            _parallel_edge("T2", "J", join=True),
            _edge("T1", "E", "T1@@exception_1"),
            _edge("E", "J"),
            _edge("J", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, f"ut-lane-end-error-joins-{failing}")
        assert paced_code.count("E") == int(failing)
        assert paced_code.count("J") == 1, "车道末端节点走异常分支后汇聚节点未执行"
        assert len(_final_chunks(chunks)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing", [False, True])
    async def test_loop_entry_fork_with_lane_end_error_branch_waits_for_long_lane(
        self, loop_ir, paced_code, failing
    ):
        """循环入口扇出 + 短车道末端异常分支：J 在长车道完成后执行且只执行一次。

        车道边以 {loop}_input 为 fork source，循环计划必须把它当作 fork，
        否则 T1 的异常路由正常目标不经 lane-done 改写，成功路径会提前触发 J。
        """
        loop = loop_ir["components"][2]
        loop["configs"]["loopBody"] = ["T1", "T2", "T3", "T4", "T5", "E", "J"]
        loop["configs"].pop("breakCondition", None)
        loop["inputs"]["numLoopVar"] = 1
        loop_id = loop["id"]
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end", "jiuwen.loop"}
        ] + [
            _paced_component("T1", raise_=failing, error_branch=True),
            _paced_component("T2", slow=True),
            _paced_component("T3", slow=True),
            _paced_component("T4", slow=True),
            _paced_component("T5", slow=True),
            _paced_component("E"),
            _paced_component("J"),
        ]
        loop_ir["connections"] = [
            _edge("node_start", loop_id),
            _edge(loop_id, "node_end"),
            _parallel_edge(f"{loop_id}_input", "T1", fork=True),
            _parallel_edge(f"{loop_id}_input", "T2", fork=True),
            _parallel_edge("T1", "J", join=True),
            _edge("T1", "E", "T1@@exception_1"),
            _edge("E", "J"),
            _edge("T2", "T3"),
            _edge("T3", "T4"),
            _edge("T4", "T5"),
            _parallel_edge("T5", "J", join=True),
            _edge("J", f"{loop_id}_output"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, f"ut-loop-entry-fork-error-branch-{failing}")
        assert paced_code.count("E") == int(failing)
        assert paced_code.count("J") == 1, "汇聚节点应只在全部车道完成后执行一次"
        assert paced_code[-1] == "J", "汇聚节点在长车道完成前被提前触发"
        assert len(_final_chunks(chunks)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("marked", [False, True])
    async def test_error_edge_directly_to_join_waits_for_other_lanes(
        self, loop_ir, paced_code, marked
    ):
        """车道末端的异常边直连汇聚点：失败路径也要等另一条车道完成后触发 J。

        marked 表示异常边的 target 是否带 parallelBranchId（前后端两种标注）。
        """
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _paced_component("T1", raise_=True, error_branch=True),
            _paced_component("T2", slow=True),
            _paced_component("T3", slow=True),
            _paced_component("T4", slow=True),
            _paced_component("T5", slow=True),
            _paced_component("J"),
        ]
        loop_ir["connections"] = [
            _parallel_edge("node_start", "T1", fork=True),
            _parallel_edge("node_start", "T2", fork=True),
            _parallel_edge("T1", "J", join=True),
            _parallel_edge("T1", "J", branch_id="T1@@exception_1", join=marked),
            _edge("T2", "T3"),
            _edge("T3", "T4"),
            _edge("T4", "T5"),
            _parallel_edge("T5", "J", join=True),
            _edge("J", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, f"ut-error-edge-direct-to-join-{marked}")
        assert paced_code.count("J") == 1, "汇聚节点应只执行一次"
        assert paced_code[-1] == "J", "异常边直连汇聚时 J 在另一条车道完成前执行"
        assert len(_final_chunks(chunks)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("failing", [False, True])
    async def test_error_edge_to_join_via_intermediate_normal_path_waits_for_other_lanes(
        self, loop_ir, paced_code, failing
    ):
        """车道正常路径经中间节点 E 汇入 J、异常边直连 J（target 带 parallelBranchId）。

        此时 plan 只登记 (T1, J, T1@@exception_1) 而没有 (T1, J, None)，异常边
        改写必须先按 branchId 查询，否则异常分支绕过 lane-done 直连 J 提前触发。
        """
        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            _paced_component("T1", raise_=failing, error_branch=True),
            _paced_component("T2", slow=True),
            _paced_component("T3", slow=True),
            _paced_component("T4", slow=True),
            _paced_component("T5", slow=True),
            _paced_component("E"),
            _paced_component("J"),
        ]
        loop_ir["connections"] = [
            _parallel_edge("node_start", "T1", fork=True),
            _parallel_edge("node_start", "T2", fork=True),
            _edge("T1", "E"),
            _parallel_edge("E", "J", join=True),
            _parallel_edge("T1", "J", branch_id="T1@@exception_1", join=True),
            _edge("T2", "T3"),
            _edge("T3", "T4"),
            _edge("T4", "T5"),
            _parallel_edge("T5", "J", join=True),
            _edge("J", "node_end"),
        ]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(wf, f"ut-error-edge-to-join-via-intermediate-{failing}")
        assert paced_code.count("E") == int(not failing)
        assert paced_code.count("J") == 1, "汇聚节点应只执行一次"
        assert paced_code[-1] == "J", "异常边绕过 lane-done 直连汇聚，J 在长车道完成前执行"
        assert len(_final_chunks(chunks)) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exception_direct", [False, True])
    @pytest.mark.parametrize("failing", [False, True])
    async def test_streaming_lane_terminal_with_error_branch_joins_once(
        self, loop_ir, paced_code, monkeypatch, failing, exception_direct
    ):
        """流式车道末端（stream=true 的 LLM）配异常分支、汇聚点为 End：成功路径不得报 112052。

        流式末端不进 lane_sentinels，其 lane-done 是 TRANSFORM；异常路由组件的 "True"/异常边
        若 batch 直连该 lane-done，节点正常结束时流分片已消费完，再被触发即报 'no stream data in'。
        exception_direct 表示异常边直连汇聚点（target 带 parallelBranchId），否则经中间节点 E 汇入。
        """
        llm_calls = []

        class _StubStreamLLM(WorkflowComponent):
            async def stream(self, inputs, session, context):
                llm_calls.append(session.get_component_id())
                # 与 LLMChain._stream_real_time 的分片形状一致：{userFields: {raw_output: 片段}}
                for chunk in ("a", "b", "c"):
                    await asyncio.sleep(0.01)
                    yield {"userFields": {"raw_output": chunk}}
                yield {"userFields": {"final_output": {"raw_output": "abc"}}}

            def get_stream_output(self):
                # 流式节点结束后引擎据此写回节点输出；失败以 result='1' 交给节点级异常路由
                return {"result": "1" if failing else "0", "userFields": {"raw_output": "abc"}}

        original_create = IRConverter._create_component

        async def _mock_create(node, global_model, *, node_by_id=None, ir_connections=None):
            if node.get("type") == "jiuwen.llm":
                return _StubStreamLLM(), "jiuwen.llm", dict(node.get("configs") or {})
            return await original_create(
                node, global_model, node_by_id=node_by_id, ir_connections=ir_connections
            )

        monkeypatch.setattr(IRConverter, "_create_component", staticmethod(_mock_create))

        from jiuwen.extension.workflow_node.end import End

        original_transform = End.transform
        end_triggers = []

        async def traced_transform(self, inputs, session, context):
            end_triggers.append(session.get_component_id())
            async for frame in original_transform(self, inputs, session, context):
                yield frame

        monkeypatch.setattr(End, "transform", traced_transform)

        loop_ir["components"] = [
            component for component in loop_ir["components"]
            if component["type"] in {"jiuwen.start", "jiuwen.end"}
        ] + [
            {
                "id": "L",
                "type": "jiuwen.llm",
                "configs": {
                    "stream": True,
                    "responseFormat": {"type": "text"},
                    "exceptionProcess": {"handleType": "errorBranch"},
                },
                "inputs": {"userFields": {"query": "hello"}},
            },
            _paced_component("T2", slow=True),
            _paced_component("T3", slow=True),
            _paced_component("T4", slow=True),
            _paced_component("T5", slow=True),
            _paced_component("E"),
        ]
        for component in loop_ir["components"]:
            if component["type"] == "jiuwen.end":
                component["inputs"] = {"userFields": {"result": "${L.userFields.raw_output}"}}
                component["configs"]["userFields"]["inputs"][0]["value"] = "${L.userFields.raw_output}"
        loop_ir["connections"] = [
            _parallel_edge("node_start", "L", fork=True),
            _parallel_edge("node_start", "T2", fork=True),
            _parallel_edge("L", "node_end", join=True),
            _edge("T2", "T3"),
            _edge("T3", "T4"),
            _edge("T4", "T5"),
            _parallel_edge("T5", "node_end", join=True),
        ]
        if exception_direct:
            loop_ir["connections"].append(
                _parallel_edge("L", "node_end", branch_id="L@@exception_1", join=True)
            )
        else:
            loop_ir["connections"] += [_edge("L", "E", "L@@exception_1"), _edge("E", "node_end")]
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        chunks = await _collect(
            wf, f"ut-stream-lane-terminal-error-branch-{failing}-{exception_direct}"
        )
        finals = _final_chunks(chunks)
        assert llm_calls == ["L"], "流式车道末端应执行一次"
        assert end_triggers == ["node_end"], "汇聚点应只触发一次"
        assert set(paced_code) == {"T2", "T3", "T4", "T5"} | (
            {"E"} if failing and not exception_direct else set()
        )
        assert len(finals) == 1
        assert finals[0].payload["answer"] == "abc", "流式车道的输出应完整送达汇聚点"

# -*- coding: UTF-8 -*-
"""四场景修复 UT 测试文件（入库存档，供 CI 运行）。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from agent_runtime.extension.workflow_node.flow_code import FlowCode

from jiuwen.extension.patches import workflow_sub_stream_patch
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.extension.workflow_node.intent_detection import IntentDetection
from openjiuwen.core.graph.graph import CompiledGraph
from openjiuwen.core.session import execution_session_ctx
from openjiuwen.core.workflow import create_workflow_session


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
        if "raise" in self._conf.code:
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
    async def test_two_loops_route_error_to_owner(self, loop_ir):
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
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        groups = {}
        for node_id, vertex in wf._internal._graph.get_nodes().items():
            component = getattr(vertex, "_executable", None)
            if hasattr(component, "_loop_group"):
                groups[node_id] = component._loop_group
        second_group = groups["second_loop"]
        assert "second_code_error_branch" in second_group._workflow_spec.comp_configs
        assert "_loop_exit_second_loop" in second_group._workflow_spec.comp_configs
        assert "_loop_exit_second_loop" in second_group._end_nodes
        first_group = groups[first_loop["id"]]
        assert "second_code_error_branch" not in first_group._workflow_spec.comp_configs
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
        loop_group = wf._internal._graph.get_nodes()[loop["id"]]._executable._loop_group
        exit_id = f"_loop_exit_{loop['id']}"
        break_branch_id = f"_break_branch_{loop['id']}"
        round_end_id = f"_round_end_{loop['id']}"
        assert exit_id in loop_group._end_nodes
        assert (exit_id, round_end_id) in loop_group._graph.edges
        assert (round_end_id, break_branch_id) in loop_group._graph.edges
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
        loop_group = wf._internal._graph.get_nodes()["node_1796045678469"]._executable._loop_group
        intent = loop_group._graph.get_nodes()[intent_id]._executable
        assert await _collect(wf, "ut-intent-error-recovery")
        assert any(
            branch.branch_id == f"{intent_id}@@exception_1"
            and branch.target == [f"_loop_exit_{loop_intend_ir['components'][2]['id']}"]
            for branch in intent._router._branches
        )

    @pytest.mark.asyncio
    async def test_error_route_runs_handler_before_loop_exit(
        self, loop_intend_ir, _stub_code, monkeypatch
    ):
        """原检视形态：意图异常边经处理节点，再离开循环。"""
        # Timeout recovery dispatches in the parent task, even when the
        # static-graph wrapper has not installed the workflow session.
        monkeypatch.setattr(CompiledGraph, "_invoke", workflow_sub_stream_patch._patched_compiled_invoke)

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
    async def test_outer_cid_error_port_builds(self, loop_ir):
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
        wf = await IRConverter.build_openjiuwen_workflow_from_ir(loop_ir)
        assert "node_cid_error_branch" in wf._internal._workflow_spec.comp_configs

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

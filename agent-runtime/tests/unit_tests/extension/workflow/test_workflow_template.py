# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# 白盒单测：模板提取/重放断言需直接检查引擎内部图结构与组件私有属性（无公开观测入口）。
# pylint: disable=protected-access
"""WorkflowTemplate：从已构建 Workflow 提取静态模板，每请求实例化全新 Workflow。

核心断言：
- 模板实例化得到的 Workflow/组件实例彼此独立（不复用共享可变实例）；
- 拓扑、schema、abilities、分支路由、End mix 配置与原型一致；
- LazyWorkflow 每次 instantiate 返回全新 Workflow，模板只物化一次。
"""
import copy
import json
from pathlib import Path

import pytest

import jiuwen.serve.controllers.execution.ir_converter  # noqa: F401
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.extension.workflow.workflow_template import WorkflowTemplate

_IR_DIR = Path(__file__).resolve().parents[3] / "resource" / "ir_file"


def _load_ir(name: str) -> dict:
    return json.loads((_IR_DIR / name).read_text(encoding="utf-8"))


async def _build(name: str):
    return await IRConverter.build_openjiuwen_workflow_from_ir(_load_ir(name))


def _component_ids(wf):
    return set(wf._internal._graph.nodes.keys())


def _branch_component_ids(wf):
    return [
        node_id
        for node_id, vertex in wf._internal._graph.nodes.items()
        if hasattr(vertex._executable, "_router")
    ]


@pytest.mark.asyncio
async def test_template_instantiate_creates_fresh_components():
    proto = await _build("workflow_code.json")
    tpl = WorkflowTemplate.try_from_workflow(proto)
    assert tpl is not None

    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()

    assert wf1 is not wf2
    assert _component_ids(wf1) == _component_ids(proto)
    assert _component_ids(wf2) == _component_ids(proto)
    for comp_id in _component_ids(proto):
        c0 = proto._internal._graph.nodes[comp_id]._executable
        c1 = wf1._internal._graph.nodes[comp_id]._executable
        c2 = wf2._internal._graph.nodes[comp_id]._executable
        assert c1 is not c0
        assert c2 is not c0
        assert c1 is not c2

    spec0 = proto._internal._workflow_config.spec
    spec1 = wf1._internal._workflow_config.spec
    assert spec1.edges == spec0.edges
    assert spec1.stream_edges == spec0.stream_edges
    assert spec1.start_nodes == spec0.start_nodes
    assert set(wf1._internal._graph.waits) == set(proto._internal._graph.waits)
    assert wf1._end_comp_id == proto._end_comp_id
    assert wf1._is_streaming == proto._is_streaming
    for comp_id, node_spec in spec0.comp_configs.items():
        new_spec = spec1.comp_configs[comp_id]
        assert new_spec.abilities == node_spec.abilities
        assert new_spec.timeout == node_spec.timeout
        assert new_spec.max_retries == node_spec.max_retries
        assert new_spec.name == node_spec.name
        assert new_spec.io_configs == node_spec.io_configs
        assert new_spec.stream_io_configs == node_spec.stream_io_configs
        # 新 workflow 的 abilities 列表不能与模板/其他实例共享
        if node_spec.abilities:
            assert new_spec.abilities is not node_spec.abilities


@pytest.mark.asyncio
async def test_template_preserves_branch_router_definitions():
    proto = await _build("workflow_branch.json")
    tpl = WorkflowTemplate.try_from_workflow(proto)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()

    branch_ids = _branch_component_ids(proto)
    assert branch_ids
    for comp_id in branch_ids:
        router0 = proto._internal._graph.nodes[comp_id]._executable._router
        router1 = wf1._internal._graph.nodes[comp_id]._executable._router
        router2 = wf2._internal._graph.nodes[comp_id]._executable._router
        assert router1 is not router0
        assert router2 is not router0
        assert router1 is not router2
        assert router1.all_targets == router0.all_targets
        assert len(router1._branches) == len(router0._branches)
        assert [b.branch_id for b in router1._branches] == [
            b.branch_id for b in router0._branches
        ]
        assert [b.target for b in router1._branches] == [
            b.target for b in router0._branches
        ]
    # 分支目标关系在 graph 层也一致
    assert set(wf1._internal._graph.branch_targets) == set(
        proto._internal._graph.branch_targets
    )
    assert wf1._internal._graph.branch_targets == proto._internal._graph.branch_targets


@pytest.mark.asyncio
async def test_template_preserves_loop_components_fresh():
    proto = await _build("workflow_loop.json")
    tpl = WorkflowTemplate.try_from_workflow(proto)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()

    from openjiuwen.core.workflow.components.flow.loop.loop_comp import LoopComponent

    loop_ids = [
        nid
        for nid, v in proto._internal._graph.nodes.items()
        if isinstance(v._executable, LoopComponent)
    ]
    assert loop_ids
    for loop_id in loop_ids:
        l0 = proto._internal._graph.nodes[loop_id]._executable
        l1 = wf1._internal._graph.nodes[loop_id]._executable
        l2 = wf2._internal._graph.nodes[loop_id]._executable
        assert l1 is not l0 and l2 is not l0 and l1 is not l2
        assert l1._loop_group is not l0._loop_group
        assert l1._loop_group is not l2._loop_group
        assert l1._output_schema == l0._output_schema
        assert set(l1._loop_group._graph.nodes) == set(l0._loop_group._graph.nodes)
        for nid in l0._loop_group._graph.nodes:
            assert (
                l1._loop_group._graph.nodes[nid]._executable
                is not l0._loop_group._graph.nodes[nid]._executable
            )
        assert l1._loop_group._start_nodes == l0._loop_group._start_nodes
        assert l1._loop_group._end_nodes == l0._loop_group._end_nodes
        assert l1._loop_group._workflow_spec.edges == l0._loop_group._workflow_spec.edges
        assert (
            l1._loop_group._workflow_spec.stream_edges
            == l0._loop_group._workflow_spec.stream_edges
        )


@pytest.mark.asyncio
async def test_template_preserves_end_mix_configuration():
    proto = await _build("workflow_message.json")
    # 模拟 mix End 的构建期配置
    end_id = proto._end_comp_id
    end_comp = proto._internal._graph.nodes[end_id]._executable
    end_comp.set_expect_mix(True)
    end_comp.set_batch_input_refs({"answer": "${node_1781166866717.userFields.query}"})
    tpl = WorkflowTemplate.try_from_workflow(proto)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()
    new_end1 = wf1._internal._graph.nodes[end_id]._executable
    new_end2 = wf2._internal._graph.nodes[end_id]._executable
    assert new_end1 is not end_comp
    assert new_end1 is not new_end2
    assert new_end1._expect_mix is True
    assert new_end2._expect_mix is True
    assert new_end1._batch_input_refs == end_comp._batch_input_refs
    assert new_end1._batch_input_refs is not end_comp._batch_input_refs
    assert new_end1._batch_input_refs is not new_end2._batch_input_refs
    assert new_end1._exec_states is not end_comp._exec_states
    assert new_end1._exec_states is not new_end2._exec_states


@pytest.mark.asyncio
async def test_lazy_workflow_instantiate_returns_fresh_instance_each_call():
    ir_data = _load_ir("workflow_message.json")
    lazy = await IRConverter.async_ir_to_workflow(ir_data)
    wf1 = await lazy.instantiate()
    wf2 = await lazy.instantiate()
    assert wf1 is not wf2
    for comp_id in wf1._internal._graph.nodes:
        assert (
            wf1._internal._graph.nodes[comp_id]._executable
            is not wf2._internal._graph.nodes[comp_id]._executable
        )


@pytest.mark.asyncio
async def test_template_freeze_does_not_modify_proto_or_ir():
    ir_data = _load_ir("workflow_code.json")
    snapshot = copy.deepcopy(ir_data)
    proto = await IRConverter.build_openjiuwen_workflow_from_ir(ir_data)
    tpl = WorkflowTemplate.try_from_workflow(proto)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    assert wf1 is not proto
    assert ir_data == snapshot


@pytest.mark.asyncio
async def test_template_extraction_covers_all_ir_fixtures():
    """全部可离线构建的 IR fixture 都必须能提取模板并实例化出新图。"""
    skipped = {"llm_react_amap.json"}  # 构建期需模型服务配置，单测环境不可构建
    checked = 0
    for path in sorted(_IR_DIR.glob("*.json")):
        if path.name in skipped:
            continue
        ir = json.loads(path.read_text(encoding="utf-8"))
        proto = await IRConverter.build_openjiuwen_workflow_from_ir(ir)
        tpl = WorkflowTemplate.try_from_workflow(proto)
        assert tpl is not None, f"{path.name} 模板提取失败"
        wf1 = await tpl.instantiate()
        wf2 = await tpl.instantiate()
        assert wf1 is not wf2
        assert set(wf1._internal._graph.nodes) == set(proto._internal._graph.nodes)
        assert set(wf2._internal._graph.nodes) == set(proto._internal._graph.nodes)
        checked += 1
    assert checked >= 10


@pytest.mark.asyncio
async def test_template_mode_off_falls_back_to_shared_instance(monkeypatch):
    from agent_runtime.common.config import settings

    monkeypatch.setattr(settings.cache, "workflow_template_mode", "off", raising=False)
    lazy = await IRConverter.async_ir_to_workflow(_load_ir("workflow_message.json"))
    wf1 = await lazy.instantiate()
    wf2 = await lazy.instantiate()
    assert wf1 is wf2
    assert lazy._template is None
    assert lazy._workflow is wf1


@pytest.mark.asyncio
async def test_template_unavailable_falls_back_to_fresh_build_per_call(monkeypatch):
    ir_data = _load_ir("workflow_message.json")
    lazy = await IRConverter.async_ir_to_workflow(ir_data)
    monkeypatch.setattr(
        WorkflowTemplate, "try_from_workflow", classmethod(lambda cls, wf: None)
    )
    wf1 = await lazy.instantiate()
    wf2 = await lazy.instantiate()
    wf3 = await lazy.instantiate()
    assert wf1 is not wf2 and wf2 is not wf3 and wf1 is not wf3
    for wf_other in (wf2, wf3):
        for comp_id in wf1._internal._graph.nodes:
            assert (
                wf1._internal._graph.nodes[comp_id]._executable
                is not wf_other._internal._graph.nodes[comp_id]._executable
            )


@pytest.mark.asyncio
async def test_first_instantiate_skips_template_extraction(monkeypatch):
    """首请求（试运行/未发布路径）不提取模板，避免一次性请求的额外开销。"""
    extracted = []
    orig_try_from = WorkflowTemplate.try_from_workflow.__func__

    def spy_try_from(cls, wf):
        extracted.append(wf)
        return orig_try_from(cls, wf)

    monkeypatch.setattr(
        WorkflowTemplate, "try_from_workflow", classmethod(spy_try_from)
    )
    lazy = await IRConverter.async_ir_to_workflow(_load_ir("workflow_message.json"))
    wf1 = await lazy.instantiate()
    assert extracted == []
    assert lazy._template is None
    wf2 = await lazy.instantiate()
    assert len(extracted) == 1
    assert wf2 is not wf1
    wf3 = await lazy.instantiate()
    assert len(extracted) == 1
    assert wf3 is not wf2


@pytest.mark.asyncio
async def test_template_preserves_list_barrier_edges():
    """list 源 barrier 边必须原样保留，不能退化为多条独立触发边。"""
    from openjiuwen.core.workflow import Workflow, WorkflowCard
    from jiuwen.extension.workflow.workflow_template import record_component

    class _Dummy:
        def add_component(self, graph, node_id, wait_for_all=False):
            graph.add_node(node_id, self, wait_for_all=wait_for_all)

    wf = Workflow(card=WorkflowCard(name="wf", id="wf", version="1.0"))
    wf.add_workflow_comp("lane_a", record_component(_Dummy()))
    wf.add_workflow_comp("lane_b", record_component(_Dummy()))
    wf.add_workflow_comp("join", record_component(_Dummy()), wait_for_all=True)
    wf._internal.start_comp("lane_a")
    wf._internal.start_comp("lane_b")
    wf.add_connection(["lane_a", "lane_b"], "join")
    wf._internal.end_comp("join")

    tpl = WorkflowTemplate.try_from_workflow(wf)
    assert tpl is not None
    clone = await tpl.instantiate()
    edges = clone._internal._graph.edges
    barrier_edges = [
        (source, target)
        for source, target in edges
        if isinstance(source, list) and source == ["lane_a", "lane_b"]
    ]
    assert barrier_edges == [(["lane_a", "lane_b"], "join")]
    assert len(clone._internal._graph.edges) == len(wf._internal._graph.edges)
    # 不能拆成两条独立边分别触发 join
    flat_to_join = [
        (source, target)
        for source, target in edges
        if target == "join" and source in ("lane_a", "lane_b")
    ]
    assert flat_to_join == []


@pytest.mark.asyncio
async def test_replay_edges_handles_str_start_and_multi_source_end():
    """START/END 特殊边兼容裸字符串源与多源 END 边，不静默接错边。"""
    from openjiuwen.core.graph.pregel import END, START
    from openjiuwen.core.workflow import Workflow, WorkflowCard
    from jiuwen.extension.workflow.workflow_template import (
        _normalize_edges,
        record_component,
    )

    class _Dummy:
        def add_component(self, graph, node_id, wait_for_all=False):
            graph.add_node(node_id, self, wait_for_all=wait_for_all)

    wf = Workflow(card=WorkflowCard(name="wf", id="wf-special", version="1.0"))
    wf.add_workflow_comp("a", record_component(_Dummy()))
    wf.add_workflow_comp("b", record_component(_Dummy()))
    wf._internal.start_comp("a")
    wf._internal.start_comp("b")
    wf._internal.end_comp("a")
    wf._internal.end_comp("b")
    normalized_proto_edges = sorted(
        _normalize_edges(wf._internal._graph.edges)
    )
    # 构造裸字符串 START 源 + 多源 list END 边
    new_edges = []
    for source, target in wf._internal._graph.edges:
        if target == END:
            continue
        if isinstance(source, list) and source == [START]:
            new_edges.append((START, target))
        else:
            new_edges.append((source, target))
    new_edges.append((["a", "b"], END))
    wf._internal._graph.edges = new_edges

    tpl = WorkflowTemplate.try_from_workflow(wf)
    assert tpl is not None
    clone = await tpl.instantiate()
    assert sorted(_normalize_edges(clone._internal._graph.edges)) == (
        normalized_proto_edges
    )
    for node_id in ("a", "b"):
        assert clone._internal._graph.nodes[node_id].is_end_node is True


@pytest.mark.asyncio
async def test_recipe_schema_and_extra_attrs_isolated_per_instance():
    """构造配方 / schema / 构建期属性按实例复制，不跨请求共享可变容器。"""
    from openjiuwen.core.workflow import Workflow, WorkflowCard
    from jiuwen.extension.workflow.workflow_template import record_component

    class _Dummy:
        def __init__(self, conf):
            self.conf = conf

        def add_component(self, graph, node_id, wait_for_all=False):
            graph.add_node(node_id, self, wait_for_all=wait_for_all)

    config = {"nested": {"items": ["seed"]}}
    schema = {"userFields": {"q": {"nested": "v"}}}
    wf = Workflow(card=WorkflowCard(name="wf", id="wf-copy", version="1.0"))
    proto_comp = record_component(_Dummy(config), _Dummy, config)
    proto_comp._node_def = {"nested": {"x": 1}}
    proto_comp._workflow_node_ids = {"d"}
    proto_comp._batch_input_refs = {"out": "${d.userFields.q}"}
    wf.add_workflow_comp("d", proto_comp, inputs_schema=schema)
    wf._internal.start_comp("d")
    wf._internal.end_comp("d")

    tpl = WorkflowTemplate.try_from_workflow(wf)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()
    c1 = wf1._internal._graph.nodes["d"]._executable
    c2 = wf2._internal._graph.nodes["d"]._executable
    assert c1 is not proto_comp and c2 is not proto_comp and c1 is not c2

    # 构造参数（含嵌套容器）逐实例隔离
    assert c1.conf is not c2.conf
    assert c1.conf is not config
    assert c1.conf["nested"] is not c2.conf["nested"]
    c1.conf["nested"]["items"].append("mutated")
    assert c2.conf["nested"]["items"] == ["seed"]
    assert config["nested"]["items"] == ["seed"]

    # schema / 构建期属性逐实例隔离
    spec1 = wf1._internal._workflow_config.spec.comp_configs["d"]
    spec2 = wf2._internal._workflow_config.spec.comp_configs["d"]
    assert spec1.io_configs.inputs_schema is not spec2.io_configs.inputs_schema
    spec1.io_configs.inputs_schema["userFields"]["q"]["nested"] = "changed"
    assert spec2.io_configs.inputs_schema["userFields"]["q"]["nested"] == "v"
    assert c1._node_def is not c2._node_def
    assert c1._node_def["nested"] is not c2._node_def["nested"]
    c1._node_def["nested"]["x"] = 2
    assert c2._node_def["nested"]["x"] == 1
    # _workflow_node_ids 为模板冻结的只读快照：实例共享同一份，但不与原型共享
    assert c1._workflow_node_ids is c2._workflow_node_ids
    assert c1._workflow_node_ids is not proto_comp._workflow_node_ids
    assert c1._batch_input_refs is not c2._batch_input_refs


def test_branch_snapshot_normalizes_string_target():
    """branch.target 为字符串时快照不能拆成字符列表。"""
    from types import SimpleNamespace
    from openjiuwen.core.workflow.components.flow.branch_router import BranchRouter
    from jiuwen.extension.workflow.workflow_template import (
        _restore_branch_specs,
        _snapshot_branch_specs,
    )

    router = BranchRouter()
    router._branches.append(
        SimpleNamespace(_condition=lambda: True, target="node_1", branch_id="b1")
    )
    snapshot = _snapshot_branch_specs(SimpleNamespace(_router=router))
    branches = snapshot["branches"]
    assert len(branches) == 1
    assert branches[0][1] == ["node_1"]
    assert branches[0][2] == "b1"

    restored = SimpleNamespace(_router=BranchRouter())
    _restore_branch_specs(restored, snapshot)
    assert restored._router._branches[0].target == ["node_1"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("on", True),
        (" ON ", True),
        ("true", True),
        ("1", True),
        (True, True),
        ("off", False),
        (" OFF ", False),
        ("false", False),
        ("0", False),
        (False, False),
        ("enabled", True),
        (None, True),
    ],
)
def test_template_mode_enabled_normalization(monkeypatch, raw, expected):
    from agent_runtime.common.config import settings
    from jiuwen.extension.workflow.lazy_workflow import LazyWorkflow

    monkeypatch.setattr(
        settings.cache, "workflow_template_mode", raw, raising=False
    )
    assert LazyWorkflow._template_mode_enabled() is expected


@pytest.mark.asyncio
async def test_loop_group_card_id_stable_across_builds_and_template_instances():
    """LoopGroup card.id 必须稳定，避免跨请求 checkpoint scope 漂移。"""
    from openjiuwen.core.workflow.components.flow.loop.loop_comp import LoopComponent

    def _loop_card_ids(wf):
        ids = []
        for vertex in wf._internal._graph.nodes.values():
            comp = vertex._executable
            if isinstance(comp, LoopComponent):
                ids.append(comp._loop_group.config().card.id)
        return ids

    proto1 = await _build("workflow_loop.json")
    proto2 = await _build("workflow_loop.json")
    ids1 = _loop_card_ids(proto1)
    ids2 = _loop_card_ids(proto2)
    assert ids1 and ids1 == ids2
    tpl = WorkflowTemplate.try_from_workflow(proto1)
    assert tpl is not None
    wf1 = await tpl.instantiate()
    wf2 = await tpl.instantiate()
    assert _loop_card_ids(wf1) == ids1
    assert _loop_card_ids(wf2) == ids1


@pytest.mark.asyncio
async def test_template_instantiate_failure_falls_back_to_full_build(monkeypatch):
    """模板实例化抛错时清空模板并降级整图构建，避免后续请求持续踩雷。"""
    lazy = await IRConverter.async_ir_to_workflow(_load_ir("workflow_message.json"))
    wf1 = await lazy.instantiate()
    wf2 = await lazy.instantiate()
    assert wf1 is not wf2
    assert lazy._template is not None

    async def _broken_instantiate(self):
        raise RuntimeError("template instantiate broken")

    monkeypatch.setattr(WorkflowTemplate, "instantiate", _broken_instantiate)
    wf3 = await lazy.instantiate()
    assert lazy._template is None
    assert wf3 is not wf2
    wf4 = await lazy.instantiate()
    assert wf4 is not wf3
    for comp_id in wf3._internal._graph.nodes:
        assert (
            wf3._internal._graph.nodes[comp_id]._executable
            is not wf4._internal._graph.nodes[comp_id]._executable
        )


def test_flow_agent_template_clone_factory_isolated():
    """FlowAgent 模板克隆工厂：配置逐实例复制，model/tools 只读共享。"""
    from jiuwen.extension.workflow_node.flow_agent import (
        FlowAgent,
        FlowAgentConfig,
    )

    cfg = FlowAgentConfig(system_prompt="prompt", max_iteration=3)
    model = object()
    tool = object()
    agent = FlowAgent(config=cfg, tools=[tool], model=model)
    factory = agent.template_clone_factory()
    clone1 = factory()
    clone2 = factory()
    assert clone1 is not agent and clone2 is not agent and clone1 is not clone2
    assert clone1._config is not cfg
    assert clone1._config == cfg
    assert clone1._config is not clone2._config
    assert clone1._tools == [tool]
    assert clone1._tools is not agent._tools
    assert clone1._tools is not clone2._tools
    assert clone1._model is model and clone2._model is model


@pytest.mark.asyncio
async def test_llm_react_template_instantiate_reuses_converted_parts(monkeypatch):
    """LLMReAct 模板克隆不重跑 provider/工具加载，每请求仍为全新 FlowAgent。"""
    from unittest.mock import AsyncMock, MagicMock
    from openjiuwen.core.workflow import Workflow, WorkflowCard
    from jiuwen.serve.controllers.execution import ir_converter as ic
    from jiuwen.extension.workflow_node.flow_agent import FlowAgent

    configs = {
        "systemPrompt": "p",
        "model": {
            "modelName": "m",
            "extension": {"authId": "a"},
            "modelType": "LLM",
        },
        "plugins": [],
    }
    provider = AsyncMock()
    llm_conf = MagicMock()
    llm_conf.model_client_config.request_scoped_auth = False
    provider.get_llm_config = AsyncMock(return_value=llm_conf)
    model_obj = MagicMock()
    import openjiuwen.core.foundation.llm as llm_module
    import agent_runtime.common.trace_compat as trace_compat

    monkeypatch.setattr(ic, "_get_model_config_provider", lambda: provider)
    monkeypatch.setattr(
        llm_module, "Model", lambda *a, **kwargs: model_obj
    )
    monkeypatch.setattr(
        trace_compat,
        "build_traced_model",
        lambda model, **kwargs: model,
    )

    component_info = await IRConverter._create_component(
        {"id": "agent", "name": "Agent", "type": "jiuwen.LLMReAct",
         "configs": configs},
        None,
    )
    component = component_info[0]
    wf = Workflow(card=WorkflowCard(name="wf", id="wf-react", version="1.0"))
    wf.add_workflow_comp("agent", component)
    wf._internal.start_comp("agent")
    wf._internal.end_comp("agent")

    tpl = WorkflowTemplate.try_from_workflow(wf)
    assert tpl is not None
    w1 = await tpl.instantiate()
    w2 = await tpl.instantiate()
    assert provider.get_llm_config.await_count == 1
    c1 = w1._internal._graph.nodes["agent"]._executable
    c2 = w2._internal._graph.nodes["agent"]._executable
    assert isinstance(c1, FlowAgent)
    assert isinstance(c2, FlowAgent)
    assert c1 is not component and c2 is not component and c1 is not c2
    assert c1._config is not c2._config
    assert c1._model is model_obj and c2._model is model_obj


def test_create_component_returns_all_record_recipes():
    """_create_component 的每个 return 分支都必须记录组件克隆配方（loop 由模板特判）。"""
    import ast
    import inspect
    import textwrap

    source = textwrap.dedent(inspect.getsource(IRConverter._create_component))
    tree = ast.parse(source)
    checked = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        checked += 1
        call_names = {
            sub.func.id
            for sub in ast.walk(node.value)
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name)
        }
        # LoopComponent 由 WorkflowTemplate 递归提取 LoopGroup 模板处理
        rendered = ast.unparse(node)
        assert (
            "record_component" in call_names
            or "attach_clone_factory" in call_names
            or "LoopComponent" in call_names
            or "loop_comp" in rendered
        ), f"return 分支缺少 record_component: {rendered}"
    assert checked > 10

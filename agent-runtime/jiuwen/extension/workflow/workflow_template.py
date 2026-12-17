# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""WorkflowTemplate — 从已构建 Workflow 提取静态模板，每请求实例化全新实例。

背景：静态图复用缓存（issue #1555）直接共享同一个 Workflow 及其组件实例，
组件执行期状态/请求级懒初始化一旦落实例就会跨请求串扰（504 代码节点锁、
End._mix、Extractor.model_map、KB token、IR 模型 token 等）。

本模块保留构建复用收益但不再共享组件实例：
- 首次构建得到原型 Workflow 后，从中提取不可变的静态模板（拓扑/schema/
  abilities/分支路由/构建期属性 + 每个组件构造配方）；
- 每次请求调用 ``template.instantiate()`` 新建 Workflow 并重新构造全部组件
  实例、重放连线，跳过 IR 解析/拓扑计算/子工作流加载等昂贵构建步骤；
- 模板本身只持有配方与冻结数据，绝不执行，也不把运行态混入模板。

配方来源：``ir_converter`` 在创建组件时通过 ``record_component`` /
``attach_clone_recipe`` / ``attach_clone_factory`` 记录构造方式。
"""
from __future__ import annotations

import copy
import functools
import inspect
import logging
from collections import Counter
from dataclasses import dataclass, field, is_dataclass
from typing import Any, Callable, Optional

from pydantic import BaseModel

logger = logging.getLogger(__name__)

CLONE_RECIPE_ATTR = "_workflow_clone_recipe"
CLONE_FACTORY_ATTR = "_workflow_clone_factory"
CLONE_FREEZE_ATTR = "_workflow_clone_freeze"


def freeze_recipe_value(value: Any) -> Any:
    """冻结构造配方参数（深拷贝一次，失败则原样保留）。

    模板实例化时会把冻结值直接传给构造函数；组件构造/执行期间不应修改
    入参配置（与 IR 只读约束一致）。冻结只在提取模板时发生一次。
    """
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - 无法深拷贝的对象原样保留
        return value


def copy_recipe_value(value: Any) -> Any:
    """按实例复制配方中的可变容器，叶子对象保持原引用。

    用于实例化阶段隔离每个请求的组件构造参数 / schema / 构建期属性：
    dict/list/tuple/set 递归重建，pydantic 配置模型按实例深拷贝，其余对象
    （模型、工具、函数等定义级只读对象）保持共享引用。
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {key: copy_recipe_value(val) for key, val in value.items()}
    if isinstance(value, list):
        return [copy_recipe_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(copy_recipe_value(item) for item in value)
    if isinstance(value, set):
        return {copy_recipe_value(item) for item in value}
    if isinstance(value, BaseModel):
        try:
            return value.model_copy(deep=True)
        except Exception:  # noqa: BLE001 - 复制失败时保留原对象
            return value
    if is_dataclass(value) and not isinstance(value, type):
        try:
            return copy.deepcopy(value)
        except Exception:  # noqa: BLE001 - 复制失败时保留原对象
            return value
    return value


class _ComponentCallRecipe:
    """组件构造配方：factory(*args, **kwargs) -> 新组件实例。"""

    __slots__ = ("factory", "args", "kwargs")

    def __init__(self, factory: Callable[..., Any], args: tuple, kwargs: dict):
        self.factory = factory
        self.args = args
        self.kwargs = kwargs


def record_component(
    component: Any,
    factory: Optional[Callable[..., Any]] = None,
    *args: Any,
    **kwargs: Any,
) -> Any:
    """记录组件构造配方并返回组件本身（用于链式包裹创建表达式）。

    Args:
        component: 已创建的组件实例。
        factory: 构造工厂（默认 type(component)）。
        *args: 传给 factory 的位置参数（模板提取时冻结一次）。
        **kwargs: 传给 factory 的关键字参数。
    """
    if factory is None:
        factory = type(component)
    try:
        setattr(
            component,
            CLONE_RECIPE_ATTR,
            _ComponentCallRecipe(factory, args, kwargs),
        )
    except Exception:  # noqa: BLE001 - 配方记录失败不影响原构建
        logger.debug(
            "Failed to attach clone recipe to %s", type(component).__name__,
            exc_info=True,
        )
    return component


def attach_clone_recipe(component: Any, factory: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """等价于 ``record_component(component, factory, *args, **kwargs)``。"""
    return record_component(component, factory, *args, **kwargs)


def attach_clone_factory(
    component: Any,
    factory: Callable[[], Any],
    freeze: Optional[Callable[[], Callable[[], Any]]] = None,
) -> Any:
    """记录无参构造工厂（用于需捕获共享不可变对象的特殊组件）。

    ``freeze`` 可选：仅在模板提取时调用一次，返回冻结后的无参工厂。
    用于把入参深拷贝推迟到模板提取，避免每次普通构建（含不走缓存的
    试运行）都付出深拷贝开销。
    """
    try:
        setattr(component, CLONE_FACTORY_ATTR, factory)
        if freeze is not None:
            setattr(component, CLONE_FREEZE_ATTR, freeze)
    except Exception:  # noqa: BLE001
        logger.debug(
            "Failed to attach clone factory to %s", type(component).__name__,
            exc_info=True,
        )
    return component


class _FrozenCallRecipe:
    __slots__ = ("factory", "args", "kwargs")

    def __init__(self, factory: Callable[..., Any], args: tuple, kwargs: dict):
        self.factory = factory
        self.args = args
        self.kwargs = kwargs

    async def build(self) -> Any:
        # 每个实例使用独立的可变容器副本，避免组件构造/执行期原地修改
        # 污染模板冻结数据或其他并发请求的实例配置。
        args = tuple(copy_recipe_value(arg) for arg in self.args)
        kwargs = {
            key: copy_recipe_value(val) for key, val in self.kwargs.items()
        }
        result = self.factory(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result


class _FrozenFactoryRecipe:
    __slots__ = ("factory",)

    def __init__(self, factory: Callable[[], Any]):
        self.factory = factory

    async def build(self) -> Any:
        result = self.factory()
        if inspect.isawaitable(result):
            result = await result
        return result


class _LoopComponentRecipe:
    """LoopComponent 配方：递归实例化 LoopGroup 模板后再包 LoopComponent。"""

    __slots__ = ("loop_template", "output_schema")

    def __init__(self, loop_template: "_BaseWorkflowTemplate", output_schema: Any):
        self.loop_template = loop_template
        self.output_schema = output_schema

    async def build(self) -> Any:
        from openjiuwen.core.workflow.components.flow.loop.loop_comp import (
            LoopComponent,
        )

        loop_group = await self.loop_template.instantiate_loop_group()
        return LoopComponent(
            loop_group,
            output_schema=copy.deepcopy(self.output_schema),
        )


def _snapshot_branch_specs(component: Any) -> Optional[dict]:
    """快照 BranchRouter 的分支定义（条件/目标/branch_id）。"""
    router = getattr(component, "_router", None)
    if router is None:
        return None
    try:
        from openjiuwen.core.workflow.components.flow.branch_router import (
            BranchRouter,
        )
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(router, BranchRouter):
        return None
    branches = []
    for branch in router._branches:  # pylint: disable=protected-access
        raw_target = branch.target
        if raw_target is None:
            targets = []
        elif isinstance(raw_target, (list, tuple)):
            targets = list(raw_target)
        else:
            targets = [raw_target]
        branches.append(
            (branch._condition, targets, branch.branch_id)  # pylint: disable=protected-access
        )
    return {
        "branches": branches,
        "report_trace": bool(getattr(router, "report_trace", False)),
    }


def _restore_branch_specs(component: Any, snapshot: Optional[dict]) -> None:
    if not snapshot:
        return
    router = getattr(component, "_router", None)
    if router is None:
        return
    router._branches = []  # pylint: disable=protected-access
    if hasattr(router, "report_trace"):
        router.report_trace = snapshot["report_trace"]
    for condition, target, branch_id in snapshot["branches"]:
        router.add_branch(condition, list(target), branch_id=branch_id)


def _extract_extra_attrs(component: Any) -> dict:
    """提取构建期挂载、实例化后需恢复的属性。

    引擎未提供这些内部属性的公开访问入口，只能直接读取组件内部属性。
    """
    extra: dict[str, Any] = {}
    if hasattr(component, "_node_def"):
        try:
            extra["_node_def"] = copy.deepcopy(component._node_def)  # pylint: disable=protected-access
        except Exception:  # noqa: BLE001
            extra["_node_def"] = component._node_def  # pylint: disable=protected-access
    if hasattr(component, "_workflow_node_ids"):
        # 模板提取时复制一次；实例化时再按实例共享只读快照，避免与原型共享
        extra["_workflow_node_ids"] = copy_recipe_value(
            component._workflow_node_ids  # pylint: disable=protected-access
        )
    if hasattr(component, "_expect_mix"):
        extra["_expect_mix"] = component._expect_mix  # pylint: disable=protected-access
    if hasattr(component, "_batch_input_refs"):
        try:
            extra["_batch_input_refs"] = copy.deepcopy(component._batch_input_refs)  # pylint: disable=protected-access
        except Exception:  # noqa: BLE001
            extra["_batch_input_refs"] = dict(component._batch_input_refs or {})  # pylint: disable=protected-access
    return extra


def _apply_extra_attrs(component: Any, extra: dict) -> None:
    for attr, value in extra.items():
        if attr in ("_expect_mix", "_workflow_node_ids"):
            # _workflow_node_ids 是模板冻结的只读全量节点 id 快照（O(节点数)），
            # 读取侧只做 key 判断，逐实例复制代价高；模板提取时已与原型隔离。
            setattr(component, attr, value)
        else:
            # 每个实例持有独立可变容器，避免跨实例共享
            setattr(component, attr, copy_recipe_value(value))


def _freeze_component_recipe(component: Any) -> Optional[Any]:
    recipe = getattr(component, CLONE_RECIPE_ATTR, None)
    if isinstance(recipe, _ComponentCallRecipe):
        return _FrozenCallRecipe(
            recipe.factory,
            tuple(freeze_recipe_value(arg) for arg in recipe.args),
            {key: freeze_recipe_value(val) for key, val in recipe.kwargs.items()},
        )
    factory = getattr(component, CLONE_FACTORY_ATTR, None)
    if callable(factory):
        freeze = getattr(component, CLONE_FREEZE_ATTR, None)
        if callable(freeze):
            try:
                factory = freeze()
            except Exception:  # noqa: BLE001 - 冻结失败回退原始工厂
                logger.warning("clone factory freeze failed", exc_info=True)
        return _FrozenFactoryRecipe(factory)
    return None


def _freeze_node_recipe(component: Any) -> Optional[Any]:
    try:
        from openjiuwen.core.workflow.components.flow.loop import loop_comp
        loop_component_cls = loop_comp.LoopComponent
    except Exception:  # noqa: BLE001
        loop_component_cls = None
    if loop_component_cls and isinstance(component, loop_component_cls):
        loop_group = getattr(component, "_loop_group", None)
        if loop_group is None:
            return None
        loop_template = _try_build_base_template(loop_group, is_loop=True)
        if loop_template is None:
            return None
        # LoopComponent 未提供公开的 output_schema 读取入口，只能访问内部属性
        try:
            output_schema = copy.deepcopy(component._output_schema)  # pylint: disable=protected-access
        except Exception:  # noqa: BLE001
            output_schema = component._output_schema  # pylint: disable=protected-access
        return _LoopComponentRecipe(loop_template, output_schema)
    return _freeze_component_recipe(component)


def _normalize_edges(edges: list) -> list[tuple[str, str]]:
    normalized = []
    for source, target in edges:
        if isinstance(source, list):
            for item in source:
                normalized.append((item, target))
        else:
            normalized.append((source, target))
    return normalized


def _unwrap_base(base: Any) -> Any:
    """返回持有 _graph/_workflow_config 的 BaseWorkflow（Workflow 包装壳下为 _internal）。"""
    return getattr(base, "_internal", base)


def _check_graph_edges_consistent(base: Any, spec: Any, start_nodes: list, end_nodes: list) -> bool:
    """校验 PregelGraph.edges 可由 spec 连接 + start/end 边完整重放。"""
    from openjiuwen.core.graph.pregel import END, START

    expected = Counter()
    for source, targets in (spec.edges or {}).items():
        for target in targets:
            expected[(source, target)] += 1
    for source, targets in (spec.stream_edges or {}).items():
        for target in targets:
            expected[(source, target)] += 1
    for start_id in start_nodes:
        expected[(START, start_id)] += 1
    for end_id in end_nodes:
        expected[(end_id, END)] += 1

    actual = Counter()
    graph = _unwrap_base(base)._graph  # pylint: disable=protected-access
    for edge in _normalize_edges(graph.edges):
        actual[edge] += 1
    if actual != expected:
        logger.debug(
            "workflow template: graph edges mismatch, expected=%s actual=%s",
            expected, actual,
        )
        return False
    return True


@dataclass
class _NodeTemplate:
    comp_id: str
    recipe: Any
    wait_for_all: bool
    inputs_schema: Any
    outputs_schema: Any
    stream_inputs_schema: Any
    stream_outputs_schema: Any
    abilities: list
    max_retries: int
    timeout: float
    exception_config: Any
    name: Optional[str]
    branch_specs: Optional[dict]
    extra_attrs: dict = field(default_factory=dict)


@functools.lru_cache(maxsize=None)
def _supports_add_comp_name(workflow_type: type) -> bool:
    """探测 add_workflow_comp 是否支持 name 形参（与 ir_converter 兼容守卫一致）。"""
    try:
        return "name" in inspect.signature(
            workflow_type.add_workflow_comp
        ).parameters
    except (TypeError, ValueError, AttributeError):
        return False


@dataclass
class _BaseWorkflowTemplate:
    nodes: list
    edges: list
    stream_edges: dict
    start_nodes: list
    end_nodes: list
    is_loop: bool
    card_id: Optional[str] = None

    async def instantiate_loop_group(self) -> Any:
        from openjiuwen.core.workflow.components.flow.loop.loop_comp import LoopGroup

        loop_group = LoopGroup()
        if self.card_id:
            try:
                # 循环体 checkpoint scope 含 LoopGroup 的 card.id；必须与原型
                # 保持一致，否则跨请求中断恢复会命中不同 checkpoint ns。
                loop_group.config().card.id = self.card_id
            except Exception:  # noqa: BLE001 - 引擎配置结构变化时保留默认 id
                logger.warning(
                    "failed to restore loop group card id %r", self.card_id,
                    exc_info=True,
                )
        await _instantiate_base(loop_group, self)
        return loop_group


def _extract_nodes(base: Any, is_loop: bool) -> Optional[list]:
    base = _unwrap_base(base)
    graph = getattr(base, "_graph", None)
    workflow_config = getattr(base, "_workflow_config", None)
    spec = getattr(workflow_config, "spec", None)
    if graph is None or spec is None:
        logger.warning("workflow template extraction skipped: graph/spec missing")
        return None
    spec_configs = getattr(spec, "comp_configs", None) or {}
    if set(graph.nodes) != set(spec_configs):
        logger.warning(
            "workflow template extraction skipped: graph nodes != spec comp_configs"
        )
        return None

    node_ids = getattr(base, "_node_ids", None) if is_loop else None
    ordered_ids = list(graph.nodes.keys())
    if node_ids:
        if set(node_ids) != set(ordered_ids):
            logger.warning(
                "workflow template extraction skipped: loop node ids mismatch"
            )
            return None
        ordered_ids = list(node_ids)

    entries = []
    for comp_id in ordered_ids:
        vertex = graph.nodes[comp_id]
        # Pregel 顶点未提供公开的可执行组件访问入口，只能读取内部属性
        component = vertex._executable  # pylint: disable=protected-access
        recipe = _freeze_node_recipe(component)
        if recipe is None:
            logger.warning(
                "workflow template extraction skipped: no clone recipe for %s (%s)",
                comp_id,
                type(component).__name__,
            )
            return None
        node_spec = spec_configs[comp_id]
        io_configs = node_spec.io_configs
        stream_io_configs = node_spec.stream_io_configs
        entries.append(
            _NodeTemplate(
                comp_id=comp_id,
                recipe=recipe,
                wait_for_all=bool(comp_id in graph.waits),
                inputs_schema=io_configs.inputs_schema if io_configs else None,
                outputs_schema=io_configs.outputs_schema if io_configs else None,
                stream_inputs_schema=(
                    stream_io_configs.inputs_schema if stream_io_configs else None
                ),
                stream_outputs_schema=(
                    stream_io_configs.outputs_schema if stream_io_configs else None
                ),
                abilities=list(node_spec.abilities or []),
                max_retries=node_spec.max_retries,
                timeout=node_spec.timeout,
                exception_config=node_spec.exception_config,
                name=node_spec.name,
                branch_specs=_snapshot_branch_specs(component),
                extra_attrs=_extract_extra_attrs(component),
            )
        )
    return entries


def _try_build_base_template(base: Any, is_loop: bool) -> Optional["_BaseWorkflowTemplate"]:
    try:
        internal = _unwrap_base(base)
        nodes = _extract_nodes(internal, is_loop)
        if nodes is None:
            return None
        spec = internal._workflow_config.spec  # pylint: disable=protected-access
        graph = internal._graph  # pylint: disable=protected-access
        if is_loop:
            start_nodes = list(getattr(internal, "_start_nodes", None) or spec.start_nodes or [])
            end_nodes = list(getattr(internal, "_end_nodes", None) or [])
            if not end_nodes:
                end_nodes = [
                    comp_id
                    for comp_id, vertex in graph.nodes.items()
                    if getattr(vertex, "is_end_node", False)
                ]
        else:
            start_nodes = list(spec.start_nodes or [])
            end_nodes = [
                comp_id
                for comp_id, vertex in graph.nodes.items()
                if getattr(vertex, "is_end_node", False)
            ]
        if not _check_graph_edges_consistent(internal, spec, start_nodes, end_nodes):
            logger.warning(
                "workflow template extraction skipped: graph edges mismatch"
            )
            return None
        # 直接捕获 graph.edges 的原始形态（含 list 源）。list 源在 PregelGraph
        # 中代表 AND barrier 边：[done_a, done_b, ...] -> join；若按 spec.edges
        # 逐条拆成单边重放会退化为「任一到达即触发」，导致汇聚点提前/重复执行。
        edges = [
            (list(source) if isinstance(source, list) else source, target)
            for source, target in graph.edges
        ]
        stream_edges = {
            src: list(targets) for src, targets in (spec.stream_edges or {}).items()
        }
        card_id = None
        if is_loop:
            try:
                card_id = getattr(internal.config().card, "id", None)
            except Exception:  # noqa: BLE001 - 结构不完整时按无 card_id 处理
                card_id = None
        return _BaseWorkflowTemplate(
            nodes=nodes,
            edges=edges,
            stream_edges=stream_edges,
            start_nodes=start_nodes,
            end_nodes=end_nodes,
            is_loop=is_loop,
            card_id=card_id,
        )
    except Exception:  # noqa: BLE001 - 提取失败回退原构建路径
        logger.warning("workflow template extraction failed", exc_info=True)
        return None


async def _instantiate_nodes(base: Any, template: _BaseWorkflowTemplate) -> None:
    is_loop = template.is_loop
    supports_name = _supports_add_comp_name(type(base))
    for entry in template.nodes:
        component = await entry.recipe.build()
        _restore_branch_specs(component, entry.branch_specs)
        _apply_extra_attrs(component, entry.extra_attrs)
        add_kwargs = {
            "wait_for_all": entry.wait_for_all,
            "inputs_schema": copy_recipe_value(entry.inputs_schema),
            "outputs_schema": copy_recipe_value(entry.outputs_schema),
            "stream_inputs_schema": copy_recipe_value(entry.stream_inputs_schema),
            "stream_outputs_schema": copy_recipe_value(entry.stream_outputs_schema),
            "comp_ability": list(entry.abilities) if entry.abilities else None,
        }
        if entry.name is not None and supports_name:
            add_kwargs["name"] = entry.name
        if is_loop:
            base.add_workflow_comp(entry.comp_id, component, **add_kwargs)
            # LoopGroup.add_workflow_comp 不接收 timeout/exception 参数，
            # 直接回填 NodeSpec 字段（与 _add_workflow_comp_with_exception 等价）
            spec_cfgs = getattr(
                getattr(base, "_workflow_spec", None), "comp_configs", None
            )
            if spec_cfgs and entry.comp_id in spec_cfgs:
                node_cfg = spec_cfgs[entry.comp_id]
                node_cfg.exception_config = copy_recipe_value(
                    entry.exception_config
                )
                node_cfg.timeout = entry.timeout
                node_cfg.max_retries = entry.max_retries
        else:
            add_kwargs["max_retries"] = entry.max_retries
            add_kwargs["timeout"] = entry.timeout
            add_kwargs["exception_config"] = copy_recipe_value(
                entry.exception_config
            )
            base.add_workflow_comp(entry.comp_id, component, **add_kwargs)


async def _replay_edges(target: Any, template: _BaseWorkflowTemplate, is_loop: bool) -> None:
    """按原型顺序重放连接；保留 list 源 barrier 边与 START/END 特殊边。"""
    from openjiuwen.core.graph.pregel import END, START

    internal = target if is_loop else target._internal  # pylint: disable=protected-access
    stream_remaining = Counter()
    for source, targets in template.stream_edges.items():
        for target_id in targets:
            stream_remaining[(source, target_id)] += 1
    for raw_source, target_id in template.edges:
        source = list(raw_source) if isinstance(raw_source, list) else raw_source
        sources = source if isinstance(source, list) else [source]
        if target_id == END:
            for node_id in sources:
                internal.end_comp(node_id)
            continue
        if sources == [START]:
            internal.start_comp(target_id)
            continue
        if (
            isinstance(source, str)
            and stream_remaining.get((source, target_id), 0) > 0
        ):
            stream_remaining[(source, target_id)] -= 1
            target.add_stream_connection(source, target_id)
            continue
        target.add_connection(source, target_id)


async def _instantiate_base(base: Any, template: _BaseWorkflowTemplate) -> None:
    await _instantiate_nodes(base, template)
    await _replay_edges(base, template, template.is_loop)


class WorkflowTemplate:
    """已构建 Workflow 的静态模板；每次 instantiate 返回全新 Workflow。"""

    def __init__(
        self,
        card: Any,
        base_template: _BaseWorkflowTemplate,
        end_comp_id: str,
        is_streaming: bool,
    ):
        self._card = card
        self._base_template = base_template
        self._end_comp_id = end_comp_id
        self._is_streaming = is_streaming

    @classmethod
    def try_from_workflow(cls, workflow: Any) -> Optional["WorkflowTemplate"]:
        """从已构建的 Workflow 提取模板；不支持的组件/结构返回 None。"""
        try:
            base_template = _try_build_base_template(workflow, is_loop=False)
            if base_template is None:
                card = getattr(workflow, "_card", None)
                logger.warning(
                    "workflow template unavailable, fallback to full IR build per "
                    "request: workflow=%s",
                    getattr(card, "id", "") or "",
                )
                return None
            card = copy.deepcopy(getattr(workflow, "_card", None))
            return cls(
                card=card,
                base_template=base_template,
                end_comp_id=getattr(workflow, "_end_comp_id", ""),
                is_streaming=bool(getattr(workflow, "_is_streaming", False)),
            )
        except Exception:  # noqa: BLE001
            logger.warning("workflow template creation failed", exc_info=True)
            return None

    async def instantiate(self) -> Any:
        from openjiuwen.core.workflow import Workflow

        workflow = Workflow(card=copy.deepcopy(self._card))
        await _instantiate_base(workflow, self._base_template)
        workflow._end_comp_id = self._end_comp_id  # pylint: disable=protected-access
        workflow._is_streaming = self._is_streaming  # pylint: disable=protected-access
        return workflow



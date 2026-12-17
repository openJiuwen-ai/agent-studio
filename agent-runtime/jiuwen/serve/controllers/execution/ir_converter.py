# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.

"""This module contains an IRConverter."""

import hashlib
import inspect
import json
import logging
import os
import re
import secrets
import copy
import weakref
from collections import OrderedDict, defaultdict
from contextvars import ContextVar
from typing import Any, AsyncIterator, Dict, Iterable, List, NamedTuple, Optional

from agent_runtime.extension.workflow_node.flow_code import FlowCode
from agent_runtime.extension.workflow_node.flow_template_transform import FlowTemplateTransform
from agent_runtime.extension.workflow_node.flow_knowledge_retrieval import FlowKnowledgeRetrieval
from agent_runtime.extension.workflow_node.ParamOutput import ParamOutput
from agent_runtime.extension.workflow_node.complex_intent_detection import ComplexIntentDetection
from agent_runtime.extension.workflow_node.questioner import (
    FieldInfo,
    Questioner,
    QuestionerConfig,
)
from jiuwen.common.configs.env_constants import (
    AGENT_CACHE_ENABLE_KEY,
    EXECUTION_SUPPORTED_IR_VERSIONS_KEY,
)
from jiuwen.common.exception.base import JiuWenBaseException
from jiuwen.common.exception.status_code import StatusCode
from jiuwen.common.llm_service.base import ModelFactory
from jiuwen.common.llm_service.model_util import ModelUtil
from jiuwen.common.log.base import logger, get_x_execution_id
from openjiuwen.core.common.logging import performance_logger, workflow_logger
from jiuwen.common.utils.utils import safe_json_loads_raise_exception, timed_cache_op
from jiuwen.context.memory_engine.config.memory_ir_config import MemoryIrConfig
from jiuwen.controller.agent.agent import Agent
from jiuwen.controller.common.config import AgentConfig, AgentMetaData
from jiuwen.extension.patches.loop_body_session_cleanup_patch import (
    apply_loop_body_session_cleanup_patch,
    apply_loop_state_cleanup_patch,
)
from jiuwen.extension.patches.global_memory_ref_resolution_patch import (
    apply_global_memory_ref_resolution_patch,
)
from jiuwen.extension.patches.workflow_sub_stream_patch import (
    apply_workflow_sub_stream_patch,
)
from jiuwen.extension.patches import static_graph_patch
from jiuwen.extension.patches.static_graph_patch import (
    apply_static_graph_patch,
)
from jiuwen.extension.workflow_node.end import End
from jiuwen.extension.workflow_node.exception_handler import (
    register_error_recovery_handler,
)
from jiuwen.extension.patches.parallel_branch_grouping_patch import (
    apply_parallel_branch_grouping_patch,
)
from jiuwen.extension.workflow_node.flow_agent import FlowAgent, FlowAgentConfig
from jiuwen.extension.workflow_node.flow_aggregate import Aggregate
from jiuwen.extension.workflow_node.flow_api import FlowApi
from jiuwen.extension.workflow_node.flow_custom_api import FlowCustomApi
from jiuwen.extension.workflow_node.flow_card import FlowCard, FlowCardConfig
from jiuwen.extension.workflow_node.flow_exception import ExceptionInfo
from jiuwen.extension.workflow_node.flow_extractor import Extractor
from jiuwen.extension.workflow_node.flow_input import FlowInput
from jiuwen.extension.workflow_node.flow_mcp import FlowMcp
from jiuwen.extension.workflow_node.flow_message import Message
from jiuwen.extension.workflow_node.flow_qa import FlowQA, build_struct_input_schemas
from jiuwen.extension.workflow_node.flow_sql import FlowSql
from jiuwen.extension.workflow_node.flow_stream_transform import FlowStreamTransform
from jiuwen.extension.workflow_node.intent_detection import IntentDetection
from jiuwen.extension.workflow_node.llm_chain import LLMChain
from jiuwen.extension.workflow_node.loop_set_variable import LoopSetVariable
from jiuwen.extension.workflow_node.start import Start
from jiuwen.extension.workflow_node.sub_workflow import SubWorkflow
from jiuwen.extension.workflow.lazy_workflow import LazyWorkflow
from jiuwen.extension.workflow.workflow_template import (
    attach_clone_factory,
    copy_recipe_value,
    freeze_recipe_value,
    record_component,
)
from jiuwen.extension.wrapper.single_component_debug_wrapper import SingleComponentInfo
from jiuwen.multi_agent.agent_group.config import AgentGroupConfig, GroupSettings
from jiuwen.multi_agent.agent_group.hierarchical_group.agent_group import (
    HierarchicalAgentGroup,
)
from jiuwen.orchestration.flow.components.util import (
    format_pydantic_validation_error_message,
)
from jiuwen.orchestration.flow.enum import NodeType
from jiuwen.serve.controllers.execution.constants import DEFAULT_SUPPORTED_IR_VERSIONS
from jiuwen.serve.controllers.execution.enum import IRType
from jiuwen.serve.controllers.execution.manager import AsyncStateManager
from jiuwen.serve.controllers.execution.open_utils import (
    async_ir_load,
    async_ir_load_batch,
    deserialize_object,
    cache_agent_queue,
    cache_agent_group_queue,
)
from jiuwen.serve.controllers.execution.types import AgentIrValidator
from jiuwen.serve.controllers.execution.utils import AgentIrUtils, PluginIRConverter
from openjiuwen.core.common.exception.errors import (
    ValidationError as OpenjiuwenValidationError,
)
from openjiuwen.core.session.execution_session_ctx import (
    current_component_exec,
    set_component_exec,
)
from openjiuwen.core.workflow import Workflow, WorkflowCard
from openjiuwen.core.workflow.components.base import ComponentAbility
from openjiuwen.core.workflow.components.component import WorkflowComponent
from openjiuwen.core.workflow.components.flow.branch_comp import BranchComponent
from openjiuwen.core.workflow.components.flow.branch_router import BranchRouter
from openjiuwen.core.workflow.components.flow.loop.loop_comp import (
    LoopComponent,
    LoopGroup,
    LoopBreakComponent,
)
from openjiuwen.core.workflow.workflow_config import ExceptionConfig
from pydantic import ValidationError

apply_workflow_sub_stream_patch()
apply_loop_body_session_cleanup_patch()
apply_loop_state_cleanup_patch()
apply_global_memory_ref_resolution_patch()
# Patch B 必须最后应用：B1 断言要求 _invoke 已是 sub_stream 补丁版。
# apply 自身已含结构断言 + 降级（内部不抛）；此处兜底 import 链上其余意外异常，
# 确保静态图复用降级而非拖垮 ir_converter 的 import。
try:
    apply_static_graph_patch()
except Exception as e:  # pylint: disable=broad-except
    static_graph_patch.STATIC_GRAPH_DOWNGRADED = True
    workflow_logger.error(
        f"[static_graph_patch] apply 异常，自动降级（实例缓存强制关闭）: {e}"
    )
from jiuwen.extension.workflow_node.utils import WorkflowMetadata

from jiuwen.serve.controllers.execution.ir_parallel_utils import (
    ParallelJoinPlan,
    _sanitize_node_id,
    build_dead_lane_skip_plan,
    build_parallel_join_plan,
    collect_parallel_join_nodes,
)
from agent_runtime.common.ir_exceptions import IRBuildException

_AGENT_VERSION = "agentVersion"
_WORKFLOW_VERSION = "workflowVersion"
_USE_AGENT_CORE_MODEL_ENV = "USE_AGENT_CORE_MODEL"


def _supports_workflow_comp_name(workflow_type: type) -> bool:
    """Check whether a workflow implementation supports the optional name argument."""
    try:
        return "name" in inspect.signature(
            workflow_type.add_workflow_comp
        ).parameters
    except (TypeError, ValueError, AttributeError):
        return False


# Detect API compatibility once at module import instead of reflecting per node.
_WORKFLOW_ADD_COMP_SUPPORTS_NAME = _supports_workflow_comp_name(Workflow)
_LOOP_GROUP_ADD_COMP_SUPPORTS_NAME = _supports_workflow_comp_name(LoopGroup)


class _LLMModelIdentifiers(NamedTuple):
    """创建 LLM 模型所需的标识集合（task/agent/conversation 三件套）。"""

    task_id: str
    agent_id: str
    conversation_id: str
    agent_name: str = ""

_BASE_AGENT_SWITCH = "BASE_AGENT_SWITCH"
_AGENT_CORE_MODEL_CACHE_MAX_SIZE = 256
# 已注册的 agent-core 模型缓存键（OrderedDict 维护 LRU 顺序，按上限淘汰已空闲的旧配置实例）
_AGENT_CORE_REGISTERED_MODEL_IDS = OrderedDict()
# 模型显示名缓存（model_id → 人读名）：与 _AGENT_CORE_REGISTERED_MODEL_IDS 同生命周期，
# 供重复注册早退路径回带显示名（provider 只在首次注册时跑）。
_AGENT_CORE_MODEL_DISPLAY_NAMES = {}
# 活跃 AgentCoreModelLayer 弱引用索引（model_id → WeakSet[AgentCoreModelLayer]）：
# 避免 LRU 淘汰把仍在途/被引用的模型资源从 resource_mgr 中移除。
_AGENT_CORE_MODEL_ACTIVE_LAYERS = {}


def _track_agent_core_model_layer(model_id: str, layer: Any) -> None:
    """登记活跃的 AgentCoreModelLayer 弱引用，实例回收后自动解除淘汰保护。"""
    if not model_id or layer is None:
        return
    layers = _AGENT_CORE_MODEL_ACTIVE_LAYERS.get(model_id)
    if layers is None:
        layers = weakref.WeakSet()
        _AGENT_CORE_MODEL_ACTIVE_LAYERS[model_id] = layers
    layers.add(layer)


def _has_active_model_layers(model_id: str) -> bool:
    """判断指定缓存键是否仍被存活的 AgentCoreModelLayer 引用。"""
    layers = _AGENT_CORE_MODEL_ACTIVE_LAYERS.get(model_id)
    if not layers:
        _AGENT_CORE_MODEL_ACTIVE_LAYERS.pop(model_id, None)
        return False
    return True


def _remove_agent_core_model_resource(resource_mgr, model_id: str) -> bool:
    """从 resource_mgr 移除指定模型资源；仅在移除成功时返回 True，保证与本地缓存状态一致。"""
    if resource_mgr is None or not hasattr(resource_mgr, "remove_model"):
        return False
    try:
        remove_result = resource_mgr.remove_model(model_id=model_id)
    except Exception as exc:
        logger.warning(
            "Failed to evict agent-core model resource: model_id=%s, error=%s",
            model_id,
            exc,
        )
        return False
    is_ok = getattr(remove_result, "is_ok", None)
    if callable(is_ok) and not bool(is_ok()):
        logger.warning(
            "Failed to evict agent-core model resource: model_id=%s, result=%s",
            model_id,
            remove_result,
        )
        return False
    return True


def _record_agent_core_registered_model(
    model_id: str, display_name: str, resource_mgr=None
) -> None:
    """记录已注册的 agent-core 模型键，并按 LRU 顺序淘汰已无活跃引用的最旧配置实例。"""
    _AGENT_CORE_REGISTERED_MODEL_IDS[model_id] = None
    _AGENT_CORE_REGISTERED_MODEL_IDS.move_to_end(model_id)
    _AGENT_CORE_MODEL_DISPLAY_NAMES[model_id] = display_name

    if len(_AGENT_CORE_REGISTERED_MODEL_IDS) <= _AGENT_CORE_MODEL_CACHE_MAX_SIZE:
        return

    for candidate_id in list(_AGENT_CORE_REGISTERED_MODEL_IDS.keys()):
        if len(_AGENT_CORE_REGISTERED_MODEL_IDS) <= _AGENT_CORE_MODEL_CACHE_MAX_SIZE:
            break
        if candidate_id == model_id or _has_active_model_layers(candidate_id):
            continue
        if not _remove_agent_core_model_resource(resource_mgr, candidate_id):
            continue
        _AGENT_CORE_REGISTERED_MODEL_IDS.pop(candidate_id, None)
        _AGENT_CORE_MODEL_DISPLAY_NAMES.pop(candidate_id, None)
        _AGENT_CORE_MODEL_ACTIVE_LAYERS.pop(candidate_id, None)

# 可插拔的 ModelConfigProvider 工厂函数，默认使用 IRModelConfigProvider。
# WorkflowRunner 在初始化时根据 MODEL_CONFIG_STRATEGY 环境变量覆盖此函数，
# 使 IRConverter 内部的模型注册逻辑自动切换到对应的 Provider 实现。
_model_config_provider_factory = None


def set_model_config_provider_factory(factory):
    """设置全局 ModelConfigProvider 工厂函数。

    Args:
        factory: 无参可调用对象，返回 ModelConfigProvider 实例。
                 例如: lambda: OBSModelConfigProvider()
    """
    global _model_config_provider_factory
    _model_config_provider_factory = factory


def _get_model_config_provider():
    """获取当前 ModelConfigProvider 实例。"""
    from agent_runtime.common.model_providers import IRModelConfigProvider

    if _model_config_provider_factory is not None:
        return _model_config_provider_factory()
    return IRModelConfigProvider()
UNSUPPORTED_COMPONENT_DEBUG_LIST = [
    "jiuwen.start",
    "jiuwen.end",
    "jiuwen.message",
    "jiuwen.branch",
    "jiuwen.taskFlow",
]

_VALID_REF_PATH_CONTENT = r'[a-zA-Z_][a-zA-Z0-9_.]*'
_REFERENCE_PATTERN = re.compile(r"^\{(" + _VALID_REF_PATH_CONTENT + r")}$")
_REFERENCE_TOKEN_PATTERN = re.compile(r"(?<!\$)\{(" + _VALID_REF_PATH_CONTENT + r")}")
_OPEN_REFERENCE_PATTERN = re.compile(r"^\$\{([^{}]+)}$")
_OPEN_REFERENCE_TOKEN_PATTERN = re.compile(r"\$\{([^{}]+)}")
_NEGATION_PATTERN = re.compile(r"(?<![=!<>])!(?!=)")
_REFERENCE_ALIASES = {
    "system_fields": "systemFields",
    "user_fields": "userFields",
    "conversation_history": "conversationHistory",
    "dialogue_history": "dialogueHistory",
    "rawOutput": "raw_output",
}

_LOOP_TYPE_MAP = {
    "numLoop": "number",
    "arrayLoop": "array",
    "infiniteLoop": "always_true",
}

_SPECIAL_REF_ROOTS = frozenset(
    {
        "query",
        "sys",
        "memory",
        "conversationHistory",
        "dialogueHistory",
        "global",
        "_env",
        "_request",
    }
)

# Global variable reference pattern: ${node_start.memory.xxx}
_GLOBAL_REF_PATTERN_OLD = "${node_start.memory."
_GLOBAL_REF_PATTERN_NEW = "${MEMORY_VARIABLE."
_START_MEMORY_REF_TOKEN = re.compile(r"\$\{node_start\.memory\.([^{}]+)}")
_MEMORY_VARIABLE_REF_TOKEN = re.compile(r"\$\{MEMORY_VARIABLE\.([^{}]+)}")


def _convert_global_variable_refs_in_ir(ir_data: dict) -> dict:
    """Convert old global variable references to new format in IR data.

    Old format: ${node_start.memory.xxx}
    New format: ${MEMORY_VARIABLE.xxx}

    For start nodes, the memory dict in inputs contains actual values (not references),
    so it should be kept as-is.

    **COW (copy-on-write)**: avoids the previous ``copy.deepcopy(ir_data)``
    which dominated CPU on cache-hit paths. The top-level dict and the
    ``components`` list are shallow-copied as a safety net, while each
    component dict / configs sub-tree is only duplicated when a descendant
    string actually gets rewritten. Sub-trees without memory references
    keep their original references, so un-hit components cost zero copy.

    Args:
        ir_data: IR data dictionary containing workflow configuration.
            Treated as read-only; never mutated in place.

    Returns:
        dict: IR data with converted global variable references. May share
        un-modified sub-trees with the input.
    """
    if not ir_data or not isinstance(ir_data, dict):
        return ir_data

    # Only process workflow IR data (has 'components' field)
    components = ir_data.get("components", [])
    if not components:
        return ir_data

    # Top-level shallow copy as a safety net (≈ 1 dict + 1 list).
    new_ir = dict(ir_data)
    new_components = list(components)
    new_ir["components"] = new_components

    for i, component in enumerate(components):
        component_type = component.get("type", "")
        # Skip start nodes - their memory inputs contain actual values, not references
        if component_type == NodeType.START.value:
            continue

        # Mutable state holder for this iteration; passed into _cow_configs_field
        # to avoid closure-captured loop variables (G.FNM.02).
        state = {"comp": component, "configs": None}

        def _cow_configs_field(field_path: tuple, converter, comp, st) -> None:
            """COW-convert a sub-field under ``configs``.

            On hit, shallow-copies ``configs`` (and any intermediate dict
            along ``field_path``) and writes the converted value back. The
            component dict itself is shallow-copied the first time any
            field hits, so the original cached component is untouched.

            ``field_path`` is a tuple of dict keys, e.g.
            ``("branches",)`` or ``("io_configs", "inputs_schema")``.

            ``comp``/``st`` are required positional args (no defaults) to
            satisfy G.FNM.01 (no mutable default args) and G.FNM.02 (no
            closure-captured loop variables). Callers in the loop body
            pass the current iteration's ``component``/``state`` explicitly.
            """
            cur = comp.get("configs", {})
            for p in field_path:
                if not isinstance(cur, dict):
                    return
                cur = cur.get(p)
                if cur is None:
                    return
            if not cur:
                return

            converted = converter(cur)
            if converted is cur:
                return

            # Hit: shallow-copy the path configs → ... → field
            if st["configs"] is None:
                st["configs"] = dict(comp.get("configs", {}) or {})
            target = st["configs"]
            for p in field_path[:-1]:
                target[p] = dict(target[p])
                target = target[p]
            target[field_path[-1]] = converted

            if st["comp"] is comp:
                st["comp"] = dict(comp)
                st["comp"]["configs"] = st["configs"]
            else:
                st["comp"]["configs"] = st["configs"]

        if component_type == NodeType.SET_VARIABLE.value:
            config_settings = (component.get("configs") or {}).get("settings", [])
            if isinstance(config_settings, list):
                converted_settings = _convert_refs_in_schema(config_settings)
                if converted_settings is not config_settings:
                    if state["configs"] is None:
                        state["configs"] = dict(component.get("configs", {}) or {})
                    state["configs"]["settings"] = converted_settings
                    if state["comp"] is component:
                        state["comp"] = dict(component)
                        state["comp"]["configs"] = state["configs"]
                    else:
                        state["comp"]["configs"] = state["configs"]

        _cow_configs_field(("branches",), _convert_refs_in_schema, component, state)
        _cow_configs_field(("io_configs", "inputs_schema"), _convert_refs_in_schema, component, state)
        _cow_configs_field(("io_configs", "outputs_schema"), _convert_refs_in_schema, component, state)

        # Legacy inputs/outputs live directly under component (not under configs)
        inputs_orig = component.get("inputs", {})
        if inputs_orig:
            converted_inputs = _convert_refs_in_schema(inputs_orig)
            if converted_inputs is not inputs_orig:
                if state["comp"] is component:
                    state["comp"] = dict(component)
                state["comp"]["inputs"] = converted_inputs

        # End 节点的 outputs.userFields 会被 IR converter 以 ``#end_`` 前缀并入
        # inputs_schema；若此处的 ``${node_start.memory.xxx}`` 不转换，运行期 End
        # 的输出字段会从 io_state (node_start 的陈旧输出) 解析，而非从被
        # SetVariable 更新过的 global_state 解析，导致同一记忆变量输入有值、
        # 输出无值。
        outputs_orig = component.get("outputs", {})
        if outputs_orig:
            converted_outputs = _convert_refs_in_schema(outputs_orig)
            if converted_outputs is not outputs_orig:
                if state["comp"] is component:
                    state["comp"] = dict(component)
                state["comp"]["outputs"] = converted_outputs

        if state["comp"] is not component:
            new_components[i] = state["comp"]

    return new_ir


def _extract_start_memory_var(ref_str: str) -> str | None:
    if not isinstance(ref_str, str) or not ref_str.endswith("}"):
        return None
    if ref_str.startswith(_GLOBAL_REF_PATTERN_OLD):
        return ref_str[len(_GLOBAL_REF_PATTERN_OLD):-1]
    return None


def _convert_start_memory_refs_in_string(value: str) -> str:
    """Convert ${node_start.memory.xxx} → ${MEMORY_VARIABLE.xxx} in a string.

    Adds a C-level substring guard so that strings without the literal
    ``node_start.memory`` substring are returned as-is without invoking
    the regex engine — this is the dominant fast path on real IRs.
    """
    if not isinstance(value, str) or "node_start.memory" not in value:
        return value
    return _START_MEMORY_REF_TOKEN.sub(
        lambda match: f"${{MEMORY_VARIABLE.{match.group(1)}}}",
        value,
    )


def _convert_refs_in_schema(schema: dict | list) -> dict | list:
    """COW: convert ${node_start.memory.xxx} → ${MEMORY_VARIABLE.xxx} in schema.

    Returns a new dict/list when (and only when) some descendant string is
    actually rewritten. Sub-trees that contain no memory references keep
    their original reference, so the caller's cache is not mutated and
    untouched sub-trees are shared at zero copy cost.

    Args:
        schema: Input schema dict or list (treated read-only).

    Returns:
        The original ``schema`` reference if no replacement occurred, or a
        new dict/list sharing un-rewritten sub-trees with the original.
    """
    if isinstance(schema, dict):
        new = None
        for key, value in schema.items():
            if isinstance(value, str):
                converted = _convert_start_memory_refs_in_string(value)
                if converted is not value:
                    if new is None:
                        new = dict(schema)
                    new[key] = converted
            elif isinstance(value, (dict, list)):
                converted = _convert_refs_in_schema(value)
                if converted is not value:
                    if new is None:
                        new = dict(schema)
                    new[key] = converted
        return new if new is not None else schema
    if isinstance(schema, list):
        new = None
        for i, item in enumerate(schema):
            if isinstance(item, str):
                converted = _convert_start_memory_refs_in_string(item)
                if converted is not item:
                    if new is None:
                        new = list(schema)
                    new[i] = converted
            elif isinstance(item, (dict, list)):
                converted = _convert_refs_in_schema(item)
                if converted is not item:
                    if new is None:
                        new = list(schema)
                    new[i] = converted
        return new if new is not None else schema
    return schema


def _extract_memory_var_mappings(memory_section: dict) -> dict:
    """Recursively extract parent global variable mappings from a memory section.

    Each entry may be either:
      - "${MEMORY_VARIABLE.parent_var}" -> maps this key to parent_var
      - a nested dict -> recurse into it

    Args:
        memory_section: The 'memory' section of SubWorkflow input_schema.

    Returns:
        dict: Mapping from child key name to parent global variable name.
    """
    mappings = {}
    if not isinstance(memory_section, dict):
        return mappings

    for child_key, value in memory_section.items():
        if isinstance(value, str) and value.startswith("${MEMORY_VARIABLE.") and value.endswith("}"):
            # Extract parent variable name: ${MEMORY_VARIABLE.parent_var} -> parent_var
            parent_var = value[len("${MEMORY_VARIABLE."):-1]
            mappings[child_key] = parent_var
        elif isinstance(value, dict):
            # Recursively extract from nested dicts within memory section
            mappings.update(_extract_memory_var_mappings(value))

    return mappings


def _extract_global_var_mappings_from_schema(schema: dict) -> dict:
    """Extract global variable mappings from SubWorkflow input_schema.

    Only the 'memory' section contributes mappings. Fields under other
    sections (e.g., 'systemFields.query') must NOT be collected, because
    they reference parent workflow system fields and should not override
    the child workflow's own variable names.

    input_schema format:
        {"userFields": {...}, "memory": {"child_key": "${MEMORY_VARIABLE.parent_var}"}, ...}
    Returns mapping: {"child_key": "parent_var", ...}

    Args:
        schema: Input schema dict containing 'memory'/'userFields'/'systemFields' keys.

    Returns:
        dict: Mapping from child key name to parent global variable name.
    """
    if not isinstance(schema, dict):
        return {}

    memory_section = schema.get("memory")
    if not isinstance(memory_section, dict):
        return {}

    return _extract_memory_var_mappings(memory_section)


def _convert_subworkflow_global_var_refs(
        ir_data: dict,
        global_var_mappings: dict,
) -> dict:
    """Convert global variable references in sub-workflow IR using parent mappings.

    When SubWorkflow input_schema defines mappings like:
      {"sub_val": "${global.parent_var}"}
    The child workflow's internal operations should use parent variable names.

    This function converts all ${global.child_key} references to ${global.parent_var}
    in the sub-workflow IR.

    **COW (copy-on-write)**: avoids the previous ``copy.deepcopy(ir_data)``.
    Only components whose sub-trees actually contain a rewritten reference are
    duplicated; un-hit components keep their original references.

    Args:
        ir_data: Sub-workflow IR data. Treated as read-only; never mutated.
        global_var_mappings: Mapping from child key to parent global var name.

    Returns:
        dict: Converted sub-workflow IR data. May share un-modified sub-trees
        with the input.
    """
    if not ir_data or not isinstance(ir_data, dict) or not global_var_mappings:
        return ir_data

    components = ir_data.get("components", [])
    if not components:
        return ir_data

    # Top-level shallow copy as a safety net.
    new_ir = dict(ir_data)
    new_components = list(components)
    new_ir["components"] = new_components

    for i, component in enumerate(components):
        component_type = component.get("type", "")

        # Skip start nodes - they receive values, not references
        if component_type == NodeType.START.value:
            continue

        # Mutable state holder for this iteration; passed into _cow_configs_field
        # to avoid closure-captured loop variables (G.FNM.02).
        state = {"comp": component, "configs": None}

        def _cow_configs_field(field_path: tuple, converter, comp, st) -> None:
            """COW-convert a sub-field under ``configs`` for this component.

            ``comp``/``st`` are required positional args (no defaults) to
            satisfy G.FNM.01 (no mutable default args) and G.FNM.02 (no
            closure-captured loop variables). Callers in the loop body
            pass the current iteration's ``component``/``state`` explicitly.
            """
            cur = comp.get("configs", {})
            for p in field_path:
                if not isinstance(cur, dict):
                    return
                cur = cur.get(p)
                if cur is None:
                    return
            if not cur:
                return

            converted = converter(cur)
            if converted is cur:
                return

            if st["configs"] is None:
                st["configs"] = dict(comp.get("configs", {}) or {})
            target = st["configs"]
            for p in field_path[:-1]:
                target[p] = dict(target[p])
                target = target[p]
            target[field_path[-1]] = converted

            if st["comp"] is comp:
                st["comp"] = dict(comp)
                st["comp"]["configs"] = st["configs"]
            else:
                st["comp"]["configs"] = st["configs"]

        # SET_VARIABLE: only left.value (or left when it's a plain string) is
        # a writable reference target; right.value is a literal/source ref and
        # must NOT be mapped. COW along setting → left → value.
        if component_type == NodeType.SET_VARIABLE.value:
            config_settings = (component.get("configs") or {}).get("settings", [])
            if isinstance(config_settings, list):
                new_settings = None
                for idx, setting in enumerate(config_settings):
                    if not isinstance(setting, dict):
                        continue
                    left_obj = setting.get("left")
                    if isinstance(left_obj, dict) and "value" in left_obj:
                        original_value = left_obj["value"]
                        converted_value = _apply_global_var_mapping(original_value, global_var_mappings)
                        if converted_value is not original_value:
                            if new_settings is None:
                                new_settings = list(config_settings)
                            new_left = dict(left_obj)
                            new_left["value"] = converted_value
                            new_setting = dict(setting)
                            new_setting["left"] = new_left
                            new_settings[idx] = new_setting
                    elif isinstance(left_obj, str):
                        converted_left = _apply_global_var_mapping(left_obj, global_var_mappings)
                        if converted_left is not left_obj:
                            if new_settings is None:
                                new_settings = list(config_settings)
                            new_setting = dict(setting)
                            new_setting["left"] = converted_left
                            new_settings[idx] = new_setting
                if new_settings is not None:
                    if state["configs"] is None:
                        state["configs"] = dict(component.get("configs", {}) or {})
                    state["configs"]["settings"] = new_settings
                    if state["comp"] is component:
                        state["comp"] = dict(component)
                        state["comp"]["configs"] = state["configs"]
                    else:
                        state["comp"]["configs"] = state["configs"]

        _cow_configs_field(
            ("branches",),
            lambda s: _apply_global_var_mapping_to_schema(s, global_var_mappings),
            component,
            state,
        )
        _cow_configs_field(
            ("io_configs", "inputs_schema"),
            lambda s: _apply_global_var_mapping_to_schema(s, global_var_mappings),
            component,
            state,
        )

        # Legacy inputs live directly under component (not under configs)
        inputs_orig = component.get("inputs", {})
        if inputs_orig:
            converted_inputs = _apply_global_var_mapping_to_schema(inputs_orig, global_var_mappings)
            if converted_inputs is not inputs_orig:
                if state["comp"] is component:
                    state["comp"] = dict(component)
                state["comp"]["inputs"] = converted_inputs

        if state["comp"] is not component:
            new_components[i] = state["comp"]

    return new_ir


def _apply_global_var_mapping(ref_str: str, mappings: dict) -> str:
    """Apply global variable name mapping to a reference string.

    If ref_str is ${global.child_key} and mappings[child_key] = parent_var,
    return ${global.parent_var}.

    Adds a substring guard so that strings without either ``MEMORY_VARIABLE``
    or the legacy ``node_start.memory`` prefix bypass the regex engine —
    this is the dominant fast path on real IRs.

    Args:
        ref_str: Reference string (e.g., "${global.child_var}").
        mappings: Mapping from child key to parent var name.

    Returns:
        str: Converted reference string or original if no mapping exists.
    """
    if not isinstance(ref_str, str):
        return ref_str

    # Fast path: if the string has neither marker, no rewrite is possible.
    # 'in' on str is a C-level substring scan, ~ns; the regex sub below
    # would otherwise dominate CPU on schema-heavy IRs.
    if "MEMORY_VARIABLE" not in ref_str and _GLOBAL_REF_PATTERN_OLD not in ref_str:
        return ref_str

    def replace_memory_var(match: re.Match) -> str:
        child_var = match.group(1)
        parent_var = mappings.get(child_var)
        if parent_var:
            return f"${{MEMORY_VARIABLE.{parent_var}}}"
        return match.group(0)

    child_start_memory_var = _extract_start_memory_var(ref_str)
    if child_start_memory_var is not None:
        parent_var = mappings.get(child_start_memory_var)
        if parent_var:
            return f"${{MEMORY_VARIABLE.{parent_var}}}"

    mapped_ref = _MEMORY_VARIABLE_REF_TOKEN.sub(replace_memory_var, ref_str)
    if mapped_ref != ref_str:
        return mapped_ref

    return ref_str


def _apply_global_var_mapping_to_schema(schema: dict | list, mappings: dict) -> dict | list:
    """COW: recursively apply global var mapping to schema.

    Returns a new dict/list when (and only when) some descendant string is
    actually rewritten. Sub-trees with no mappable references keep their
    original reference, so the caller's cache is not mutated and un-hit
    sub-trees are shared at zero copy cost.

    Args:
        schema: Input schema dict or list (treated read-only).
        mappings: Mapping from child key to parent var name.

    Returns:
        The original ``schema`` reference if no replacement occurred, or a
        new dict/list sharing un-rewritten sub-trees with the original.
    """
    if isinstance(schema, dict):
        new = None
        for key, value in schema.items():
            if isinstance(value, str):
                converted = _apply_global_var_mapping(value, mappings)
                if converted is not value:
                    if new is None:
                        new = dict(schema)
                    new[key] = converted
            elif isinstance(value, (dict, list)):
                converted = _apply_global_var_mapping_to_schema(value, mappings)
                if converted is not value:
                    if new is None:
                        new = dict(schema)
                    new[key] = converted
        return new if new is not None else schema
    if isinstance(schema, list):
        new = None
        for i, item in enumerate(schema):
            if isinstance(item, str):
                converted = _apply_global_var_mapping(item, mappings)
                if converted is not item:
                    if new is None:
                        new = list(schema)
                    new[i] = converted
            elif isinstance(item, (dict, list)):
                converted = _apply_global_var_mapping_to_schema(item, mappings)
                if converted is not item:
                    if new is None:
                        new = list(schema)
                    new[i] = converted
        return new if new is not None else schema
    return schema


def _extract_source_component_ids(
    schema: dict, component_by_id: dict[str, Any]
) -> set[str]:
    """Extract source component IDs from reference paths in a schema.

    Parses the schema for reference patterns like ${node_id.field} and returns
    the set of source component IDs that exist in component_by_id.
    Skips special references (query, sys, global, etc.).
    """
    source_ids: set[str] = set()
    for ref_path in _iter_reference_paths(schema):
        source_id = ref_path.split(".", 1)[0]
        if not source_id or source_id in _SPECIAL_REF_ROOTS:
            continue
        if source_id in component_by_id:
            source_ids.add(source_id)
    return source_ids


class _ExecutionScopedBranchComponent(BranchComponent):
    """异常路由组件：路由条件使用当前节点会话，不使用构建期代理。"""

    def __init__(self):
        super().__init__()
        self._router = BranchRouter(False)

    async def invoke(self, inputs: Any, session: Any, context: Any) -> Any:
        set_component_exec(session, context, owner=self._router)
        self._router.set_session(session)
        return {}

    def add_component(self, graph: Any, node_id: str, wait_for_all: bool = False) -> None:
        graph.add_node(node_id, self.to_executable(), wait_for_all=wait_for_all)
        graph.add_conditional_edges(node_id, self._router)
        if hasattr(graph, "register_branch_targets"):
            graph.register_branch_targets(node_id, self._router.all_targets)



class _LoopPassThroughComponent(WorkflowComponent):
    """空操作组件（对应官方文档的 EmptyNode），用作 break 条件路由流的循环体末端节点。
    无论 break 还是 continue 路径，迭代结束后都经过此节点。"""

    async def invoke(self, inputs, session, context):
        return {}


class _ParallelInvokeLaneDoneComponent(WorkflowComponent):
    """Control marker emitted when one parallel lane has completed."""

    def skip_trace(self) -> bool:
        return True

    async def invoke(self, inputs, session, context):
        return {}


class _LaneSkipComponent(WorkflowComponent):
    """No-op marker that compensates a structurally inactive parallel lane.

    Appended to an outer mutually-exclusive branch arm which can only activate a
    strict subset of a parallel join's lanes (cross-branch lane reuse). Firing
    this skip feeds the dead lane's lane-done marker so the join's hard AND
    barrier ``[done_a, done_b, ...] -> join`` can complete on that arm instead
    of deadlocking. It carries no data and is hidden from the trace.
    """

    def skip_trace(self) -> bool:
        return True

    async def invoke(self, inputs, session, context):
        return {}


class _ParallelTransformLaneDoneComponent(WorkflowComponent):
    """Stream-preserving control marker for a completed parallel lane."""

    def skip_trace(self) -> bool:
        return True


    async def transform(
        self, inputs: Any, session: Any, context: Any
    ) -> AsyncIterator[Any]:
        async for chunk in _iter_parallel_stream_inputs(inputs):
            yield chunk


async def _iter_parallel_stream_inputs(inputs: Any) -> AsyncIterator[Any]:
    if hasattr(inputs, "__aiter__"):
        async for chunk in inputs:
            yield chunk
        return
    if isinstance(inputs, dict):
        for value in inputs.values():
            async for chunk in _iter_parallel_stream_inputs(value):
                yield chunk
        return
    if isinstance(inputs, (list, tuple)):
        for value in inputs:
            async for chunk in _iter_parallel_stream_inputs(value):
                yield chunk
        return
    if inputs is not None:
        yield inputs


class _LaneSentinelComponent(WorkflowComponent):
    """Stream-producer sentinel for a mixed parallel lane's non-stream terminal.

    A "mixed" parallel lane has both a streaming terminal (LLM) and a
    non-streaming terminal (e.g. Code) behind a conditional branch. The
    lane-done is wired as TRANSFORM and expects stream data from the streaming
    sibling; if the non-stream branch executes at runtime, the streaming
    sibling never produces and the lane-done raises 112052 ("no stream data in").

    This sentinel sits between the non-stream terminal and the lane-done. When
    the non-stream branch fires, the sentinel is scheduled and emits a single
    stream frame, which satisfies the lane-done's CNF OR-group ``{LLM, sentinel}``
    so its ``stream_call`` runs (no 112052) and the not-executed LLM sibling's
    queue is closed via the group machinery (no hang). The sentinel's frame is
    keyed by its own id, so the lane-done's schema (which references the LLM)
    does not route it -- the LLM field resolves to empty, matching the fact
    that the LLM branch did not execute.
    """

    def skip_trace(self) -> bool:
        return True


    async def stream(self, inputs: Any, session: Any, context: Any) -> AsyncIterator[Any]:
        # One empty data frame: its first_frame=True arrival starts the
        # lane-done's stream_call task; the END frame emitted right after
        # satisfies the OR-group. Value is irrelevant (not routed by schema).
        yield ""


def _detect_mixed_lane_sentinels(
    plan: ParallelJoinPlan,
    parallel_stream_done_inputs: dict[str, dict],
    ir_stream_source_ids: set[str],
) -> dict[str, str]:
    """Detect non-stream terminals on mixed parallel lanes and map each to a
    sentinel node id.

    A lane is "mixed" when its ``done_node`` is in ``parallel_stream_done_inputs``
    (i.e. it has a streaming terminal, so it is wired as a TRANSFORM lane-done
    that expects stream data) but it ALSO has at least one non-stream terminal
    (a terminal source not in ``ir_stream_source_ids``). When the non-stream
    branch executes, the streaming sibling never produces -> 112052.

    Returns ``{non_stream_terminal_id: sentinel_id}`` for each non-stream
    terminal of a mixed lane. Pure-stream lanes (all terminals stream) and
    pure-batch lanes (done_node not in ``parallel_stream_done_inputs``) get no
    sentinel.
    """
    sentinels: dict[str, str] = {}
    for join_spec in plan.joins.values():
        for lane in join_spec.lanes:
            if lane.done_node not in parallel_stream_done_inputs:
                # Pure batch lane -> InvokeLaneDone, no stream gate, no sentinel.
                continue
            done_key = _sanitize_node_id(lane.done_node)
            for terminal_source, _ in lane.terminals:
                if terminal_source in ir_stream_source_ids:
                    continue  # streaming terminal -> the real producer, no sentinel
                if terminal_source in sentinels:
                    continue  # already assigned (e.g. same terminal via two branch ids)
                term_key = _sanitize_node_id(terminal_source)
                sentinels[terminal_source] = f"_lane_sentinel__{done_key}__{term_key}"
    return sentinels


class _RoutedIntentDetection(IntentDetection):
    def __init__(self, configs: dict):
        super().__init__(configs)
        self._router = BranchRouter(True)

    def add_branch(
        self, condition: Any, target: str | list[str], branch_id: str | None = None
    ) -> None:
        self._router.add_branch(condition, target, branch_id=branch_id)

    async def invoke(
        self, inputs: Any, session: Any, context: Any, **kwargs: Any
    ) -> Any:
        # 路由属主组件：session/context 走引擎 execution_session_ctx 通道（**不
        # reset**——路由 dispatch 在 invoke 返回后的同一 NodeTask 里执行，
        # 需读到组件级 session；super().invoke 入口同值再 set，幂等）。
        # owner 传本组件 router：读取侧做归属校验，避免同 task 内旧值误读。
        # 存组件面包装器（与旧 `self._session = session` 同物，组件自身读点
        # 依赖包装器 API）；BaseSession 契约由 resolve_routing_session 读取端解包满足。
        set_component_exec(session, context, owner=self._router)
        return await super().invoke(inputs, session, context, **kwargs)

    def add_component(
        self, graph: Any, node_id: str, wait_for_all: bool = False
    ) -> None:
        graph.add_node(node_id, self.to_executable(), wait_for_all=wait_for_all)
        graph.add_conditional_edges(node_id, self._router)
        # Register branch targets for CNF barrier resolution at compile time
        if hasattr(graph, "register_branch_targets"):
            all_targets = self._router.all_targets
            if len(all_targets) > 1:
                graph.register_branch_targets(node_id, all_targets)


def _resolve_intent_fields(
    current_ir_data: Dict[str, Any],
    parent_intent: Optional[Dict[str, Any]],
) -> tuple[str, str]:
    """R-04: 父级 per-reference intent 覆盖,应用到 per-config metadata(不写缓存 IR 对象)。

    非空才覆盖(``or`` 短路),语义等价于旧实现的
    ``if child_intent.get("name"): ...`` / ``if child_intent.get("description"): ...``。
    parent_intent 非 dict 或字段为空时,回退子 IR 原值。
    """
    override = parent_intent if isinstance(parent_intent, dict) else {}
    intent_name = override.get("name") or current_ir_data.get("intent_name", "")
    intent_description = override.get("description") or current_ir_data.get(
        "intent_description", ""
    )
    return intent_name, intent_description


def _workflow_trace_identity(workflow) -> dict | None:
    """从 Workflow 提取业务工作流身份（workflow_id / workflow_name）。

    供 IR 转换期构建的 traced model 做 LLM span 归因：react 组件壳下的
    子 llm span 因此带上业务 workflow_id（首调并入壳时壳自身值优先，
    core 侧 write-if-absent）。card.id 即 ir 的 workflowId（agent IR 时
    为 agentId），跨执行稳定，可安全用于定义级产物。
    """
    card = getattr(workflow, "card", None)
    identity = {}
    workflow_id = str(getattr(card, "id", "") or "")
    workflow_name = str(getattr(card, "name", "") or "")
    if workflow_id:
        identity["workflow_id"] = workflow_id
    if workflow_name:
        identity["workflow_name"] = workflow_name
    return identity or None


# IR 转换期的业务身份通道：_add_component / 单组件调试在调用
# _create_component 前置值，仅 LLMReAct 分支消费（构建期装饰 model）。
# 走 ContextVar 而非新增 _create_component 形参：该方法被大量测试按
# 旧签名 mock（外部在途分支亦然），任何新 kwarg 都会令其 TypeError；
# ContextVar 对 mock 透明，identity 未置时降级为 None。
_TRACE_IDENTITY: ContextVar[dict | None] = ContextVar("oj_ir_trace_identity", default=None)


async def _convert_llm_react_node(configs: dict, node_id: str, identity: dict = None):
    """把旧版 jiuwen.LLMReAct 节点 IR 转成 FlowAgent。

    映射 camelCase configs → FlowAgentConfig + tools + Model，复用现有 FlowAgent
    执行能力。maxIteration 表示允许执行的最大工具调用轮次。

    Args:
        configs: LLMReAct 节点的 configs（含 systemPrompt/model/plugins/maxIteration/...）。
        node_id: 节点 id，作为 resource_mgr tag。
        identity: LLM span 业务归因键（workflow_id/...，见 _workflow_trace_identity），
            单组件调试（无工作流壳）时是 llm span 唯一的业务身份来源。

    Returns:
        FlowAgent 实例。
    """
    from agent_runtime.common.model_adapters import adapt_react_agent_config
    from agent_runtime.common.trace_compat import (
        DEFINITION_SCOPED_SESSION_ID,
        build_traced_model,
    )
    from jiuwen.extension.wrapper.restful_api_loader import load_restful_api_from_ir
    from openjiuwen.core.foundation.llm import Model as SDKModel
    from openjiuwen.core.runner import Runner

    # ① model 配置：adapter + provider + Model（对齐 llm_chain 范式）
    provider = _get_model_config_provider()
    adapted_conf = adapt_react_agent_config(configs)
    llm_comp_config = await provider.get_llm_config(adapted_conf)
    # 转换产物是定义级组件（跨执行复用），构建时不存在真实会话 id——显式落
    # 定义级常量而非退 x-request-id（请求级 id 盖在复用模型上会错归属）；
    # 会话归因由执行期 trace 树承担（span 挂真实工作流组件壳/trace 下）；
    # ``identity`` 携带业务 workflow_id（card.id 跨执行稳定）：单组件调试
    # 无工作流壳，react 的 llm span 全靠它保持业务可查
    model = build_traced_model(
        SDKModel(
            model_client_config=llm_comp_config.model_client_config,
            model_config=llm_comp_config.model_config,
        ),
        session_id=DEFINITION_SCOPED_SESSION_ID,
        identity=identity,
    )
    # IR 策略的 X-Auth-Token 属请求级凭证：Model 跨执行复用，token 由代理
    # 在每次调用时按当次请求注入（非 IR 策略原样返回）。
    from agent_runtime.common.request_scoped_model import bind_request_scoped_auth

    model = bind_request_scoped_auth(
        model, llm_comp_config.model_client_config
    )
    # LLMReAct 内部 ReAct 循环的每次模型调用经装饰器各产一个带 usage/ttft
    # 的 llm span（首调并入 LLM 类组件壳、后续为壳下子 span，由 core 门控）

    # ② plugins[] → List[Tool]
    tools = []
    for plugin_conf in configs.get("plugins", []) or []:
        try:
            tool_id = load_restful_api_from_ir(plugin_conf, tag=node_id)
            tool = Runner.resource_mgr.get_tool(tool_id, tag=node_id)
            if tool is not None:
                tools.append(tool)
        except Exception as exc:
            logger.error(
                f"Failed to load plugin {plugin_conf.get('name', '')} for node {node_id}: {exc}"
            )

    # ③ 映射 camelCase → FlowAgentConfig
    max_iteration = configs.get("maxIteration", 9)
    flow_agent_config = FlowAgentConfig(
        system_prompt=configs.get("systemPrompt", ""),
        max_iteration=max_iteration,
        llm_config={},  # model 走 set_llm 注入，llm_config 留空
        plugins=configs.get("plugins", []) or [],
    )

    # ④ 构造 FlowAgent（FlowAgent/FlowAgentConfig 顶部已 import，用裸名）
    agent = FlowAgent(
        config=flow_agent_config,
        tools=tools,
        model=model,
    )
    return agent


def _trim_field_definitions(items: Any) -> List[dict]:
    """裁剪字段定义，仅保留调试回显所需的 id/type/schema 结构。

    preDefinedFields 中夹杂 default_value、storage_method 等与回显无关
    的字段，保留会放大 checkpoint 序列化体积，这里只取类型声明。
    """
    if not isinstance(items, list):
        return []
    trimmed: List[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        entry = {key: item[key] for key in ("id", "type") if key in item}
        schema = item.get("schema")
        if isinstance(schema, list):
            entry["schema"] = _trim_field_definitions(schema)
        elif isinstance(schema, dict) and schema:
            entry["schema"] = _trim_field_definitions([schema])[0]
        trimmed.append(entry)
    return trimmed


class IRConverter:
    """IR转换工具类。

    该类用于识别和转换中间表示(IR)数据，包括验证IR版本、创建Agent配置、
    从IR数据创建Agent和Agent Group配置、将IR数据转换为Agent或Agent Group实例等。
    """

    @staticmethod
    def extract_component_name_type_map(ir_data: dict) -> dict[str, dict]:
        """从 workflow IR 数据中提取 {component_id: {name, type}} 映射。

        用于在 TraceSchema → StreamData 转换时，用 IR 中定义的显示名称
        和类型覆盖 openjiuwen tracer 生成的 node_id 格式 componentName。

        Args:
            ir_data: Workflow IR 数据字典，包含 components 数组。

        Returns:
            dict: {component_id: {"name": str, "type": str}} 映射字典。
        """
        result: dict[str, dict] = {}
        components = ir_data.get("components") or []
        for comp in components:
            comp_id = comp.get("id")
            if not comp_id:
                continue
            result[comp_id] = {
                "name": comp.get("name", ""),
                "type": comp.get("type", ""),
            }
        return result

    @staticmethod
    async def extract_node_defs(ir_data: dict) -> dict[str, dict[str, dict]]:
        """从 workflow IR 数据中递归提取节点定义：{workflow_id: {node_id: {node_name, node_type, configs}}}。

        存入 session global_state 后供回调通过
        session.state().get_global("__node_defs__") 读取。

        为减少 checkpoint 序列化体积，configs 仅保留 type_convert 回调必需的
        userFields/systemFields 的 inputs/outputs 子字段，移除 model、
        templateContent、reference 等大字段。Start 节点的记忆变量声明在
        preDefinedFields 中，调试回显需按声明类型转换，因此额外保留一份
        裁剪后的 preDefinedFields.inputs。SubWorkflow 递归读取 reference
        在裁剪前从原始 configs 完成，不受裁剪影响。

        返回两层 dict，按 workflow_id 隔离，避免父子/嵌套工作流中
        相同 node_id 的映射互相覆盖。

        遇到 SubWorkflow 组件时，会递归加载子工作流 IR 并提取其内部节点定义，
        子工作流的定义以子工作流自身 workflowId 为 key 存储。

        Args:
            ir_data: Workflow IR 数据字典，包含 components 数组。

        Returns:
            dict: {workflow_id: {node_id: {node_name, node_type, configs}}} 两层映射字典。
        """
        workflow_id = ir_data.get("workflowId", "")
        result: dict[str, dict[str, dict]] = {}
        current_wf_defs: dict[str, dict] = {}
        components = ir_data.get("components") or []
        # SubWorkflow 子路径收集（保序，可含重复），循环后并发预取
        sub_workflow_paths: list = []
        for comp in components:
            comp_id = comp.get("id")
            if not comp_id:
                continue
            # 原始 configs，用于递归读取 reference（裁剪前）
            raw_configs = comp.get("configs") or {}
            # 仅保留 type_convert 回调必需的 userFields/systemFields 子字段
            uf = raw_configs.get("userFields") or {}
            sf = raw_configs.get("systemFields") or {}
            pdf = raw_configs.get("preDefinedFields") or {}
            node_configs: dict = {
                "userFields": {
                    "inputs": uf.get("inputs", []),
                    "outputs": uf.get("outputs", []),
                },
                "systemFields": {
                    "inputs": sf.get("inputs", []),
                    "outputs": sf.get("outputs", []),
                },
            }
            # Start 的记忆变量声明只在 preDefinedFields 里，裁剪后保留供调试回显
            pdf_inputs = _trim_field_definitions(pdf.get("inputs"))
            if pdf_inputs:
                node_configs["preDefinedFields"] = {"inputs": pdf_inputs}
            node_def: dict = {
                "node_name": comp.get("name", ""),
                "node_type": comp.get("type", ""),
                "configs": node_configs,
            }
            current_wf_defs[comp_id] = node_def
            # 递归提取 SubWorkflow 子工作流内部节点：先收集子路径，
            # 循环结束后并发预取，再按原顺序逐个递归提取
            ir_type = comp.get("type", "")
            if ir_type in {"jiuwen.subWorkflow", "jiuwen.workflowComposite"}:
                reference = raw_configs.get("reference") or {}
                child_path = reference.get("path", "")
                if child_path:
                    sub_workflow_paths.append(child_path)
        # 并发预取子工作流 IR；单失败不中断其余（对齐原 try/except 吞错
        # 继续语义），失败项连同其递归一起跳过。占位判断用 BaseException
        # 以覆盖 CancelledError（其非 Exception 子类）
        child_irs = await async_ir_load_batch(
            sub_workflow_paths, return_exceptions=True
        )
        for child_path, child_ir in zip(sub_workflow_paths, child_irs, strict=True):
            if isinstance(child_ir, BaseException):
                logger.debug(
                    "Failed to load sub workflow IR from %s for node defs extraction",
                    child_path,
                )
                continue
            try:
                child_defs = await IRConverter.extract_node_defs(child_ir)
                result.update(child_defs)
            except Exception:
                logger.debug(
                    "Failed to extract node defs from sub workflow IR %s",
                    child_path,
                )
        if current_wf_defs and workflow_id:
            result[workflow_id] = current_wf_defs
        return result

    @staticmethod
    def node_defs_to_component_name_type_map(
        node_defs: dict[str, dict[str, dict]],
    ) -> dict[str, dict]:
        """从 extract_node_defs 的递归结果派生扁平的 {component_id: {name, type}} 映射。

        遍历所有 workflow_id 下的节点定义（含子工作流内部节点），
        展平为 component_id → {name, type}，用于在 TraceSchema → StreamData
        转换时覆盖 componentName/componentType。
        """
        result: dict[str, dict] = {}
        for wf_nodes in node_defs.values():
            for comp_id, node_def in wf_nodes.items():
                result[comp_id] = {
                    "name": node_def.get("node_name", ""),
                    "type": node_def.get("node_type", ""),
                }
        return result

    @staticmethod
    def validate_ir_version(ir_data: dict, ir_type: IRType):
        """
        Validate whether the IR data if of the supported version.
        :param ir_data: Dictionary parsed from JSON IR file.
        :param ir_type: IRType 'Agent' or 'Workflow'.
        """
        if ir_type == IRType.Agent and _AGENT_VERSION not in ir_data:
            raise JiuWenBaseException(
                error_code=StatusCode.IR_DATA_VALIDATION_ERROR.code,
                message=f"IR missing field - {_AGENT_VERSION}",
            )
        if ir_type == IRType.Workflow and _WORKFLOW_VERSION not in ir_data:
            raise JiuWenBaseException(
                error_code=StatusCode.IR_DATA_VALIDATION_ERROR.code,
                message=f"IR missing field - {_WORKFLOW_VERSION}",
            )

        supported_ir_version = os.environ.get(
            EXECUTION_SUPPORTED_IR_VERSIONS_KEY, DEFAULT_SUPPORTED_IR_VERSIONS
        )
        try:
            supported_ir_version_lst = safe_json_loads_raise_exception(
                supported_ir_version
            )
        except ValueError as exc:
            raise JiuWenBaseException(
                error_code=StatusCode.IR_VERSION_INCORRECTLY_CONFIGURED.code,
                message=StatusCode.IR_VERSION_INCORRECTLY_CONFIGURED.errmsg,
            ) from exc
        if not isinstance(supported_ir_version_lst, list):
            raise JiuWenBaseException(
                error_code=StatusCode.IR_VERSION_INCORRECTLY_CONFIGURED.code,
                message=StatusCode.IR_VERSION_INCORRECTLY_CONFIGURED.errmsg,
            )
        ir_version = ir_data.get(_AGENT_VERSION) or ir_data.get(_WORKFLOW_VERSION) or ""
        if ir_version not in supported_ir_version_lst:
            raise JiuWenBaseException(
                error_code=StatusCode.IR_VERSION_NOT_SUPPORTED.code,
                message=StatusCode.IR_VERSION_NOT_SUPPORTED.errmsg,
            )

    @staticmethod
    async def create_agent_config(
        ir_data, llm, task_model, task_id, conversation_id=""
    ):
        """
        Create agent configuration from IR data.
        """
        workflows = await AgentIrUtils.get_controller_workflow_configs(ir_data)
        intent_identification = AgentIrUtils.get_intent_identification_configs(ir_data)

        # 从 IR 中提取 plugins 配置
        agent_id = ir_data.get("agentId", "Default_Agent_Id")
        agent_version = ir_data.get("agentVersion", "Default_Agent_Version")
        agent_id_in_config = f"{agent_id}_{agent_version}"
        plugin_irs = ir_data.get("configs", {}).get("plugins")
        plugins = None
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                f"[PluginLoad] create_agent_config: plugin_irs count={len(plugin_irs) if plugin_irs else 0}, "
                f"agent_id={agent_id}, "
                f"configs keys="
                f"{list(ir_data.get('configs', {}).keys()) if isinstance(ir_data.get('configs'), dict) else 'N/A'}"
            )
        if plugin_irs:
            plugins = []
            for idx, plugin_ir in enumerate(plugin_irs):
                try:
                    plugin = PluginIRConverter.ir_to_plugin(plugin_ir, agent_id, conversation_id)
                    plugins.append(plugin)
                    if logger.isEnabledFor(logging.DEBUG):
                        logger.debug(
                            f"[PluginLoad] create_agent_config: "
                            f"Successfully loaded plugin '{plugin_ir.get('name', 'unknown')}'"
                        )
                except Exception as exc:
                    plugin_name = plugin_ir.get("name", plugin_ir.get("id", f"index_{idx}"))
                    logger.error(
                        f"[PluginLoad] create_agent_config: Failed to convert plugin '{plugin_name}': {exc}. "
                        f"Skipping. IR keys: {list(plugin_ir.keys())}"
                    )

        # 从 IR 中提取 skills 配置
        skills_config = ir_data.get("configs", {}).get("skills", {})
        skill_dir = (
            skills_config.get("skill_dir", "")
            if isinstance(skills_config, dict)
            else ""
        )
        skill_info = (
            skills_config.get("skill_info", [])
            if isinstance(skills_config, dict)
            else []
        )

        return AgentConfig(
            model=llm,
            plan_config=task_model.configs.plan_config,
            plugins=plugins,
            workflows=workflows.normal,
            start_workflow=workflows.start,
            end_workflow=workflows.end,
            default_workflow=workflows.default,
            global_workflows=workflows.global_workflows,
            task_id=task_id,
            user_prompt=task_model.configs.sys_prompt_template,
            intent_workflows=workflows.intent,
            intent_identification=intent_identification,
            context=task_model.configs.context,
            memory_config=task_model.configs.memory_config,
            agent_id=agent_id_in_config,
            skill_dir=skill_dir,
            skill_info=skill_info,
        )

    @staticmethod
    async def create_all_agents_config_list(root_ir_data, conversation_id, cust_headers=None, project_id=""):
        """
        Create All agents config: List[AgentConfig]

        cust_headers 和 project_id 从请求上下文传入，不再硬编码为空。
        """
        if cust_headers is None:
            cust_headers = {}
        all_configs: List[AgentConfig] = []
        agent_info_map: Dict[str, Dict[str, Any]] = {}

        async def _recursive_create(
            current_ir_data: Dict[str, Any],
            parent_metadata: Optional[AgentMetaData],
            parent_description: Optional[str] = None,
            parent_intent: Optional[Dict[str, Any]] = None,
        ) -> AgentConfig:
            """for each agent, return its child AgentConfig"""
            try:
                AgentIrValidator(**current_ir_data)
            except ValidationError as exc:
                raise JiuWenBaseException(
                    StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.code,
                    StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.errmsg.format(
                        error_msg=f"Agent_ir validate failed, root_case={format_pydantic_validation_error_message(exc)}"
                    ),
                ) from exc
            # R-04: intent 覆盖写到 per-config metadata,不写缓存 IR 对象(避免污染 cache_ir_queue)
            _intent_name, _intent_description = _resolve_intent_fields(
                current_ir_data, parent_intent
            )
            current_metadata = AgentMetaData(
                id=current_ir_data.get("agentId"),
                name=current_ir_data.get("agentName"),
                description=parent_description
                or current_ir_data.get("description", ""),
                intent_name=_intent_name,
                intent_description=_intent_description,
                ir_path=current_ir_data.get("ir_path"),
                mode=current_ir_data.get("configs", {}).get("mode", "Controller"),
            )
            child_metadata_list: List[AgentMetaData] = []
            # check if current ir_data has child agents
            children = current_ir_data.get("configs", {}).get("agents") or []
            # 并发预取全部子 Agent IR（原为 for 循环逐个 await，串行 IO 往返
            # 是多智能体构建期的主要耗时）；递归转换在预取完成后仍按原顺序
            # 串行执行，intent 覆盖（R-04）等转换语义不变
            children_irs = await async_ir_load_batch(
                [child.get("ir_path") for child in children]
            )
            for child, child_ir_data in zip(children, children_irs, strict=True):
                # IR 转换递归热路径：每子代理一条 routine 进度日志，降级为 DEBUG 并加守卫
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug(
                        "loading ir data of %s",
                        child.get("id"),
                        simple_log="loading ir data of child",
                    )
                # 支持从父Agent修改子Agent描述
                parent_description = child.get("description", "")
                # R-04: intent 覆盖通过参数下传到子的 current_metadata,不再原地写 child_ir_data
                child_intent = child.get("intent") if isinstance(child.get("intent"), dict) else None
                child_config = await _recursive_create(
                    child_ir_data,
                    current_metadata,
                    parent_description,
                    parent_intent=child_intent,
                )
                child_config.metadata.ir_path = child.get("ir_path")
                child_config.metadata.mode = child.get(
                    "mode", child_config.metadata.mode
                )
                child_metadata_list.append(child_config.metadata)

            task_id = str(secrets.token_hex(24))
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    f"conversation_id: {conversation_id} generate task_id: {task_id} for this request",
                    simple_log="conversation generate task",
                )
            task_model, model_configs = AgentIrUtils().get_task_model(
                current_ir_data, task_id
            )
            # 创建LLM模型（合并变量）
            if model_configs:
                llm = await IRConverter._create_llm_model(
                    model_configs,
                    cust_headers=cust_headers,
                    project_id=project_id,
                    identifiers=_LLMModelIdentifiers(
                        task_id=task_id,
                        conversation_id=conversation_id,
                        agent_id=current_metadata.id or "",
                        agent_name=current_metadata.name or "",
                    ),
                )
            else:
                llm = None
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    f"processing agent config of {current_metadata.id}",
                    simple_log="processing agent config",
                )
            current_config = await IRConverter.create_agent_config(
                current_ir_data, llm, task_model, task_id
            )
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    f"get agent config of {current_metadata.id} success",
                    simple_log="get agent config",
                )
            current_config.metadata = current_metadata
            current_config.parent_agent_metadata = parent_metadata
            current_config.child_agents_metadata = child_metadata_list
            current_config.ir_path = current_ir_data.get("ir_path")
            current_config.is_published = current_ir_data.get("is_published")

            agent_info_map[current_ir_data.get("agentId")] = {
                "task_id": task_id,
                "task_model": task_model,
            }
            all_configs.append(current_config)
            return current_config

        await _recursive_create(root_ir_data, parent_metadata=None)

        return all_configs, agent_info_map

    @staticmethod
    async def create_agent_group_config(root_ir_data, conversation_id, cust_headers=None, project_id=""):
        """
        Create agent group configuration from root IR data with cache

        cust_headers 和 project_id 从请求上下文传入。
        """
        # 首先尝试从缓存获取
        cache_key = root_ir_data.get("ir_path", "")
        agent_group_config_result = None
        cache_enabled = str(
            os.environ.get("AGENT_GROUP_CACHE_ENABLE", "false")
        ).lower() == "true" and root_ir_data.get("is_published", False)
        if cache_enabled:
            agent_group_config_result = await timed_cache_op(
                "agent group config retrieval",
                cache_agent_group_queue.aget(cache_key),
                cache_key,
            )
            if agent_group_config_result:
                logger.info(
                    f"Cache hit for agent group config: {root_ir_data.get('agentId')}",
                    simple_log="Cache hit for agent group config",
                )
                return agent_group_config_result
            logger.info(
                f"Cache miss for agent group: {root_ir_data.get('agentId')}, need to create new config",
                simple_log="Cache miss for agent group, need to create new config",
            )

        agents_all, agent_info_map = await IRConverter.create_all_agents_config_list(
            root_ir_data, conversation_id, cust_headers=cust_headers, project_id=project_id
        )
        max_agent_calls = root_ir_data.get("max_agent_calls", 10)
        if (
            not isinstance(max_agent_calls, int)
            or isinstance(max_agent_calls, bool)
            or max_agent_calls < 1
        ):
            raise JiuWenBaseException(
                StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.code,
                StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.errmsg.format(
                    error_msg=f"Agent_ir validate failed, "
                    f"root_case= max_agent_calls is not a valid integer {max_agent_calls}"
                ),
            )

        agent_group_config_result = (
            AgentGroupConfig(
                group_id=root_ir_data.get("agentId"),
                group_name=root_ir_data.get("agentName"),
                description=root_ir_data.get("description", ""),
                main_agent=agents_all[-1],
                agents=agents_all,
                group_settings=GroupSettings(),
                max_agent_calls=max_agent_calls,
            ),
            agent_info_map,
        )
        if cache_enabled:
            await timed_cache_op(
                "Caching agent group config",
                cache_agent_group_queue.aput(cache_key, agent_group_config_result),
                cache_key,
            )
            logger.info(
                f"Cached agent group config for: {root_ir_data.get('agentId')}",
                simple_log="Caching agent group config",
            )

        return agent_group_config_result

    @staticmethod
    async def create_or_restore_agent(agent_config, conversation_id):
        """
        Create a new agent or restore from saved state.
        """
        cache_enabled = (
            str(os.environ.get(AGENT_CACHE_ENABLE_KEY, "false")).lower() == "true"
            and agent_config.is_published
        )
        agent = None
        if cache_enabled:
            agent = await timed_cache_op(
                "Agent instance retrieval",
                cache_agent_queue.aget(agent_config.ir_path, should_refresh_ttl=True),
                agent_config.ir_path,
            )

        if agent is None:
            agent = Agent(agent_config)
            if cache_enabled:
                await timed_cache_op(
                    "Caching agent instance",
                    cache_agent_queue.aput(agent_config.ir_path, agent),
                    agent_config.ir_path,
                )

        serialized_data = await AsyncStateManager().get_state(conversation_id)
        if not serialized_data:
            return agent
        agent_state = deserialize_object(serialized_data)
        await agent.load_state(agent_state)
        return agent

    @staticmethod
    def identify_ir(ir_data: dict) -> IRType:
        """
        识别IR数据是用于Agent还是Workflow。

        该方法通过检查IR数据中的特定字段（如'workflowId'和'agentId'）来判断IR数据的类型。
        如果IR数据中包含'workflowId'，则识别为Workflow类型；
        如果包含'agentId'，则进一步判断是否为多Agent(MultiAgents)类型；
        如果既不包含'workflowId'也不包含'agentId'，则抛出异常。

        在识别类型后，会调用validate_ir_version方法验证IR版本是否受支持。

        Args:
            ir_data (dict): 从JSON IR文件解析得到的字典数据。

        Returns:
            IRType: 返回IR类型，可能是'Agent'、'Workflow'或'MultiAgents'。

        Raises:
            JiuWenBaseException: 如果IR数据既不包含'workflowId'也不包含'agentId'时抛出异常。
        """
        if "workflowId" in ir_data:
            ir_type = IRType.Workflow
        elif "agentId" in ir_data:
            agents = ir_data.get("configs", {}).get("agents", [])
            if agents:
                # 有任何子 Agent 配置就走 MultiAgents（包括 PlanExecute 模式的子 Agent）
                ir_type = IRType.MultiAgents
            elif "deep_search_execute_mode" in ir_data.get("configs"):
                ir_type = IRType.DeepResearch
            else:
                ir_type = IRType.Agent
        else:
            raise JiuWenBaseException(
                error_code=StatusCode.IR_DATA_VALIDATION_ERROR.code,
                message=StatusCode.IR_DATA_VALIDATION_ERROR.errmsg,
            )
        IRConverter.validate_ir_version(ir_data, ir_type)
        return ir_type

    @staticmethod
    async def ir_to_agent(ir_data: dict, conversation_id="", **kwargs) -> Agent:
        """
        Convert IR data to an Agent instance.
        :param ir_data: Dictionary parsed from JSON IR file.
        :param conversation_id: Conversation ID for state management.
        :return: Agent instance.
        """
        IRConverter._validate_agent_ir(ir_data)

        task_id = get_x_execution_id()
        logger.info(
            f"conversation_id: {conversation_id} generate task_id: {task_id} for this request"
        )
        task_model, model_configs = AgentIrUtils().get_task_model(ir_data, task_id)
        cust_headers = kwargs.get("cust_headers", {})
        if model_configs:
            llm = await IRConverter._create_llm_model(
                model_configs,
                cust_headers,
                kwargs.get("project_id", ""),
                identifiers=_LLMModelIdentifiers(
                    task_id=task_id,
                    conversation_id=conversation_id,
                    agent_id=ir_data.get("agentId", ""),
                    agent_name=ir_data.get("agentName", ""),
                ),
            )
        else:
            llm = None
        agent_config = await IRConverter.create_agent_config(
            ir_data, llm, task_model, task_id, conversation_id
        )

        # 设置子Agent元数据（用于Controller模式判断是否有PE Agent）
        IRConverter._set_child_agents_metadata(agent_config, ir_data)

        # 创建或恢复agent
        agent = await IRConverter.create_or_restore_agent(agent_config, conversation_id)
        agent = IRConverter._finalize_agent(
            agent,
            agent_config,
            task_model,
            ir_data,
            cust_headers,
            conversation_id=conversation_id,
        )
        return IRConverter._wrap_agent_with_facade(agent)

    @staticmethod
    async def ir_to_agent_group(
        root_ir_data: dict, conversation_id="", **kwargs
    ) -> HierarchicalAgentGroup:
        """
        将IR数据转换为AgentGroup实例。

        该异步方法接收从JSON IR文件解析出的字典数据，创建或恢复Agent Group配置，并更新Agent Group的提示信息。
        它首先调用create_agent_group_config方法生成Agent Group配置和Agent信息映射，然后调用create_or_restore_agent_group方法创建或恢复Agent Group实例。
        最后，使用update_group_prompt方法更新Agent Group的提示信息。

        Args:
            root_ir_data (dict): 从JSON IR文件解析得到的字典数据。
            conversation_id (str): 用于状态管理的对话ID。
            **kwargs: 可变关键字参数，用于传递额外的信息。

        Returns:
            HierarchicalAgentGroup: 转换后的Agent Group实例。

        """
        (
            agent_group_config,
            agent_info_map,
        ) = await IRConverter.create_agent_group_config(
            root_ir_data, conversation_id,
            cust_headers=kwargs.get("cust_headers"),
            project_id=kwargs.get("project_id", ""),
        )
        agent_group = await IRConverter.create_or_restore_agent_group(
            agent_group_config, conversation_id
        )
        agent_group.update_group_prompt(agent_info_map)
        return agent_group

    @staticmethod
    async def create_or_restore_agent_group(
        agent_group_config: AgentGroupConfig, conversation_id: str
    ) -> HierarchicalAgentGroup:
        """
        create_or_restore_agent_group
        Args:
            agent_group_config:
            conversation_id: String

        Returns:

        """
        agent_group = HierarchicalAgentGroup(agent_group_config)
        serialized_data = await AsyncStateManager().get_state(conversation_id)
        if not serialized_data:
            await agent_group.start()
            return agent_group
        group_state = deserialize_object(serialized_data)
        await agent_group.start(group_state)
        return agent_group

    @staticmethod
    async def ir_to_workflow(ir_data: dict, **kwargs) -> Workflow:
        """
        Convert IR data to a LazyWorkflow shell wrapping an openjiuwen Workflow.

        Returns a ``LazyWorkflow`` — a lightweight ``Workflow`` subclass whose
        ``invoke``/``stream`` defer the actual ``build_openjiuwen_workflow_from_ir``
        call to first execution. This avoids eagerly building the entire graph
        (and all child workflows) at registration time when only a subset of
        branches will actually be executed per request.

        :param ir_data: Dictionary parsed from JSON IR file.
        :param kwargs: Forwarded to ``build_openjiuwen_workflow_from_ir`` at
            instantiation time (preserved on the LazyWorkflow shell).
        :return: LazyWorkflow (subclass of Workflow).
        """
        # Convert old global variable references to new format
        converted_ir_data = _convert_global_variable_refs_in_ir(ir_data)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("param extra: parent converted_ir_data: %s", converted_ir_data)
        return LazyWorkflow(ir_data=converted_ir_data, build_kwargs=kwargs)

    @staticmethod
    async def async_ir_to_workflow(ir_data: dict, **kwargs) -> Workflow:
        """Async alias of :meth:`ir_to_workflow`.

        Returns a ``LazyWorkflow`` so that the actual Workflow build is deferred
        to the first ``invoke``/``stream`` call. Kept as async for backward
        compatibility with callers that use ``await``.

        Args:
            ir_data (dict): Dictionary parsed from JSON IR file.
            **kwargs: Forwarded to ``build_openjiuwen_workflow_from_ir`` at
                instantiation time.

        Returns:
            LazyWorkflow (subclass of Workflow).
        """
        # Convert old global variable references to new format
        converted_ir_data = _convert_global_variable_refs_in_ir(ir_data)
        return LazyWorkflow(ir_data=converted_ir_data, build_kwargs=kwargs)

    @staticmethod
    async def build_openjiuwen_workflow_from_ir(ir_data: dict, **kwargs) -> Workflow:
        """Core IR -> openjiuwen Workflow conversion.

        Public entry point for materializing an IR dict into an executable
        Workflow. Called directly by callers that need a fully-built graph
        (e.g. white-box tests inspecting ``_internal._workflow_spec``), and
        called by ``LazyWorkflow.instantiate`` on first ``invoke``/``stream``.
        """
        import time as _time

        t_total = _time.perf_counter()

        if not isinstance(ir_data, dict):
            raise ValueError("ir_data must be a dict")

        register_error_recovery_handler()
        apply_parallel_branch_grouping_patch()
        from jiuwen.extension.patches.nested_branch_barrier_patch import (
            apply_nested_branch_barrier_patch,
        )
        apply_nested_branch_barrier_patch()

        card = WorkflowCard(
            id=ir_data.get("workflowId") or ir_data.get("agentId") or "",
            name=ir_data.get("workflowName")
                or ir_data.get("workflowId")
                or ir_data.get("agentName")
                or ir_data.get("agentId")
                or "",
            description=ir_data.get("description") or "",
        )
        workflow = Workflow(card=card)

        global_model = (ir_data.get("configs") or {}).get("model")

        components = ir_data.get("components") or []
        if not components:
            raise ValueError("ir_data.components is empty")

        node_by_id = {node.get("id"): node for node in components if node.get("id")}
        connections = _normalize_list(ir_data.get("connections") or [])

        # Pre-collect every loop body component ID *before* any lane planning.
        # loopBody entries may be either inline node dicts or plain string IDs
        # referencing top-level components. The root workflow must never plan
        # parallel-join / dead-lane compensation for edges whose both endpoints
        # live inside a loop body: those lanes are owned by the body's LoopGroup
        # (see the jiuwen.loop branch in _create_component), otherwise their
        # _parallel_done / _lane_skip markers get registered on the root graph
        # with no body branch to feed them and leak as orphan components.
        _loop_body_ids: set[str] = set()
        # body 组件 id -> 所属 loop 节点 id，用于跨边界错误路由给出精确定位。
        _body_id_to_loop_id: dict[str, str] = {}
        for _ln in components:
            if _ln.get("type") != "jiuwen.loop":
                continue
            _loop_id = _ln.get("id") or ""
            for _b in (_ln.get("configs") or {}).get("loopBody") or []:
                if isinstance(_b, str):
                    _loop_body_ids.add(_b)
                    if _loop_id:
                        _body_id_to_loop_id.setdefault(_b, _loop_id)
                elif isinstance(_b, dict) and _b.get("id"):
                    _loop_body_ids.add(_b["id"])
                    if _loop_id:
                        _body_id_to_loop_id.setdefault(_b["id"], _loop_id)

        def _conn_endpoint_id(endpoint: object) -> str:
            return ((endpoint or {}).get("componentId") or "").strip() if isinstance(
                endpoint, dict
            ) else ""

        # Root scope: drop inter-body connections so the lane machinery below
        # only reasons about the outer workflow. Body-internal fork/joins are
        # planned separately inside LoopGroup.
        root_connections = []
        for _conn in connections:
            _src_in_body = _conn_endpoint_id((_conn.get("source") or {})) in _loop_body_ids
            _dst_in_body = _conn_endpoint_id((_conn.get("target") or {})) in _loop_body_ids
            # Drop connections whose two endpoints both sit inside one loop body.
            if _src_in_body and _dst_in_body:
                continue
            # A @@ error-route whose source lives in a loop body cannot be
            # synthesized on the root workflow: the source node exists only
            # inside the isolated LoopGroup subgraph.
            #   - target 也在同一 body 内：已被上面的「两端皆在 body」过滤交给
            #     LoopGroup 的 error_branch 机制接线；
            #   - target 在 body 之外（跨边界）：LoopGroup 图里不存在该出口节点，
            #     根图里又不存在源节点，没有任何运行时接线语义。旧逻辑在此静默
            #     continue，等于悄悄吞掉用户配置的错误路由（misconfiguration 被
            #     掩盖，线上表现为错误处理“不生效”却无任何提示）。改为编译期
            #     fail-fast 显式报错，让用户改为 body 内目标或先出 loop 再分流。
            if _src_in_body and "@@" in (
                (_conn.get("source") or {}).get("branchId") or ""
            ):
                _cross_src = _conn_endpoint_id(_conn.get("source") or {})
                _cross_dst = _conn_endpoint_id(_conn.get("target") or {})
                _owner_loop_id = _body_id_to_loop_id.get(_cross_src)
                # 指向本循环输出哨兵 {loop_id}_output 的异常边属于循环内出口，
                # 由 LoopGroup 重写为 _loop_exit_{loop_id}，不属跨边界路由。
                if _owner_loop_id and _cross_dst == f"{_owner_loop_id}_output":
                    continue
                _cross_branch_id = (
                    (_conn.get("source") or {}).get("branchId") or ""
                ).strip()
                raise ValueError(
                    "cross-boundary error route is not supported: error branch "
                    f"'{_cross_branch_id}' from loop-body node '{_cross_src}' "
                    f"(loop '{_owner_loop_id or '?'}') targets "
                    f"node '{_cross_dst}' outside the loop body. A '${{node}}@@...' "
                    "error route cannot cross a LoopGroup boundary: route it to a "
                    "node inside the loop body, or move the error handling after "
                    "the loop node."
                )
            root_connections.append(_conn)
        parallel_join_nodes = collect_parallel_join_nodes(root_connections, node_by_id)
        parallel_join_plan = build_parallel_join_plan(root_connections, node_by_id)
        # Cross-branch lane reuse: an outer branch arm may activate only a
        # strict subset of a parallel join's lanes (e.g. nested 判断 whose
        # if/elseIf arms each reuse one lane of an outer default fork). The
        # join's hard AND [done...] barrier would then wait forever for the
        # inactive lanes' done markers -> the join silently never runs. Plan
        # no-op skip nodes appended to those arms that fire the dead lanes'
        # done markers instead.
        dead_lane_skip_plan = build_dead_lane_skip_plan(
            root_connections, parallel_join_plan
        )
        # lane 机制接管的汇聚点不再叠加 wait_for_all：join 由 [done 列表] ->
        # join_target 的列表边 barrier 完成 AND 等待。若叠加 wait_for_all，
        # 入边会再经过 _resolve_barrier_groups 的 CNF 分组，在「判断节点分支
        # 扇出到相同子图」场景下，各 lane-done 从分叉判断的两个条件都可达，
        # 会被误并成一个 OR 组，barrier 退化为「任一到达即触发」→ 汇聚节点
        # 按到达 token 数重复执行。仅当该汇聚点的全部入边都被 lane 覆盖时才
        # 移除，避免未覆盖的直达边从 barrier 组退化为独立触发边。
        # （build_parallel_join_plan 保证同一汇聚点至多注册一个 spec：多 spec
        # 会产生多条列表边 barrier，无 wait_for_all 时按组重复触发，已在 plan
        # 构建时整体回退。）
        _lane_join_targets = {
            spec.join_target for spec in parallel_join_plan.joins.values()
        }
        if _lane_join_targets:
            _rewritten_keys = set(parallel_join_plan.terminal_to_done)
            for _conn in root_connections:
                _src = ((_conn.get("source") or {}).get("componentId") or "").strip()
                _dst = ((_conn.get("target") or {}).get("componentId") or "").strip()
                if not _src or not _dst or _dst not in _lane_join_targets:
                    continue
                if _src.endswith("_input") or _dst.endswith("_output"):
                    continue
                _bid = ((_conn.get("source") or {}).get("branchId") or "").strip() or None
                if (_src, _dst, _bid) not in _rewritten_keys:
                    _lane_join_targets.discard(_dst)
            if _lane_join_targets:
                parallel_join_nodes = parallel_join_nodes - _lane_join_targets

        component_by_id: dict[str, Any] = {}

        # Pre-compute stream source IDs directly from IR data.
        # This local set is the single source of truth for stream-source
        # membership throughout this build; it avoids any cross-request
        # state leakage (the previous class-level _STREAM_SOURCE_IDS was
        # shared across concurrent builds and never reset).
        ir_stream_source_ids: set[str] = set()
        _llm_types = {
            "jiuwen.llm",
            "jiuwen.llm_chain",
            "jiuwen.llmChain",
            "jiuwen.LLMComponent",
        }
        for node in components:
            nid = node.get("id")
            ntype = node.get("type", "")
            cfgs = node.get("configs") or {}
            # G.CTL.03：拆成中间布尔量，避免单 if 条件过多
            llm_stream = ntype in _llm_types and bool(cfgs.get("stream", False))
            api_stream = ntype in IRConverter._STREAMING_API_TYPES and bool(
                cfgs.get("streaming", False)
            )
            if llm_stream or api_stream:
                ir_stream_source_ids.add(nid)

        # Pre-compute stream connection targets from explicit IR connections.
        stream_input_target_ids: set[str] = set()
        for connection in root_connections:
            source = ((connection.get("source") or {}).get("componentId") or "").strip()
            target = ((connection.get("target") or {}).get("componentId") or "").strip()
            branch_id = ((connection.get("source") or {}).get("branchId") or "").strip()
            if not source or not target or branch_id:
                continue
            if parallel_join_plan.rewrite_target(source, target):
                continue
            target_type = node_by_id.get(target, {}).get("type", "")
            is_stream_capable = (
                target_type in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES
            )
            if is_stream_capable and source in ir_stream_source_ids:
                # Aggregate only accepts stream input when ALL its $ref inputs
                # come from stream sources; otherwise use regular INVOKE path.
                if target_type in IRConverter._AGGREGATE_TYPES:
                    continue
                # A message that references only batch values (start userFields /
                # memory defaults) must stay on the regular INVOKE path even when
                # a stream-capable LLM sits upstream. Otherwise its batch $refs
                # get wrapped as stream generators that starve (empty render,
                # default values disappear).
                if (
                    target_type == "jiuwen.message"
                    and not IRConverter._message_schema_has_stream_ref(
                        node_by_id.get(target, {}), ir_stream_source_ids
                    )
                ):
                    continue
                stream_input_target_ids.add(target)

        parallel_stream_done_inputs: dict[str, dict] = {}
        for connection in root_connections:
            source = ((connection.get("source") or {}).get("componentId") or "").strip()
            target = ((connection.get("target") or {}).get("componentId") or "").strip()
            branch_id = ((connection.get("source") or {}).get("branchId") or "").strip()
            if not source or not target or branch_id:
                continue
            done_node = parallel_join_plan.rewrite_target(source, target)
            if not done_node:
                continue
            target_type = node_by_id.get(target, {}).get("type", "")
            is_stream_join_edge = (
                source in ir_stream_source_ids
                and target_type in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES
                and target_type not in IRConverter._AGGREGATE_TYPES
                # Keep in sync with the message guard in stream_input_target_ids
                # collection and _is_stream_connection: a message that references
                # only batch values (start userFields / memory defaults) must not
                # be treated as a streaming join terminal, otherwise its lane-done
                # is wired as TRANSFORM while phase-2 connects a regular edge ->
                # GRAPH_VERTEX_STREAM_CALL_ERROR at runtime.
                and not (
                    target_type == "jiuwen.message"
                    and not IRConverter._message_schema_has_stream_ref(
                        node_by_id.get(target, {}), ir_stream_source_ids
                    )
                )
            )
            if is_stream_join_edge:
                parallel_stream_done_inputs[done_node] = {
                    "userFields": {"stream": "${" + source + "}"}
                }

        # Mixed-lane sentinels: a lane with BOTH a streaming terminal (LLM)
        # and a non-stream terminal (e.g. Code) behind a conditional branch is
        # wired as TRANSFORM (expects stream data from the LLM). When the
        # non-stream branch executes, the LLM never produces -> 112052. Insert
        # a sentinel on each non-stream terminal so the lane-done's CNF OR-group
        # {LLM, sentinel} is satisfied by whichever branch fires.
        lane_sentinels: dict[str, str] = _detect_mixed_lane_sentinels(
            parallel_join_plan, parallel_stream_done_inputs, ir_stream_source_ids
        )

        pending_end_nodes: list[dict] = []
        pending_branch_nodes: list[dict] = []
        for idx, node in enumerate(components):
            node_id = node.get("id")
            is_stream_target = node_id in stream_input_target_ids
            component = await IRConverter._add_component(
                workflow,
                node,
                global_model,
                stream_inputs_schema=_convert_schema(node.get("inputs") or {})
                if is_stream_target
                else None,
                pending_end_nodes=pending_end_nodes,
                pending_branch_nodes=pending_branch_nodes,
                node_by_id=node_by_id,
                ir_connections=connections,
                stream_source_ids=ir_stream_source_ids,
                parallel_join_nodes=parallel_join_nodes,
            )
            if component is not None:
                component_by_id[node.get("id")] = component

        for done_node_id in parallel_join_plan.done_nodes:
            if done_node_id in component_by_id:
                continue
            stream_inputs_schema = parallel_stream_done_inputs.get(done_node_id)
            if stream_inputs_schema:
                lane_done = record_component(_ParallelTransformLaneDoneComponent())
                workflow.add_workflow_comp(
                    done_node_id,
                    lane_done,
                    stream_inputs_schema=stream_inputs_schema,
                    comp_ability=[ComponentAbility.TRANSFORM],
                    wait_for_all=True,
                )
            else:
                lane_done = record_component(_ParallelInvokeLaneDoneComponent())
                workflow.add_workflow_comp(done_node_id, lane_done, inputs_schema={})
            component_by_id[done_node_id] = lane_done

        # Register dead-lane skip markers. Only invoke (non-streaming) lane
        # dones are compensable with a plain batch skip edge; a TRANSFORM
        # lane-done expects stream frames and a batch trigger would raise
        # 112052, so streaming-lane reuse is left untouched (separate problem).
        effective_lane_skips = [
            skip
            for skip in dead_lane_skip_plan.skips
            if skip.done_node not in parallel_stream_done_inputs
        ]
        for skip in effective_lane_skips:
            if skip.skip_node in component_by_id:
                continue
            lane_skip = record_component(_LaneSkipComponent())
            workflow.add_workflow_comp(skip.skip_node, lane_skip, inputs_schema={})
            component_by_id[skip.skip_node] = lane_skip
        _lane_skip_done_edges = {(s.skip_node, s.done_node) for s in effective_lane_skips}

        # Register mixed-lane sentinel components. Each sentinel sits between a
        # non-stream terminal and its lane-done: terminal -> sentinel (batch),
        # sentinel -> lane-done (stream). The sentinel is a STREAM producer so
        # the lane-done's stream_source_groups picks it up and the CNF resolver
        # merges it with the LLM sibling into an OR-group.
        sentinel_done_targets: dict[str, str] = {}
        for terminal_source, sentinel_id in lane_sentinels.items():
            sentinel = record_component(_LaneSentinelComponent())
            workflow.add_workflow_comp(sentinel_id, sentinel, comp_ability=[ComponentAbility.STREAM])
            component_by_id[sentinel_id] = sentinel
            # Resolve this terminal's lane-done (the done_node the terminal
            # originally flows into) so phase-2 can wire sentinel -> done_node.
            for _join in parallel_join_plan.joins.values():
                for _lane in _join.lanes:
                    if any(t == terminal_source for t, _ in _lane.terminals):
                        sentinel_done_targets[sentinel_id] = _lane.done_node
                        break
        end_node_ids = {p["node_id"] for p in pending_end_nodes}
        stream_connection_targets: set[str] = set()
        batch_connection_targets: set[str] = set()
        deferred_connections: list[tuple[str, str, bool]] = []
        branch_connections: list[tuple[str, str, str]] = []
        existing_connections: set[tuple[str, str]] = set()

        # Phase 1: wire branch routes before BranchComponent/IntentDetection join the
        # graph so add_workflow_comp → register_branch_targets sees populated routers.
        for connection in connections:
            source = ((connection.get("source") or {}).get("componentId") or "").strip()
            target = ((connection.get("target") or {}).get("componentId") or "").strip()
            branch_id = ((connection.get("source") or {}).get("branchId") or "").strip()
            if not source or not target:
                continue
            if source.endswith("_input") or target.endswith("_output"):
                continue
            if source in _loop_body_ids and target in _loop_body_ids:
                continue
            if not branch_id or "@@" in branch_id:
                continue
            target = (
                parallel_join_plan.rewrite_target(source, target, branch_id) or target
            )
            # Branch connections (default/non-default) are batch paths
            if target in end_node_ids:
                batch_connection_targets.add(target)
            branch_connections.append((source, target, branch_id))

        # Dead-lane compensation: append each skip node to its outer arm's
        # branch target list. Grouping by (source, branch_id) merges it with the
        # arm's real target into ONE add_branch([...]) call, so the branch
        # router emits both on that arm (a second add_branch with the same
        # condition would be shadowed by the first matching branch).
        for skip in effective_lane_skips:
            branch_connections.append(
                (skip.branch_node, skip.skip_node, skip.branch_id)
            )

        # 先建立异常边索引，后续正常/异常连线才能统一互斥分发。
        # 只遍历 root_connections：inline loopBody 内部的 @@ 错误分支边由 LoopGroup 负责。
        error_branch_groups: dict[str, list[tuple[str, str]]] = {}
        for connection in root_connections:
            _bid = ((connection.get("source") or {}).get("branchId") or "").strip()
            if _bid and "@@" in _bid:
                _src = ((connection.get("source") or {}).get("componentId") or "").strip()
                _tgt = ((connection.get("target") or {}).get("componentId") or "").strip()
                if _src and _tgt and _src not in _loop_body_ids:
                    error_branch_groups.setdefault(_src, []).append((_tgt, _bid))

        routed_error_sources: set[str] = set()
        routed_error_connections: list[tuple[str, str, str]] = []
        for source_id, errors in error_branch_groups.items():
            source_node = node_by_id.get(source_id) or {}
            source_type = source_node.get("type", "")
            if source_type not in {"jiuwen.branch", "jiuwen.intentDetection"}:
                continue
            component = component_by_id.get(source_id)
            if not hasattr(component, "add_branch"):
                raise ValueError(f"router not found for component: {source_id}")
            routed_error_connections.extend(
                (source_id, target, branch_id) for target, branch_id in errors
            )
            routed_error_sources.add(source_id)

        # 正常分支与异常分支合并一次性排序注册（if/elseIf → errorBranch → default），
        # 避免 default 兜底 True 先于 @@ 异常分支注册而永久遮蔽 errorBranch。
        IRConverter._add_branch_connections_with_default_last(
            component_by_id, node_by_id, branch_connections + routed_error_connections
        )
        IRConverter._register_pending_branch_nodes(workflow, pending_branch_nodes)

        # Phase 2: batch/stream edges and non-branch connections
        # 收集带 @@ 异常分支的普通节点的正常批出边（已完成空端点/锚点过滤与并行 lane 改写），
        # 供下方 _ExecutionScopedBranchComponent 统一以 "True" 条件臂互斥分发；
        # 流式出边保持 add_stream_connection 不退化为 batch。
        error_source_normal_batch_targets: dict[str, list[str]] = {}
        for connection in connections:
            source = ((connection.get("source") or {}).get("componentId") or "").strip()
            target = ((connection.get("target") or {}).get("componentId") or "").strip()
            branch_id = ((connection.get("source") or {}).get("branchId") or "").strip()
            if not source or not target:
                continue
            if source.endswith("_input") or target.endswith("_output"):
                continue
            # Skip connections between loop body components — they belong to LoopGroup
            if source in _loop_body_ids and target in _loop_body_ids:
                continue
            if branch_id:
                continue
            is_stream = IRConverter._is_stream_connection(
                components, source, target, ir_stream_source_ids
            )
            _use_error_router = (
                source in error_branch_groups and source not in routed_error_sources
            )
            rewritten_target = parallel_join_plan.rewrite_target(source, target)
            if rewritten_target:
                existing_connections.add((source, target))
                # Mixed-lane sentinel: reroute non-stream terminal -> sentinel
                # -> lane-done. The terminal->sentinel edge is batch (the
                # terminal is non-stream); the sentinel->lane-done edge is
                # stream so the lane-done's stream_source_groups picks up the
                # sentinel and the CNF resolver merges {LLM, sentinel} into an
                # OR-group satisfied by whichever branch fires.
                if source in lane_sentinels:
                    sentinel_id = lane_sentinels[source]
                    if _use_error_router:
                        _batch_targets = error_source_normal_batch_targets.setdefault(
                            source, []
                        )
                        if sentinel_id not in _batch_targets:
                            _batch_targets.append(sentinel_id)
                    elif (source, sentinel_id) not in existing_connections:
                        workflow.add_connection(source, sentinel_id)
                        existing_connections.add((source, sentinel_id))
                    if (sentinel_id, rewritten_target) not in existing_connections:
                        workflow.add_stream_connection(sentinel_id, rewritten_target)
                        existing_connections.add((sentinel_id, rewritten_target))
                    continue
                target = rewritten_target
            existing_connections.add((source, target))
            if is_stream:
                stream_connection_targets.add(target)
            if target in end_node_ids:
                if not is_stream:
                    batch_connection_targets.add(target)
                if _use_error_router and not is_stream:
                    _batch_targets = error_source_normal_batch_targets.setdefault(
                        source, []
                    )
                    if target not in _batch_targets:
                        _batch_targets.append(target)
                else:
                    deferred_connections.append((source, target, is_stream))
            elif _use_error_router and not is_stream:
                # 正常批出边与异常边由下方同一条件路由互斥分发；流式边不退化为 batch。
                _batch_targets = error_source_normal_batch_targets.setdefault(
                    source, []
                )
                if target not in _batch_targets:
                    _batch_targets.append(target)
            elif is_stream:
                workflow.add_stream_connection(source, target)
            else:
                workflow.add_connection(source, target)

        # Dead-lane compensation edges: skip -> the dead lane's done marker.
        # The invoke lane-done triggers on ANY incoming edge (OR), so this
        # satisfies it on the mutually-exclusive arm; genuinely active lanes
        # still satisfy their own done via their real terminal. The join's AND
        # barrier then sees every done exactly once per run.
        for skip_node, done_node in _lane_skip_done_edges:
            workflow.add_connection(skip_node, done_node)
            existing_connections.add((skip_node, done_node))
        for _src_id, _branches in error_branch_groups.items():
            if _src_id in routed_error_sources:
                continue
            _source_node = node_by_id.get(_src_id) or {}
            _source_type = _source_node.get("type", "")
            # 普通节点和 CID 共用节点级异常路由组件，成功/失败互斥。
            _branch_comp = record_component(_ExecutionScopedBranchComponent())
            _branch_node_id = f"{_src_id}_error_branch"
            _outer_targets: dict[str, list[str]] = {}
            for _target, _branch_id in _branches:
                _outer_targets.setdefault(_branch_id, []).append(_target)
            for _branch_id, _targets in _outer_targets.items():
                _branch_comp.add_branch(
                    _resolve_branch_condition(_source_node, _source_type, _branch_id),
                    _targets,
                    branch_id=_branch_id,
                )
            _normal_targets = error_source_normal_batch_targets.get(_src_id, [])
            if _normal_targets:
                _branch_comp.add_branch("True", _normal_targets)
            workflow.add_workflow_comp(
                _branch_node_id,
                _branch_comp,
                inputs_schema={"userFields": {"passthrough": "${" + _src_id + "}"}},
            )
            # Run the routing component so its invoke binds the node session
            # before its conditional edges are dispatched.
            workflow.add_connection(_src_id, _branch_node_id)

        _parallel_join_has_stream_lane: dict[str, bool] = {}
        _parallel_stream_source_to_done: dict[str, str] = {}
        for join_spec in parallel_join_plan.joins.values():
            has_stream_lane = any(
                lane.done_node in parallel_stream_done_inputs
                for lane in join_spec.lanes
            )
            _parallel_join_has_stream_lane[join_spec.join_target] = has_stream_lane
            if join_spec.join_target in end_node_ids:
                batch_connection_targets.add(join_spec.join_target)
                if has_stream_lane:
                    stream_connection_targets.add(join_spec.join_target)
            if has_stream_lane:
                for lane in join_spec.lanes:
                    if lane.done_node in parallel_stream_done_inputs:
                        for terminal_source, _ in lane.terminals:
                            _parallel_stream_source_to_done[terminal_source] = lane.done_node

        # lane 接管汇聚点的 schema 折叠判定提前到 End 注册之前：被折叠的流式
        # 引用源不会再有流式边投递，End 的 schema 切分必须把这些源视作批量源
        # （INVOKE 路径从 io_state 解析），否则字段会滞留在无人消费的
        # streamInputs_schema 中被静默丢弃（引擎只为 add_stream_connection 的
        # 目标建 StreamActor）。此处的 existing_connections 与 phase 2 后等价
        # （deferred 循环仅重复添加已有对），判定结果与下方自动补边循环一致；
        # 折叠对在此记入 existing_connections，补边循环经检查自然跳过。
        # 注意：折叠源只作数据引用折叠（不加直达边、schema 按批量源切分），
        # 绝不并入 [done 列表] barrier 的 AND 等待——引用源常位于条件分支内
        # （如仅 if 分支执行的 LLM），互斥分支触发时该源永不执行，barrier 的
        # 单元素 AND 组永不满足，汇聚点将静默死锁。lane 内引用源的完成由该
        # lane 的 done 蕴含（源在 terminal 上游顺序完成）；互斥分支不执行时
        # 其输出引用由 End/Message 的未执行引用兜底（sanitize / io_state 缺省）。
        all_target_ids: set[str] = set()
        for connection in connections:
            s = ((connection.get("source") or {}).get("componentId") or "").strip()
            t = ((connection.get("target") or {}).get("componentId") or "").strip()
            bid = ((connection.get("source") or {}).get("branchId") or "").strip()
            if s and t and not bid:
                all_target_ids.add(t)

        _stream_lane_end_join_ids = {
            join_target
            for join_target, has_stream_lane in _parallel_join_has_stream_lane.items()
            if has_stream_lane and join_target in end_node_ids
        }
        _lane_folded_stream_sources: dict[str, set[str]] = {}
        for target_id in all_target_ids:
            target_node = node_by_id.get(target_id)
            if not target_node:
                continue
            schema = _convert_schema(target_node.get("inputs") or {})
            schema_source_ids = _extract_source_component_ids(schema, component_by_id)
            has_stream_ref = any(
                sid in ir_stream_source_ids for sid in schema_source_ids
            )
            target_type = target_node.get("type", "")
            lane_fold_eligible = (
                target_id in _lane_join_targets
                and target_id not in _stream_lane_end_join_ids
                and target_type in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES
                and target_type not in IRConverter._AGGREGATE_TYPES
            )
            if not lane_fold_eligible:
                continue
            for source_id in schema_source_ids:
                if source_id == target_id:
                    continue
                if (source_id, target_id) in existing_connections:
                    continue
                if source_id in ir_stream_source_ids or has_stream_ref:
                    # 仅折叠为数据引用：不加直达边（避免独立触发边导致提前/
                    # 重复执行）、流式源按批量源切分 schema；不并入 barrier
                    #（互斥分支下源永不执行会导致 AND 死锁，见上方注释）。
                    if source_id in ir_stream_source_ids:
                        _lane_folded_stream_sources.setdefault(
                            target_id, set()
                        ).add(source_id)
                    existing_connections.add((source_id, target_id))

        for pending in pending_end_nodes:
            node_id = pending["node_id"]
            end = pending["end"]
            inputs_schema = pending["inputs_schema"]
            is_stream_out = pending["is_stream_out"]
            _deferred_node_name = pending.get("node_name")
            # 被折叠进 lane barrier 列表边的流式引用源按批量源切分：这些源没有
            # 流式边投递，字段须留在 inputs_schema 走 io_state 解析，避免滞留在
            # 无人消费的 stream_inputs_schema 中被静默丢弃。
            batch_schema, stream_schema = _split_inputs_schema_by_source(
                inputs_schema,
                ir_stream_source_ids - _lane_folded_stream_sources.get(node_id, set()),
            )
            # Parallel join stream producer is _parallel_done, not the original source;
            # rewrite refs so StreamProcessor can resolve values by producer_id.
            if stream_schema and _parallel_stream_source_to_done:
                stream_schema = _rewrite_stream_schema_refs(
                    stream_schema, _parallel_stream_source_to_done
                )
            # Determine incoming edge types for this End node.
            # batch_schema may contain special refs (_env, _request, query, etc.) and
            # literal values in addition to component refs; all need the INVOKE path.
            has_stream = node_id in stream_connection_targets or stream_schema
            has_batch = node_id in batch_connection_targets or bool(batch_schema)

            if hasattr(end, "set_expect_mix"):
                end.set_expect_mix(has_batch and has_stream)

            # mix 场景把批源引用（如 End 引用 Start 参数，含 #end_ 输出声明）传给
            # End 组件：transform（真流式）路径的 inputs 只含流源字段，批源字段
            # 需由 End 自行从 io_state 解析，否则未赋值字段会从 user_fields 缺失。
            if has_batch and has_stream and hasattr(end, "set_batch_input_refs"):
                _batch_user_fields = (batch_schema or {}).get("userFields") or {}
                if isinstance(_batch_user_fields, dict) and _batch_user_fields:
                    end.set_batch_input_refs(_batch_user_fields)

            set_end_kwargs: dict = {}
            if has_batch and has_stream:
                # Split schema by source type to avoid duplicate keys
                set_end_kwargs["inputs_schema"] = batch_schema if batch_schema else {}
                set_end_kwargs["stream_inputs_schema"] = (
                    stream_schema if stream_schema else {}
                )
            elif has_stream:
                set_end_kwargs["stream_inputs_schema"] = inputs_schema
            else:
                set_end_kwargs["inputs_schema"] = inputs_schema
            if is_stream_out:
                set_end_kwargs["response_mode"] = "streaming"
            if _deferred_node_name is not None and "name" in inspect.signature(workflow.set_end_comp).parameters:
                set_end_kwargs["name"] = _deferred_node_name

            workflow.set_end_comp(node_id, end, **set_end_kwargs)

        for source, target, is_stream in deferred_connections:
            existing_connections.add((source, target))
            if is_stream:
                workflow.add_stream_connection(source, target)
            else:
                workflow.add_connection(source, target)

        # Add missing connections based on schema references.
        # Strategy:
        # - Auto-complete stream edges only when target supports stream input.
        # - Auto-complete batch edges for mix-mode targets (Message/End/Card/...)
        #   when schema references a stream source. Aggregate reads all $ref fields
        #   from io_state (incl. stream LLM via get_stream_output) and must not get
        #   extra batch triggers here. Do NOT auto-add batch edges to pure-batch
        #   nodes like Code — that bypasses intermediate nodes and can schedule them
        #   before the stream producer finishes.
        # 例外：lane 接管（wait_for_all 已移除）的汇聚点不能补直达边——直达边会
        # 绕过 [done 列表] barrier 成为独立触发边，导致汇聚点提前/重复执行。这类
        # 引用源已在上方预计算中折叠（记入 existing_connections：不加直达边、
        # 不进 barrier，仅作数据引用从 io_state 解析），此处经 existing_connections
        # 检查自然跳过。流式 End 汇聚点的分流接线（逐条 stream 边 + set_end_comp
        # 自带 wait_for_all）不受影响。
        # batch 补边对「以流式消费注册」的目标（stream_input_target_ids 中的
        # Message/Card/streamTransform）是一条多余的独立触发边：COLLECT 节点被
        # batch 边 INVOKE 触发而无流数据可收时抛 GRAPH_VERTEX_STREAM_CALL_ERROR
        # （"no stream data in"）。条件分支场景（判断 if 直达 End，default 链上的
        # Message 混合引用 start 字段）尤为明显：互斥分支未执行时目标仍被拉起。
        # 这类目标的批量 $ref 本就不依赖该边取值（StreamProcessor 对未声明源有
        # 超时兜底），跳过补边即可。End（wait_for_all barrier）不受此守卫影响。
        # 目标无入边、纯靠 schema 引用拉入执行流时仍按原逻辑补边。
        _stream_consumer_targets_no_batch_edge = stream_input_target_ids

        for target_id in all_target_ids:
            target_node = node_by_id.get(target_id)
            if not target_node:
                continue
            schema = _convert_schema(target_node.get("inputs") or {})
            schema_source_ids = _extract_source_component_ids(schema, component_by_id)
            # Target participates in mix mode if its schema references any stream source
            has_stream_ref = any(
                sid in ir_stream_source_ids for sid in schema_source_ids
            )
            target_type = target_node.get("type", "")
            stream_capable_target = (
                target_type in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES
                and target_type not in IRConverter._AGGREGATE_TYPES
            )
            for source_id in schema_source_ids:
                if source_id == target_id:
                    continue
                if (source_id, target_id) in existing_connections:
                    continue
                is_stream = source_id in ir_stream_source_ids
                if is_stream and stream_capable_target:
                    workflow.add_stream_connection(source_id, target_id)
                    existing_connections.add((source_id, target_id))
                elif has_stream_ref and stream_capable_target:
                    if target_id in _stream_consumer_targets_no_batch_edge:
                        continue
                    workflow.add_connection(source_id, target_id)
                    existing_connections.add((source_id, target_id))

        for join_spec in parallel_join_plan.joins.values():
            lane_done_nodes = [lane.done_node for lane in join_spec.lanes]
            if len(lane_done_nodes) >= 2:
                has_stream_lane = _parallel_join_has_stream_lane.get(
                    join_spec.join_target, False
                )
                if has_stream_lane and join_spec.join_target in end_node_ids:
                    stream_done_nodes = [
                        n for n in lane_done_nodes
                        if n in parallel_stream_done_inputs
                    ]
                    invoke_done_nodes = [
                        n for n in lane_done_nodes
                        if n not in parallel_stream_done_inputs
                    ]
                    for n in stream_done_nodes:
                        workflow.add_stream_connection(n, join_spec.join_target)
                    if invoke_done_nodes:
                        workflow.add_connection(invoke_done_nodes, join_spec.join_target)
                else:
                    # barrier 仅由 lane-done 组成：汇聚点触发语义不受 schema
                    # 引用源影响（折叠源见上方预计算注释），避免互斥分支下
                    # 永不执行的引用源把 AND barrier 拖死。
                    workflow.add_connection(
                        lane_done_nodes,
                        join_spec.join_target,
                    )

        performance_logger.info(
            f"ir_build_total|{round((_time.perf_counter() - t_total) * 1000)}"
        )
        # 统一为每个组件实例赋值同 workflow 的 node_id 集合，供 End 节点 ref 过滤使用
        # 用 dict（keys 为 node_id）兼容 EndRefInputFilterContext 的 isinstance(dict) 检查
        wf_node_ids = {nid: {} for nid in component_by_id.keys()}
        for comp in component_by_id.values():
            try:
                setattr(comp, "_workflow_node_ids", wf_node_ids)
            except Exception:
                logger.debug(
                    "Failed to attach _workflow_node_ids to component %r",
                    type(comp).__name__,
                    exc_info=True,
                )
        return workflow

    @staticmethod
    async def _try_load_sub_workflow(
            configs: dict,
            parent_global_var_mappings: dict | None = None,
    ) -> Optional[Workflow]:
        reference = configs.get("reference", {})
        child_path = reference.get("path", "")
        if not child_path:
            return None
        try:
            child_ir = await async_ir_load(child_path)
        except Exception as exc:
            raise IRBuildException(f"从缓存或存储读取 IR 文件失败: {child_path}, {exc}") from exc
        # First convert old refs to new format
        converted_child_ir = _convert_global_variable_refs_in_ir(child_ir)
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("param extra: child converted ir: %s", converted_child_ir)
        # Then apply parent's global variable mappings
        if parent_global_var_mappings:
            converted_child_ir = _convert_subworkflow_global_var_refs(
                converted_child_ir, parent_global_var_mappings
            )
        # Return a LazyWorkflow shell — child workflow graph is built lazily
        # on first invoke/stream, i.e. only when the parent actually reaches
        # this SubWorkflow node at runtime.
        return LazyWorkflow(ir_data=converted_child_ir, ir_path=child_path)

    @staticmethod
    async def _create_component(
        node: dict,
        global_model: dict | None,
        *,
        node_by_id: dict[str, dict] | None = None,
        ir_connections: list[dict] | None = None,
    ) -> tuple[Any, str, dict]:
        """纯组件创建，不依赖 Workflow。

        LLMReAct 分支经模块级 ContextVar（_TRACE_IDENTITY）读取业务身份
        （构建期装饰 model，无执行期 Session 可供懒提取）；其余 LLM 组件为
        懒初始化，执行期经 resolve_trace_identity 从 Session 取业务身份。

        返回 (component_instance, node_type, configs)。
        """
        node_id = node.get("id")
        node_name = node.get("name")
        node_type = node.get("type")
        configs = dict(node.get("configs") or {})
        if "name" not in configs and node_name:
            configs["name"] = node_name
        inputs_schema = _convert_schema(node.get("inputs") or {})
        outputs_schema = _convert_schema(node.get("outputs") or {})
        # Add output field references with #end_ prefix only for End component,
        # which uses them to know which fields to include in the response.
        if node_type == "jiuwen.end":
            output_user_fields = outputs_schema.get("userFields", {})
            if isinstance(output_user_fields, dict):
                if "userFields" not in inputs_schema:
                    inputs_schema["userFields"] = {}
                if isinstance(inputs_schema["userFields"], list):
                    for user_field, value in output_user_fields.items():
                        inputs_schema["userFields"].append("#end_" + user_field)
                elif isinstance(inputs_schema["userFields"], dict):
                    for user_field, value in output_user_fields.items():
                        inputs_schema["userFields"]["#end_" + user_field] = value
        if node_type == "jiuwen.start":
            return record_component(Start(configs), Start, configs), node_type, configs

        if node_type == "jiuwen.end":
            return (
                record_component(
                    End(_normalize_end_config(configs)),
                    lambda cfg: End(_normalize_end_config(cfg)),
                    configs,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.message":
            return (
                record_component(Message(configs), Message, configs),
                node_type,
                configs,
            )

        if node_type in {
            "jiuwen.llm",
            "jiuwen.llm_chain",
            "jiuwen.llmChain",
            "jiuwen.LLMComponent",
        }:
            if global_model and "model" not in configs:
                configs["model"] = global_model
            elif "model" not in configs and "modelName" in configs:
                configs["model"] = {
                    "modelName": configs.pop("modelName"),
                    "modelType": configs.pop("modelType", "chat"),
                    "hyperParameters": configs.pop("hyperParameters", {}),
                    "extension": configs.pop("extension", {}),
                }
            return (
                record_component(LLMChain(configs), LLMChain, configs),
                node_type,
                configs,
            )

        if node_type == "jiuwen.questioner":
            return (
                record_component(
                    Questioner(_build_questioner_config(configs)),
                    lambda cfg: Questioner(_build_questioner_config(cfg)),
                    configs,
                ),
                node_type,
                configs,
            )

        if node_type == "EI.qa":
            user_fields_config = configs.get("userFields")
            user_field_inputs = []
            if isinstance(user_fields_config, dict):
                user_field_inputs = user_fields_config.get("inputs") or []
            configs["struct_input_schemas"] = build_struct_input_schemas(
                node.get("inputs") or [],
                user_field_inputs,
                configs.get("struct_input_schemas") or {},
            )
            return record_component(FlowQA(configs), FlowQA, configs), node_type, configs

        if node_type == "EI.ParamOutput":
            return record_component(ParamOutput(configs), ParamOutput, configs), node_type, configs

        if node_type == "jiuwen.code":
            return record_component(FlowCode(configs), FlowCode, configs), node_type, configs

        if node_type == "jiuwen.templateTransform":
            return (
                record_component(FlowTemplateTransform(configs), FlowTemplateTransform, configs),
                node_type,
                configs,
            )

        if node_type == "jiuwen.knowledgeRetrieval":
            return (
                record_component(FlowKnowledgeRetrieval(configs), FlowKnowledgeRetrieval, configs),
                node_type,
                configs,
            )

        if node_type == "jiuwen.intentDetection":
            return (
                record_component(
                    _RoutedIntentDetection(_normalize_intent_detection_config(configs)),
                    lambda cfg: _RoutedIntentDetection(
                        _normalize_intent_detection_config(cfg)
                    ),
                    configs,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.branch":
            return record_component(BranchComponent()), node_type, configs

        if node_type in {"jiuwen.input", "jiuwen.flowInput"}:
            return record_component(FlowInput(configs), FlowInput, configs), node_type, configs

        if node_type in {
            "jiuwen.aggregate",
            "jiuwen.flowAggregate",
            "jiuwen.aggregation",
        }:
            return record_component(Aggregate(configs), Aggregate, configs), node_type, configs

        if node_type in {"jiuwen.card", "jiuwen.flowCard"}:
            return (
                record_component(
                    FlowCard(FlowCardConfig.model_validate(configs)),
                    lambda cfg: FlowCard(FlowCardConfig.model_validate(cfg)),
                    configs,
                ),
                node_type,
                configs,
            )

        if node_type in {"jiuwen.extractor", "jiuwen.infoExtraction"}:
            return record_component(Extractor()), node_type, configs

        if node_type in {"jiuwen.plugin", "jiuwen.api", "jiuwen.flowApi"}:
            call_mode = configs.get("callMode", "api")
            if call_mode == "custom":
                return (
                    record_component(FlowCustomApi(configs), FlowCustomApi, configs),
                    node_type,
                    configs,
                )
            return record_component(FlowApi(configs), FlowApi, configs), node_type, configs

        if node_type in {"jiuwen.mcp", "jiuwen.flowMcp"}:
            return record_component(FlowMcp(configs), FlowMcp, configs), node_type, configs

        if node_type in {"jiuwen.agent", "jiuwen.flowAgent"}:
            return (
                record_component(
                    FlowAgent(FlowAgentConfig.model_validate(configs)),
                    lambda cfg: FlowAgent(FlowAgentConfig.model_validate(cfg)),
                    configs,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.LLMReAct":
            _identity = _TRACE_IDENTITY.get()
            component = await _convert_llm_react_node(configs, node_id, identity=_identity)
            return (
                attach_clone_factory(component, component.template_clone_factory()),
                node_type,
                configs,
            )

        if node_type in {"jiuwen.subWorkflow", "jiuwen.workflowComposite"}:
            _sub_configs = {**configs, "node_id": node_id}
            return (
                record_component(
                    SubWorkflow({**configs, "node_id": node_id}),
                    lambda cfg: SubWorkflow(copy_recipe_value(cfg)),
                    _sub_configs,
                ),
                node_type,
                configs,
            )

        if node_type == "EI.ComplexIntentDetection":
            return (
                record_component(
                    ComplexIntentDetection(
                        configs, node_id=node_id, node_name=configs.get("name", "")
                    ),
                    lambda cfg, nid, nname: ComplexIntentDetection(
                        cfg, node_id=nid, node_name=nname
                    ),
                    configs,
                    node_id,
                    configs.get("name", ""),
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.loop":
            loop_group = LoopGroup()
            # 循环体 checkpoint scope 使用 LoopGroup card.id；派生自父工作流 + 节点
            # 的稳定 id，保证中断恢复跨请求命中同一 checkpoint ns（不能留随机 uuid）。
            _loop_identity = _TRACE_IDENTITY.get() or {}
            _loop_scope = _loop_identity.get("workflow_id") or "workflow"
            if node_id:
                try:
                    loop_group.config().card.id = f"{_loop_scope}:{node_id}"
                except Exception:  # noqa: BLE001 - 测试桩或引擎结构差异保留默认 id
                    logger.debug("failed to set stable loop group card id", exc_info=True)
            loop_body = configs.get("loopBody") or []

            # Resolve string IDs to full node objects
            if loop_body and isinstance(loop_body[0], str):
                loop_body = [
                    node_by_id[bid] for bid in loop_body if bid in (node_by_id or {})
                ]
            loop_body_by_id = {n.get("id"): n for n in loop_body if n.get("id")}
            loop_body_ids = set(loop_body_by_id)
            loop_body_connections = configs.get("connections") or []

            # Defer branch/intentDetection registration until loop body branch routes
            # are wired, so add_workflow_comp → register_branch_targets sees full routers.
            pending_loop_branch_nodes: list[dict] = []

            # Collect body-internal raw connections (configs + root-level IR) up
            # front, BEFORE registering body components, so the parallel fallback
            # wait_for_all set is known at registration time. The lane machinery
            # fully replaces the AND wait only for fully-covered joins; every other
            # join keeps wait_for_all (the root workflow path subtracts the managed
            # set the same way). Previously the loop-body fallback never passed any
            # parallel_join_nodes, so a fallback join had no wait_for_all at all and
            # could fire early / repeatedly.
            loop_body_raw_connections = IRConverter._collect_loop_body_raw_connections(
                configs.get("connections") or [],
                ir_connections,
                loop_body_ids,
            )
            body_parallel_join_nodes = collect_parallel_join_nodes(
                loop_body_raw_connections, loop_body_by_id
            )
            if body_parallel_join_nodes:
                _body_plan = build_parallel_join_plan(
                    loop_body_raw_connections, loop_body_by_id
                )
                if _body_plan.joins:
                    _body_managed = set()
                    for spec in IRConverter._select_managed_loop_body_join_specs(
                        _body_plan,
                        loop_body_raw_connections,
                        loop_body_by_id,
                    ):
                        _body_managed.add(spec.join_target)
                    body_parallel_join_nodes = (
                        body_parallel_join_nodes - _body_managed
                    )

            # Add loop body components
            loop_component_by_id = {}
            for body_node in loop_body:
                body_comp = await IRConverter._add_component(
                    loop_group,
                    body_node,
                    global_model,
                    pending_branch_nodes=pending_loop_branch_nodes,
                    node_by_id=node_by_id,
                    ir_connections=ir_connections,
                    parallel_join_nodes=body_parallel_join_nodes,
                )
                if body_comp is not None:
                    loop_component_by_id[body_node.get("id")] = body_comp

            # 顶层与 configs.connections 是同一 IR 的两种存放位置；先按三元组
            # 去重合并，再统一分类，避免 @@ 边只在一种来源下生效。
            _connection_keys: set[tuple[str, str, str]] = set()
            loop_connections: list[tuple[str, str, str]] = []
            for conn in list(ir_connections or []) + list(loop_body_connections):
                src = ((conn.get("source") or {}).get("componentId") or "").strip()
                tgt = ((conn.get("target") or {}).get("componentId") or "").strip()
                bid = ((conn.get("source") or {}).get("branchId") or "").strip()
                key = (src, tgt, bid)
                if not src or not tgt or key in _connection_keys:
                    continue
                _connection_keys.add(key)
                if src not in loop_body_ids and src != f"{node_id}_input":
                    continue
                loop_connections.append((src, tgt, bid))

            loop_branch_connections: list[tuple[str, str, str]] = []
            loop_regular_connections: list[tuple[str, str]] = []
            loop_error_branches: dict[str, list[tuple[str, str]]] = {}
            loop_exit_node_id = f"_loop_exit_{node_id}"
            _need_loop_exit_node = False
            for src, tgt, bid in loop_connections:
                if src == f"{node_id}_input":
                    continue
                if tgt == f"{node_id}_output":
                    tgt = loop_exit_node_id
                    _need_loop_exit_node = True
                elif tgt not in loop_body_ids:
                    continue
                if bid:
                    if "@@" in bid:
                        loop_error_branches.setdefault(src, []).append((tgt, bid))
                    else:
                        loop_branch_connections.append((src, tgt, bid))
                else:
                    loop_regular_connections.append((src, tgt))

            # Plan & wire the body's own parallel fork/join lanes INSIDE the
            # LoopGroup before grouping branch targets into lists.
            (
                loop_branch_connections,
                loop_regular_connections,
            ) = IRConverter._wire_loop_body_parallel_lanes(
                loop_group,
                loop_body_raw_connections,
                loop_body_by_id,
                loop_component_by_id,
                loop_branch_connections,
                loop_regular_connections,
            )

            # 同一分支 ID 的目标必须聚合成一个路由项，一次分发全部目标。
            _grouped_branches: dict[tuple[str, str], list[str]] = {}
            for src, tgt, bid in loop_branch_connections:
                if tgt not in _grouped_branches.setdefault((src, bid), []):
                    _grouped_branches[(src, bid)].append(tgt)
            loop_branch_connections = [
                (src, targets, bid) for (src, bid), targets in _grouped_branches.items()
            ]

            # 出口组件在末端集合确定前注册；轮末判断统一在下方完成。
            if _need_loop_exit_node:
                loop_group.add_workflow_comp(
                    loop_exit_node_id, record_component(_LoopPassThroughComponent())
                )

            # 已有条件路由的节点（branch / intentDetection / CID）在延迟注册前
            # 将异常分支挂到同一路由器上，使 register_branch_targets 看到完整路由。
            routed_loop_error_sources: set[str] = set()
            for src, branches in loop_error_branches.items():
                component = loop_component_by_id.get(src)
                if component is None:
                    continue
                if loop_body_by_id.get(src, {}).get("type") in {
                    "jiuwen.branch", "jiuwen.intentDetection",
                    "EI.ComplexIntentDetection", "EI.complexIntentDetection",
                } and hasattr(component, "add_branch"):
                    _grouped_intent_errors: dict[str, list[str]] = {}
                    for target, branch_id in branches:
                        _grouped_intent_errors.setdefault(branch_id, []).append(target)
                    for branch_id, targets in _grouped_intent_errors.items():
                        component.add_branch(
                            _resolve_branch_condition(
                                loop_body_by_id[src], loop_body_by_id[src].get("type"), branch_id
                            ),
                            targets,
                            branch_id=branch_id,
                        )
                    routed_loop_error_sources.add(src)

            IRConverter._add_branch_connections_with_default_last(
                loop_component_by_id,
                loop_body_by_id,
                loop_branch_connections,
            )
            IRConverter._register_pending_branch_nodes(
                loop_group, pending_loop_branch_nodes
            )

            # 普通节点的合成异常路由放在 pending branch nodes 注册之后：
            # 异常分支目标本身可能是延迟注册的 jiuwen.branch 组件，确保所有端点已入图；
            # 成功时走原有正常出边，失败恢复后仅 result='1' 命中异常边。
            for src, branches in loop_error_branches.items():
                if src in routed_loop_error_sources:
                    continue
                if loop_component_by_id.get(src) is None:
                    continue
                normal_targets = [
                    target for source, target in loop_regular_connections if source == src
                ]
                for source, targets, branch_id in loop_branch_connections:
                    if source == src and "@@" not in branch_id:
                        if isinstance(targets, list):
                            normal_targets.extend(targets)
                        else:
                            normal_targets.append(targets)
                error_component = record_component(_ExecutionScopedBranchComponent())
                _grouped_error_targets: dict[str, list[str]] = {}
                for target, branch_id in branches:
                    _grouped_error_targets.setdefault(branch_id, []).append(target)
                for branch_id, targets in _grouped_error_targets.items():
                    error_component.add_branch(
                        _resolve_branch_condition(
                            loop_body_by_id[src], loop_body_by_id[src].get("type"), branch_id
                        ),
                        targets,
                        branch_id=branch_id,
                    )
                if normal_targets:
                    error_component.add_branch("True", normal_targets)
                error_node_id = f"{src}_error_branch"
                loop_group.add_workflow_comp(error_node_id, error_component)
                loop_group.add_connection(src, error_node_id)

            for src, tgt in loop_regular_connections:
                if src not in loop_error_branches:
                    loop_group.add_connection(src, tgt)

            # Auto-determine start/end nodes
            start_nodes = [
                n.get("id") for n in loop_body if n.get("type") == "jiuwen.start"
            ]
            end_nodes = [
                n.get("id") for n in loop_body if n.get("type") == "jiuwen.end"
            ]

            # 入口、出口与分支使用同一份合并去重后的连线。
            for src, tgt, bid in loop_connections:
                if src == f"{node_id}_input" and tgt in loop_body_by_id:
                    if tgt not in start_nodes:
                        start_nodes.append(tgt)
                if tgt == f"{node_id}_output" and src in loop_body_by_id and not bid:
                    if src not in end_nodes:
                        end_nodes.append(src)
            # Fall back to body order only when the IR declares no terminal.
            if not start_nodes and loop_body:
                start_nodes = [loop_body[0].get("id")]
            if _need_loop_exit_node:
                end_nodes.append(loop_exit_node_id)
            elif not end_nodes and loop_body:
                end_nodes = [loop_body[-1].get("id")]
            # Handle break condition: use BranchComponent + LoopBreakComponent (official pattern).
            #
            # Reference: test_workflow_with_loop_component_always_true test case.
            # Like test_workflow_with_loop_component_break, the branch and break components
            # are placed AFTER the original end_nodes (not replacing them). The end_nodes
            # remain unchanged — the break flag is set in the same PregelGraph superstep
            # and checked at the next iteration's condition node.
            #
            # Structure: original_end_node (end) → branch → break_comp
            #                                          └→ pass_through
            #
            # - branch evaluates break_expr via ExpressionCondition (BranchRouter built-in)
            # - True → LoopBreakComponent (sets broken flag, checked next iteration)
            # - False (catch-all via lambda: True) → pass_through (no-op)
            # - Body components run under SubWorkflowSession (parent_id=''), so external
            #   references like ${node_start.systemFields.query} can be resolved.
            break_expr = configs.get("breakCondition", "").strip()
            if break_expr:
                break_expr = _convert_start_memory_refs_in_string(break_expr)
                branch_id = f"_break_branch_{node_id}"
                break_comp_id = f"_break_{node_id}"
                pass_through_id = f"_loop_end_{node_id}"

                # Use standard BranchComponent with two branches:
                # 1. break_expr → LoopBreakComponent (break)
                # 2. lambda: True → pass_through (continue, always matches as fallback)
                branch_comp = record_component(BranchComponent())
                branch_comp.add_branch(break_expr, [break_comp_id])
                branch_comp.add_branch(lambda: True, [pass_through_id])

                loop_group.add_workflow_comp(branch_id, branch_comp)
                loop_group.add_workflow_comp(
                    break_comp_id, record_component(LoopBreakComponent())
                )
                loop_group.add_workflow_comp(
                    pass_through_id, record_component(_LoopPassThroughComponent())
                )

                # 所有末端先汇合到本轮唯一轮末入口；退出条件只从该入口触发。
                round_end_id = f"_round_end_{node_id}"
                loop_group.add_workflow_comp(
                    round_end_id,
                    record_component(_LoopPassThroughComponent()),
                    wait_for_all=True,
                )
                for end_id in end_nodes or []:
                    loop_group.add_connection(end_id, round_end_id)
                loop_group.add_connection(round_end_id, branch_id)

            if start_nodes:
                loop_group.start_nodes(start_nodes)
            if end_nodes:
                loop_group.end_nodes(end_nodes)

            # Build output_schema as dict for OutputCallback to properly aggregate results
            # OutputCallback.end_round calls get_inputs which resolves ref paths via IO state
            raw_output = node.get("outputs") or {}
            output_schema = _convert_schema(raw_output)

            try:
                loop_comp = LoopComponent(
                    loop_group,
                    output_schema=output_schema or None,
                )
            except OpenjiuwenValidationError as exc:
                raise ValueError(
                    f"unsupported workflow component type for openjiuwen workflow: {node_type}"
                ) from exc
            return loop_comp, node_type, configs

        if node_type == "jiuwen.setVariable":
            variable_mapping = {}
            operator_mapping = {}

            # 兼容新格式：settings
            settings = configs.get("settings") or []  # noqa: redefined-outer-name
            if settings:
                for item in settings:
                    left_val = item.get("left", {}).get("value", "")
                    right_val = item.get("right", {}).get("value", "")
                    operator = item.get("right", {}).get("operator", "")
                    if left_val:
                        variable_mapping[left_val] = right_val
                        if operator:
                            operator_mapping[left_val] = operator
            else:
                # 旧格式：variableMapping / variable_mapping
                for k, v in (
                    configs.get("variableMapping")
                    or configs.get("variable_mapping")
                    or {}
                ).items():
                    variable_mapping[_convert_reference_value(k)] = (
                        _convert_reference_value(v)
                    )
            return (
                record_component(
                    LoopSetVariable(variable_mapping, operator_mapping),
                    LoopSetVariable,
                    variable_mapping,
                    operator_mapping,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.exception":
            return (
                record_component(
                    ExceptionInfo(
                        node_id=node_id,
                        node_name=configs.get("name") or node_id,
                        node_type=node_type,
                    ),
                    ExceptionInfo,
                    node_id=node_id,
                    node_name=configs.get("name") or node_id,
                    node_type=node_type,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.streamTransform":
            metadata = WorkflowMetadata(
                node_id=node_id,
                node_type=node_type,
                node_name=configs.get("name") or node_id,
            )
            return (
                record_component(
                    FlowStreamTransform(configs, metadata),
                    FlowStreamTransform,
                    configs,
                    metadata,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.sql":
            return record_component(FlowSql(configs), FlowSql, configs), node_type, configs

        if node_type == "EI.http":
            from openjiuwen.core.workflow.components.tool.http import (
                HttpComponentConfig,
                HttpRequestParamConfig,
                HttpRequestBodyConfig,
                HttpContentType,
            )
            from jiuwen.extension.workflow_node.http_observed import HttpObservedComponent

            url = configs.get("url", "")
            method = (configs.get("method") or "GET").upper()
            request_type = configs.get("requestType") or configs.get("request_type") or "NONE"
            request_body = configs.get("requestBody") or configs.get("request_body") or ""
            # G3：组件用 ast.literal_eval 解析 body 模板，JSON 小写 true/false/null
            # 非合法 Python 字面量 → 解析失败 → 整个 body 静默不发（status 仍 200）。
            # 发送前经 json.dumps 还原，故预处理成 Python 字面量不改变线上语义。
            request_body = _pythonize_json_literals(request_body)

            body_config = None
            if request_type.upper() == "JSON" and request_body:
                body_config = HttpRequestBodyConfig(
                    content_type=HttpContentType.JSON,
                    json_data=request_body,
                )

            http_params = HttpRequestParamConfig(
                url=url,
                method=method,
                body=body_config,
            )
            http_config = HttpComponentConfig(request_params=http_params)
            return (
                record_component(
                    HttpObservedComponent(http_config),
                    HttpObservedComponent,
                    http_config,
                ),
                node_type,
                configs,
            )

        if node_type == "jiuwen.remoteAgent":
            from jiuwen.extension.workflow_node.flow_remote_agent import FlowRemoteAgent
            # 传入 metadata 以便按 node_id 隔离 contextId 存储键，避免多个远程智能体节点串用会话上下文
            metadata = WorkflowMetadata(
                node_id=node_id,
                node_type=node_type,
                node_name=configs.get("name") or node_id,
            )
            return (
                record_component(
                    FlowRemoteAgent(configs, metadata=metadata),
                    FlowRemoteAgent,
                    configs,
                    metadata=metadata,
                ),
                node_type,
                configs,
            )

        raise ValueError(
            f"unsupported workflow component type for openjiuwen workflow: {node_type}"
        )

    @staticmethod
    async def _add_component(
        workflow: Workflow,
        node: dict,
        global_model: dict | None,
        stream_inputs_schema: dict | None = None,
        *,
        pending_end_nodes: list[dict] | None = None,
        pending_branch_nodes: list[dict] | None = None,
        node_by_id: dict[str, dict] | None = None,
        ir_connections: list[dict] | None = None,
        stream_source_ids: set[str] | None = None,
        parallel_join_nodes: frozenset[str] | None = None,
    ) -> Any:
        """将组件注册到 Workflow。内部调用 _create_component 创建组件实例。"""

        node_id = node.get("id")
        node_type = node.get("type")

        inputs_schema = _convert_schema(node.get("inputs") or {})
        outputs_schema = _convert_schema(node.get("outputs") or {})

        exception_config = _parse_exception_config(node)
        if exception_config and node_type not in _NO_EXCEPTION_TYPES:
            _timeout = exception_config.timeout
            _max_retries = exception_config.retry_times
            if _max_retries > 0 and node_type in _NO_RETRY_TYPES:
                logger.warning(f"{node_type}_{node_id} not support retry")
                _max_retries = 0
        else:
            _timeout = -1.0
            _max_retries = 0
            exception_config = None
        # MCP 节点：Vertex 层 asyncio.wait_for 直接用 node_config.timeout，
        # 需在此处与 MCP_TIME_OUT_SECONDS 取小，使兜底上限在编排层生效。
        if node_type in {"jiuwen.mcp", "jiuwen.flowMcp"} and _timeout > 0:
            from jiuwen.orchestration.flow.mcp_timeout import parse_mcp_time_out_seconds

            _timeout = min(_timeout, parse_mcp_time_out_seconds())
        _comp_reg: dict[str, Any] = {
            "timeout": _timeout,
            "max_retries": _max_retries,
            "exception_config": exception_config,
            "node_name": node.get("name"),
        }
        if parallel_join_nodes and node_id in parallel_join_nodes:
            _comp_reg["wait_for_all"] = True
        # Add output field references with #end_ prefix only for End component,
        # which uses them to know which fields to include in the response.
        if node_type == "jiuwen.end":
            output_user_fields = outputs_schema.get("userFields", {})
            if isinstance(output_user_fields, dict):
                if "userFields" not in inputs_schema:
                    inputs_schema["userFields"] = {}
                if isinstance(inputs_schema["userFields"], list):
                    for user_field, value in output_user_fields.items():
                        inputs_schema["userFields"].append("#end_" + user_field)
                elif isinstance(inputs_schema["userFields"], dict):
                    for user_field, value in output_user_fields.items():
                        inputs_schema["userFields"]["#end_" + user_field] = value

        # subWorkflow 加载子工作流
        if node_type in {"jiuwen.subWorkflow", "jiuwen.workflowComposite"}:
            configs = dict(node.get("configs") or {})
            # Extract global var mappings from input_schema
            # Format: {"userFields": {"child_key": "${global.parent_var}"}}
            # Maps child key to parent global variable name
            inputs_schema = _convert_schema(node.get("inputs") or {})
            global_var_mappings = _extract_global_var_mappings_from_schema(inputs_schema)
            child_workflow = await IRConverter._try_load_sub_workflow(
                configs, parent_global_var_mappings=global_var_mappings
            )
            sub_configs = {**configs, "node_id": node_id}

            def _freeze_sub_factory(cfg=sub_configs, child=child_workflow):
                frozen_cfg = freeze_recipe_value(cfg)
                return lambda: SubWorkflow(
                    copy_recipe_value(frozen_cfg), sub_workflow=child
                )

            component = attach_clone_factory(
                SubWorkflow(
                    sub_configs,
                    sub_workflow=child_workflow,
                ),
                # 子 LazyWorkflow 壳共享但本身无状态：每次 stream/invoke 都从模板
                # 实例化全新子图（子壳未物化模板前同样不共享已建 Workflow）。
                # 配置深拷贝推迟到模板提取阶段，避免试运行等不走缓存路径的构建开销。
                lambda cfg=sub_configs, child=child_workflow: SubWorkflow(
                    copy_recipe_value(cfg), sub_workflow=child
                ),
                freeze=_freeze_sub_factory,
            )
            _add_workflow_comp_with_exception(
                workflow,
                node_id,
                component,
                inputs_schema=inputs_schema,
                **_comp_reg,
            )
            _attach_node_def(component, node, configs)
            return component

        # ComplexIntentDetection 组件
        if node_type in {"EI.ComplexIntentDetection", "EI.complexIntentDetection"}:
            configs = dict(node.get("configs") or {})
            component = record_component(
                ComplexIntentDetection(
                    configs,
                    node_id=node_id,
                    node_name=configs.get("name", ""),
                ),
                lambda cfg, nid, nname: ComplexIntentDetection(
                    cfg, node_id=nid, node_name=nname
                ),
                configs,
                node_id,
                configs.get("name", ""),
            )
            _add_workflow_comp_with_exception(
                workflow,
                node_id,
                component,
                inputs_schema=inputs_schema,
                **_comp_reg,
            )
            _attach_node_def(component, node, configs)
            return component

        # card.id 即业务 workflowId（跨执行稳定）：react 子 llm span 的
        # 业务归因来源；懒初始化组件无需（执行期从 Session 提取）。
        # 走 ContextVar 传递而非新增 _create_component 形参（签名兼容，
        # 见 _TRACE_IDENTITY 注释）。LoopGroup 等非业务容器取不到 card 身份
        # （_workflow_trace_identity 返回 None）：此时不覆盖、继承外层已置的
        # 业务身份——循环体组件同属外层工作流，set(None) 会把体内 react 的
        # 归因清空。
        _node_identity = _workflow_trace_identity(workflow)
        _identity_token = _TRACE_IDENTITY.set(_node_identity) if _node_identity is not None else None
        try:
            component, resolved_type, configs = await IRConverter._create_component(
                node,
                global_model,
                node_by_id=node_by_id,
                ir_connections=ir_connections,
            )
        finally:
            if _identity_token is not None:
                _TRACE_IDENTITY.reset(_identity_token)
        _attach_node_def(component, node, configs)

        if resolved_type == "EI.http":
            # G1/G2/G4：组件读 inputs['query_parameters']（IR 给的是 query）、
            # {{}} 替换只查顶层 inputs（IR 把用户字段挂在 userFields 键下）、
            # 鉴权 configs.auth 无人消费（组件自带 auth 通道未实现 query 域）。
            # 在注册前重排 inputs 货架一次补齐三者。
            inputs_schema = _remap_http_inputs_schema(inputs_schema, configs)

        if resolved_type == "jiuwen.start":
            _start_kwargs = dict(inputs_schema=_build_start_inputs_schema(node))
            if "name" in inspect.signature(workflow.set_start_comp).parameters:
                _start_kwargs["name"] = node.get("name")
            workflow.set_start_comp(node_id, component, **_start_kwargs)
            return component

        if resolved_type in {"jiuwen.branch", "jiuwen.intentDetection"}:
            if pending_branch_nodes is not None:
                pending_branch_nodes.append(
                    {
                        "node_id": node_id,
                        "component": component,
                        "inputs_schema": inputs_schema,
                        "timeout": _timeout,
                        "max_retries": _max_retries,
                        "exception_config": exception_config,
                        "node_name": node.get("name"),
                    }
                )
                return component

        if resolved_type == "jiuwen.end":
            ref = inputs_schema.get("userFields", {})
            for _v in ref.values():
                if (
                    isinstance(_v, str)
                    and _v.startswith("${")
                    and ".__stream_metadata__" not in _v
                ):
                    _upstream_id = _v.split(".")[0][2:]
                    if _upstream_id:
                        _upstream_type = (
                            (node_by_id or {}).get(_upstream_id, {}).get("type", "")
                        )
                        if _upstream_type in {
                            "jiuwen.plugin",
                            "jiuwen.api",
                            "jiuwen.flowApi",
                        }:
                            inputs_schema["userFields"]["__stream_metadata__"] = (
                                "${" + _upstream_id + ".__stream_metadata__}"
                            )
                            break
            if pending_end_nodes is not None:
                pending_end_nodes.append(
                    {
                        "node_id": node_id,
                        "end": component,
                        "inputs_schema": inputs_schema,
                        "is_stream_out": bool(configs.get("isStreamOut")),
                        "node_name": node.get("name"),
                    }
                )
            elif bool(configs.get("isStreamOut")):
                _end_kwargs = dict(stream_inputs_schema=inputs_schema, response_mode="streaming")
                if "name" in inspect.signature(workflow.set_end_comp).parameters:
                    _end_kwargs["name"] = node.get("name")
                workflow.set_end_comp(node_id, component, **_end_kwargs)
            else:
                _end_kwargs = dict(inputs_schema=inputs_schema)
                if "name" in inspect.signature(workflow.set_end_comp).parameters:
                    _end_kwargs["name"] = node.get("name")
                workflow.set_end_comp(node_id, component, **_end_kwargs)
            return component

        if resolved_type in {"jiuwen.message", "jiuwen.card", "jiuwen.flowCard"}:
            if stream_inputs_schema is not None:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    stream_inputs_schema=stream_inputs_schema,
                    **_comp_reg,
                )
            else:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    **_comp_reg,
                )
            return component

        if resolved_type in {
            "jiuwen.aggregate",
            "jiuwen.flowAggregate",
            "jiuwen.aggregation",
        }:
            agg_inputs_schema = _aggregate_inputs_schema(inputs_schema)
            if stream_inputs_schema is not None:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    stream_inputs_schema=_aggregate_inputs_schema(stream_inputs_schema),
                    **_comp_reg,
                )
            else:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=agg_inputs_schema,
                    **_comp_reg,
                )
            return component

        if resolved_type == "jiuwen.streamTransform":
            if stream_inputs_schema is not None:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    stream_inputs_schema=stream_inputs_schema,
                    **_comp_reg,
                )
            else:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    **_comp_reg,
                )
            return component

        if resolved_type == "jiuwen.loop":
            loop_type_ir = configs.get("loopType", "")
            loop_type = _LOOP_TYPE_MAP.get(loop_type_ir, loop_type_ir)
            loop_inputs = {"loop_type": loop_type}
            node_inputs = node.get("inputs") or {}
            if "numLoopVar" in node_inputs:
                loop_inputs["loop_number"] = node_inputs["numLoopVar"]
            if "arrLoopVar" in node_inputs:
                loop_inputs["loop_array"] = {"arrLoopVar.item": node_inputs["arrLoopVar"]}
            if "intermediateLoopVar" in node_inputs:
                loop_inputs["intermediate_var"] = {"intermediateLoopVar": node_inputs["intermediateLoopVar"]}
            # 直接以 dict 作为 inputs_schema，交由 core 的标准 get_inputs 解析。
            # 标准路径走 io_state.get_by_prefix(schema, parent_id)，会按 parent_id
            # 深入到当前（子）工作流作用域后再解析 ${...} 引用。原先用自定义
            # callable transformer + get_by_schema(..., is_root=True) 从绝对根解析，
            # 在子工作流上下文中会绕过 parent_id 作用域，导致循环无法解析到同级
            # 子节点输出（如代码节点产出的数组），arrLoopVar 落地为字面量字符串而报错。
            _add_workflow_comp_with_exception(
                workflow,
                node_id,
                component,
                inputs_schema=loop_inputs,
                **_comp_reg,
            )
            return component

        if resolved_type in {
            "jiuwen.llm",
            "jiuwen.llm_chain",
            "jiuwen.llmChain",
            "jiuwen.LLMComponent",
        }:
            if configs.get("responseFormat", {}).get("type", "text") == "json":
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    **_comp_reg,
                )
            elif bool(configs.get("stream", False)):
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    comp_ability=[ComponentAbility.STREAM],
                    **_comp_reg,
                )
            else:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    **_comp_reg,
                )
            return component

        if resolved_type in IRConverter._STREAMING_API_TYPES:
            if bool(configs.get("streaming", False)):
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    comp_ability=[ComponentAbility.STREAM],
                    **_comp_reg,
                )
            else:
                _add_workflow_comp_with_exception(
                    workflow,
                    node_id,
                    component,
                    inputs_schema=inputs_schema,
                    **_comp_reg,
                )
            return component

        _add_workflow_comp_with_exception(
            workflow,
            node_id,
            component,
            inputs_schema=inputs_schema,
            **_comp_reg,
        )
        return component

    @staticmethod
    def _is_default_branch_id(branch_id: str) -> bool:
        return branch_id.endswith("default")

    @staticmethod
    def _is_error_branch_id(branch_id: str, source: str = "") -> bool:
        if "@@" in branch_id:
            suffix = branch_id.split("@@", 1)[1]
            idx = suffix.split("_")[1] if "_" in suffix else "0"
            return idx == "1"

        normalized_suffix = branch_id
        prefix = f"{source}-"
        if source and branch_id.startswith(prefix):
            normalized_suffix = branch_id[len(prefix) :]
        return (
            normalized_suffix == "errorBranch"
            or branch_id.endswith("-errorBranch")
            or branch_id.endswith("errorBranch")
        )

    @staticmethod
    def _branch_connection_sort_key(
        source: str, branch_id: str, node_by_id: dict[str, dict]
    ) -> int:
        """Order if/elseIf branches using IR configs."""
        source_node = node_by_id.get(source) or {}
        branches = (source_node.get("configs") or {}).get("branches") or []
        normalized_suffix = branch_id
        prefix = f"{source}-"
        if branch_id.startswith(prefix):
            normalized_suffix = branch_id[len(prefix) :]

        for idx, branch in enumerate(branches):
            if not isinstance(branch, dict):
                continue
            current_id = str(branch.get("id") or "")
            if current_id in (branch_id, normalized_suffix):
                return idx

        if branch_id.endswith("-if") or normalized_suffix == "if":
            return 0
        match = re.search(r"-elseIf-(\d+)$", branch_id)
        if match:
            return int(match.group(1))
        return len(branches)

    @staticmethod
    def _branch_registration_sort_key(
        source: str, branch_id: str, node_by_id: dict[str, dict]
    ) -> tuple[int, int]:
        """Order branches as if, elseIf-1..N, errorBranch, default."""
        if IRConverter._is_default_branch_id(branch_id):
            return (2, 0)
        if IRConverter._is_error_branch_id(branch_id, source):
            return (1, 0)
        return (
            0,
            IRConverter._branch_connection_sort_key(source, branch_id, node_by_id),
        )

    @staticmethod
    def _loop_body_stream_source_ids(
        loop_body_by_id: dict[str, dict],
    ) -> set[str]:
        """Mirror the root streaming-producer detection, scoped to a loop body."""
        llm_types = {
            "jiuwen.llm",
            "jiuwen.llm_chain",
            "jiuwen.llmChain",
            "jiuwen.LLMComponent",
        }
        stream_ids: set[str] = set()
        for nid, node in loop_body_by_id.items():
            ntype = node.get("type", "")
            cfgs = node.get("configs") or {}
            llm_stream = ntype in llm_types and bool(cfgs.get("stream", False))
            api_stream = ntype in getattr(
                IRConverter, "_STREAMING_API_TYPES", set()
            ) and bool(cfgs.get("streaming", False))
            if llm_stream or api_stream:
                stream_ids.add(nid)
        return stream_ids

    @staticmethod
    def _collect_loop_body_raw_connections(
        body_config_connections: list[dict] | None,
        ir_connections: list[dict] | None,
        loop_body_ids: set[str],
    ) -> list[dict]:
        """汇总 loop body 内部连接（configs.connections + 根级 IR 连接），去重。

        仅保留两端都是 body 组件的连接；虚拟 ``{node}_input`` / ``{node}_output``
        锚点不是 body 组件，天然被两端过滤排除。抽成 helper 是为了在 body 组件
        【注册之前】就能对汇聚点做并行规划（注册时要据此设置 wait_for_all）。
        """
        raw: list[dict] = []

        def _consider(conn: dict) -> None:
            src = ((conn.get("source") or {}).get("componentId") or "").strip()
            tgt = ((conn.get("target") or {}).get("componentId") or "").strip()
            if not src or not tgt:
                return
            if src not in loop_body_ids or tgt not in loop_body_ids:
                return
            bid = ((conn.get("source") or {}).get("branchId") or "").strip()
            key = (src, tgt, bid)
            if any(
                (
                    ((c.get("source") or {}).get("componentId") or "").strip(),
                    ((c.get("target") or {}).get("componentId") or "").strip(),
                    ((c.get("source") or {}).get("branchId") or "").strip(),
                )
                == key
                for c in raw
            ):
                return
            raw.append(conn)

        for conn in body_config_connections or []:
            _consider(conn)
        for conn in ir_connections or []:
            _consider(conn)
        return raw

    @staticmethod
    def _select_managed_loop_body_join_specs(
        plan: "ParallelJoinPlan",
        loop_body_raw_connections: list[dict],
        loop_body_by_id: dict[str, dict],
    ) -> list[Any]:
        """从并行 plan 中选出会在 LoopGroup 内被 lane 机制真正接管的汇聚 spec。

        口径必须与根工作流路径一致：(1) 汇聚点是纯 invoke（非流式）路径；
        (2) 该汇聚点的每条入边都能被 ``terminal_to_done`` 改写到某条 lane-done
        （全覆盖）。任何一条未覆盖的直达/条件入边都会让接管退化为独立触发边，
        因此这类汇聚点整体放弃接管，交回 legacy 接线 + wait_for_all。

        注册 body 组件前调用本方法，即可得到「不会被 lane 接管、因此必须保留
        wait_for_all」的汇聚集合（collect_parallel_join_nodes 减去本集合）。
        """
        body_stream_ids = IRConverter._loop_body_stream_source_ids(loop_body_by_id)
        capable = getattr(IRConverter, "_STREAM_INPUT_CAPABLE_TARGET_TYPES", set())
        aggregates = getattr(IRConverter, "_AGGREGATE_TYPES", set())

        managed_specs: list[Any] = []
        for spec in plan.joins.values():
            join_type = loop_body_by_id.get(spec.join_target, {}).get("type", "")
            stream_capable_join = join_type in capable and join_type not in aggregates
            has_stream_terminal = False
            for lane in spec.lanes:
                for terminal_source, _bid in lane.terminals:
                    if stream_capable_join and terminal_source in body_stream_ids:
                        has_stream_terminal = True
                        break
                if has_stream_terminal:
                    break
            if not has_stream_terminal:
                managed_specs.append(spec)

        if not managed_specs:
            return []

        managed_join_targets = {spec.join_target for spec in managed_specs}
        _rewritten_keys = set(plan.terminal_to_done)
        for _conn in loop_body_raw_connections:
            _src = ((_conn.get("source") or {}).get("componentId") or "").strip()
            _dst = ((_conn.get("target") or {}).get("componentId") or "").strip()
            if not _src or not _dst or _dst not in managed_join_targets:
                continue
            if _src.endswith("_input") or _dst.endswith("_output"):
                continue
            _bid = ((_conn.get("source") or {}).get("branchId") or "").strip() or None
            if (_src, _dst, _bid) not in _rewritten_keys:
                managed_join_targets.discard(_dst)
        return [spec for spec in managed_specs if spec.join_target in managed_join_targets]

    @staticmethod
    def _wire_loop_body_parallel_lanes(
        loop_group: "LoopGroup",
        loop_body_raw_connections: list[dict],
        loop_body_by_id: dict[str, dict],
        loop_component_by_id: dict[str, Any],
        loop_branch_connections: list[tuple[str, str, str]],
        loop_regular_connections: list[tuple[str, str]],
    ) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
        """Plan & wire body-internal parallel fork/join lanes inside LoopGroup.

        Returns the (possibly rewritten) branch/regular connection lists.
        Streaming lanes inside loop bodies are left on the legacy wiring
        (transform lane-dones are not supported inside LoopGroup yet); only
        pure-invoke parallel joins are lane-managed here.
        """
        if not loop_body_raw_connections:
            return loop_branch_connections, loop_regular_connections

        plan = build_parallel_join_plan(
            loop_body_raw_connections, loop_body_by_id
        )
        if not plan.joins:
            return loop_branch_connections, loop_regular_connections

        skip_plan = build_dead_lane_skip_plan(loop_body_raw_connections, plan)
        managed_specs = IRConverter._select_managed_loop_body_join_specs(
            plan, loop_body_raw_connections, loop_body_by_id
        )
        if not managed_specs:
            return loop_branch_connections, loop_regular_connections

        managed_join_targets = {spec.join_target for spec in managed_specs}

        # 1) Register invoke lane-done markers inside the LoopGroup.
        for spec in managed_specs:
            for lane in spec.lanes:
                done_id = lane.done_node
                if done_id in loop_component_by_id:
                    continue
                lane_done = record_component(_ParallelInvokeLaneDoneComponent())
                loop_group.add_workflow_comp(done_id, lane_done, inputs_schema={})
                loop_component_by_id[done_id] = lane_done

        # 2) Rewrite terminal -> join edges into terminal -> done edges.
        new_branch: list[tuple[str, str, str]] = []
        for src, tgt, bid in loop_branch_connections:
            done_id = plan.rewrite_target(src, tgt, bid)
            if done_id is not None and tgt in managed_join_targets:
                new_branch.append((src, done_id, bid))
            else:
                new_branch.append((src, tgt, bid))
        loop_branch_connections = new_branch

        new_regular: list[tuple[str, str]] = []
        for src, tgt in loop_regular_connections:
            done_id = plan.rewrite_target(src, tgt)
            if done_id is not None and tgt in managed_join_targets:
                new_regular.append((src, done_id))
            else:
                new_regular.append((src, tgt))
        loop_regular_connections = new_regular

        # 3) Dead-lane compensation: register skip markers, append each to its
        #    outer arm's branch targets, and edge skip -> dead lane's done.
        for skip in skip_plan.skips:
            if skip.done_node not in loop_component_by_id:
                # Compensates a streaming/non-managed lane: unsupported here.
                continue
            if skip.skip_node not in loop_component_by_id:
                lane_skip = record_component(_LaneSkipComponent())
                loop_group.add_workflow_comp(
                    skip.skip_node, lane_skip, inputs_schema={}
                )
                loop_component_by_id[skip.skip_node] = lane_skip
            loop_branch_connections.append(
                (skip.branch_node, skip.skip_node, skip.branch_id)
            )
            loop_regular_connections.append(
                (skip.skip_node, skip.done_node)
            )

        # 4) AND barrier: [lane-done, ...] -> join target via a list-source
        #    edge. The plain body wiring loop only emits scalar edges, so add
        #    the list barrier directly on the LoopGroup.
        for spec in managed_specs:
            done_nodes = [lane.done_node for lane in spec.lanes]
            if len(done_nodes) >= 2:
                loop_group.add_connection(done_nodes, spec.join_target)

        return loop_branch_connections, loop_regular_connections

    @staticmethod
    def _add_branch_connections_with_default_last(
        component_by_id: dict[str, Any],
        node_by_id: dict[str, dict],
        branch_connections: list[tuple[str, str, str]],
    ) -> None:
        """Wire branch routes in if/elseIf/errorBranch/default order."""
        grouped: dict[tuple[str, str], list[str]] = defaultdict(list)
        for source, target, branch_id in branch_connections:
            key = (source, branch_id)
            targets = target if isinstance(target, list) else [target]
            for item in targets:
                if item not in grouped[key]:
                    grouped[key].append(item)

        ordered_items = [
            (source, branch_id, targets)
            for (source, branch_id), targets in grouped.items()
        ]
        ordered_items.sort(
            key=lambda item: (
                item[0],
                IRConverter._branch_registration_sort_key(
                    item[0], item[1], node_by_id
                ),
            )
        )
        for source, branch_id, targets in ordered_items:
            IRConverter._add_branch_connection(
                component_by_id, node_by_id, source, targets, branch_id
            )

    @staticmethod
    def _add_branch_connection(
        component_by_id: dict[str, Any],
        node_by_id: dict[str, dict],
        source: str,
        target: str | list[str],
        branch_id: str,
    ) -> None:
        component = component_by_id.get(source)
        if component is None:
            return
        source_node = node_by_id.get(source) or {}
        source_type = source_node.get("type")
        condition = _resolve_branch_condition(source_node, source_type, branch_id)
        if hasattr(component, "add_branch"):
            component.add_branch(condition, target, branch_id=branch_id)

    @staticmethod
    def _register_pending_branch_nodes(
        workflow: Workflow | LoopGroup, pending_branch_nodes: list[dict]
    ) -> None:
        """Register branch routers after IR branch connections are wired."""
        for pending in pending_branch_nodes:
            _add_workflow_comp_with_exception(
                workflow,
                pending["node_id"],
                pending["component"],
                inputs_schema=pending["inputs_schema"],
                timeout=pending["timeout"],
                max_retries=pending["max_retries"],
                exception_config=pending["exception_config"],
                node_name=pending.get("node_name"),
            )

    _AGGREGATE_TYPES = frozenset(
        {
            "jiuwen.aggregate",
            "jiuwen.flowAggregate",
            "jiuwen.aggregation",
        }
    )

    _STREAMING_API_TYPES = frozenset(
        {
            "jiuwen.plugin",
            "jiuwen.api",
            "jiuwen.flowApi",
            "jiuwen.agent",
            "jiuwen.flowAgent",
        }
    )

    _STREAM_INPUT_CAPABLE_TARGET_TYPES = frozenset(
        {
            "jiuwen.end",
            "jiuwen.flowAgent",
            "jiuwen.message",
            "jiuwen.card",
            "jiuwen.streamTransform",
            "jiuwen.aggregate",
            "jiuwen.flowAggregate",
            "jiuwen.aggregation",
        }
    )

    @staticmethod
    def _all_refs_from_stream_sources(
        schema: dict, stream_source_ids: set[str]
    ) -> bool:
        """Check if every $ref in *schema* points to a node in *stream_source_ids*.

        An empty schema or one with no ``$ref`` patterns returns ``True``
        (no non-stream source to reject).
        """
        if not isinstance(schema, dict):
            return True
        for value in schema.values():
            if isinstance(value, dict):
                if not IRConverter._all_refs_from_stream_sources(
                    value, stream_source_ids
                ):
                    return False
            elif isinstance(value, str) and "${" in value:
                ref = value.strip()
                if ref.startswith("${") and "}" in ref:
                    inner = ref[2 : ref.index("}")]
                    parts = inner.split(".", 1)
                    if parts and parts[0] not in stream_source_ids:
                        return False
        return True

    @staticmethod
    def _is_stream_connection(
        components: list[dict],
        source: str,
        target: str,
        stream_source_ids: set[str],
    ) -> bool:
        source_node = next(
            (item for item in components if item.get("id") == source), {}
        )
        target_node = next(
            (item for item in components if item.get("id") == target), {}
        )
        source_type = source_node.get("type")
        source_id = source_node.get("id")
        target_type = target_node.get("type")
        target_configs = target_node.get("configs") or {}
        if target_type in IRConverter._AGGREGATE_TYPES:
            # Legacy BPMN aggregate resolves ${node.field} refs from IO state after
            # upstream batch outputs are committed (including stream LLM via
            # get_stream_output).  Stream edges trigger COLLECT and skip that path.
            return False
        if target_type not in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES:
            return False
        if (
            target_type == "jiuwen.end"
            and target_configs.get("isStreamOut")
            and source_id in stream_source_ids
        ):
            return True
        if (
            source_id in stream_source_ids
            and target_type in IRConverter._STREAM_INPUT_CAPABLE_TARGET_TYPES
        ):
            # A message referencing only batch values (start userFields / memory
            # defaults) stays on the regular edge + INVOKE path. A stream edge
            # would wrap its batch $refs as stream generators that starve
            # (empty render, default values disappear).
            if (
                target_type == "jiuwen.message"
                and not IRConverter._message_schema_has_stream_ref(
                    target_node, stream_source_ids
                )
            ):
                return False
            return True
        return False

    @staticmethod
    def _message_schema_has_stream_ref(
        target_node: dict, stream_source_ids: set[str]
    ) -> bool:
        """True when a ``jiuwen.message`` node references at least one stream source.

        A message only needs the stream-input path (COLLECT) when it actually
        consumes streamed output from an upstream LLM. When it references only
        batch values (start userFields / memory defaults), keep it on the
        regular INVOKE path even if a stream-capable LLM sits upstream —
        otherwise its batch ``$ref``s get wrapped as stream generators that
        starve (empty render, default values disappear).
        """
        _, stream_schema = _split_inputs_schema_by_source(
            _convert_schema(target_node.get("inputs") or {}), stream_source_ids
        )
        return stream_schema is not None

    @staticmethod
    def _add_normal_edge_spec_only(
        workflow: Workflow, source: str, target: str
    ) -> None:
        internal = getattr(workflow, "_internal", None)
        spec = getattr(internal, "_workflow_spec", None)
        if spec is None:
            return
        if source not in spec.edges:
            spec.edges[source] = [target]
        elif target not in spec.edges[source]:
            spec.edges[source].append(target)

    @staticmethod
    def create_single_component_ir(ir_data: dict, component_id: str) -> dict:
        """
        创建单个组件的中间表示(IR)数据。

        该方法用于生成单个组件的IR数据，适用于组件调试场景。
        它会验证IR数据的类型，并确保组件ID存在于IR数据中。
        如果组件类型不在支持的列表中，则会抛出异常。

        Args:
            ir_data (dict): 完整的工作流IR数据，从JSON IR文件解析得到的字典。
            component_id (str): 需要调试的组件ID。

        Returns:
            dict: 包含单个组件IR数据的字典。

        Raises:
            JiuWenBaseException: 如果IR类型不是工作流、找不到对应组件或组件类型不支持时抛出异常。
        """
        ir_type = IRConverter.identify_ir(ir_data)
        if ir_type != IRType.Workflow:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_IR_ILLEGAL.code,
                message=StatusCode.COMPONENT_IR_ILLEGAL.errmsg.format(
                    reason="single component ir_type must be workflow"
                ),
            )
        # 获取待调测组件对应信息
        node_component = [
            node for node in ir_data["components"] if node.get("id") == component_id
        ]
        if not node_component:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_IR_ILLEGAL.code,
                message=StatusCode.COMPONENT_IR_ILLEGAL.errmsg.format(
                    reason="cannot find the corresponding component,please check node_id is correct"
                ),
            )
        if node_component[0].get("type") in UNSUPPORTED_COMPONENT_DEBUG_LIST:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_TYPE_ERROR.code,
                message=StatusCode.COMPONENT_TYPE_ERROR.errmsg,
            )
        # 单组件调测场景下 ir_data仅保留所需调测组件信息，删去其它无关组件及组件间连接关系
        ir_data["components"] = node_component
        ir_data["connections"] = []
        return ir_data

    @staticmethod
    async def create_single_component(
        ir_data: dict, component_id: str
    ) -> SingleComponentInfo:
        """从 IR 中创建单个组件实例，用于单组件调测。

        复用 create_single_component_ir 的验证逻辑 + _create_component 的创建逻辑。

        Args:
            ir_data: 完整的工作流 IR 数据。
            component_id: 需要调测的组件 ID。

        Returns:
            SingleComponentInfo: 组件信息，包含 component 实例、node_id、node_type、configs、inputs_schema。

        Raises:
            JiuWenBaseException: IR 类型不是工作流、找不到组件、组件类型不支持时抛出。
        """
        ir_type = IRConverter.identify_ir(ir_data)
        if ir_type != IRType.Workflow:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_IR_ILLEGAL.code,
                message=StatusCode.COMPONENT_IR_ILLEGAL.errmsg.format(
                    reason="single component ir_type must be workflow"
                ),
            )
        node_component = [
            node
            for node in ir_data.get("components", [])
            if node.get("id") == component_id
        ]
        if not node_component:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_IR_ILLEGAL.code,
                message=StatusCode.COMPONENT_IR_ILLEGAL.errmsg.format(
                    reason="cannot find the corresponding component, please check node_id is correct"
                ),
            )
        node = node_component[0]
        node_type = node.get("type")
        if node_type in UNSUPPORTED_COMPONENT_DEBUG_LIST:
            raise JiuWenBaseException(
                error_code=StatusCode.COMPONENT_TYPE_ERROR.code,
                message=StatusCode.COMPONENT_TYPE_ERROR.errmsg,
            )
        global_model = (ir_data.get("configs") or {}).get("model")
        # 单组件调试的业务身份：Session 的 workflow_id 是 node_id（openjiuwen
        # execute_single_component 即此口径），业务 workflowId 只存在于 IR——
        # 显式注入两条通路：react 走 _TRACE_IDENTITY（构建期装饰 model），
        # 懒初始化组件走 _trace_identity 属性（首调 resolve_trace_identity
        # 优先读取）。组件归属（node_id/type）走 metadata，不占
        # workflow.component_id（core 壳分类器判据，llm span 不得携带）
        debug_identity = {}
        _wf_id = str(ir_data.get("workflowId") or "")
        _wf_name = str(ir_data.get("workflowName") or "")
        if _wf_id:
            debug_identity["workflow_id"] = _wf_id
        if _wf_name:
            debug_identity["workflow_name"] = _wf_name
        if debug_identity:
            debug_identity["metadata"] = {
                "component_id": component_id,
                "component_type": node_type,
            }
        # 与 _add_component 同口径：react 构建期身份走 ContextVar（签名兼容）
        _identity_token = _TRACE_IDENTITY.set(debug_identity or None)
        try:
            component, _, configs = await IRConverter._create_component(node, global_model)
        finally:
            _TRACE_IDENTITY.reset(_identity_token)
        if debug_identity:
            try:
                # 内部协议属性：读取侧 resolve_trace_identity 经 getattr 取，
                # 写入侧对称走 setattr
                setattr(component, "_trace_identity", debug_identity)
            except AttributeError:
                # __slots__ 组件无法挂属性：跳过（遥测归因是可选增强，
                # 不得阻断组件创建）
                pass

        # SubWorkflow 需要加载子工作流
        if node_type in {"jiuwen.subWorkflow", "jiuwen.workflowComposite"}:
            child_workflow = await IRConverter._try_load_sub_workflow(configs)
            component = SubWorkflow(
                {**configs, "node_id": component_id}, sub_workflow=child_workflow
            )

        inputs_schema = _convert_schema(node.get("inputs") or {})
        if node_type == "EI.http":
            # 与 _add_component 注册路径对齐：单节点调试同样需要 G1/G2/G4 货架重排
            # （query→query_parameters、userFields 平铺、auth 并入），
            # 否则调试时 query/用户参数/鉴权都无法按组件预期读取
            inputs_schema = _remap_http_inputs_schema(inputs_schema, configs)
            # 异常处理同样对齐注册路径：HTTP 前端只写 exceptionEnable/
            # exceptionSuppression，注册路径经 _parse_exception_config 合成
            # exceptionProcess，而调试 wrapper 只消费 configs.exceptionProcess
            # ——缺合成则单节点调试开启异常处理不恢复，与试运行行为不一致
            if not (configs or {}).get("exceptionProcess"):
                synthesized = _synthesize_exception_process(node)
                if synthesized:
                    configs = {**(configs or {}), "exceptionProcess": synthesized}
        return SingleComponentInfo(
            component=component,
            node_id=component_id,
            node_type=node_type,
            configs=configs,
            inputs_schema=inputs_schema,
            node_name=node.get("name", ""),
        )

    @staticmethod
    async def create_all_memory_config_list(root_ir_data):
        """
        Create All Memory configs: List[MemoryIrConfig]
        """
        all_configs: List[MemoryIrConfig] = []
        visited = set()

        async def _load_keyed_irs(keyed_paths: list) -> dict:
            """并发加载 (key, ir_path) 对中非空路径的子 IR，返回 {key: ir_data}。

            空 ir_path 项不加载（与原 `if child_ir_path:` 过滤一致）；
            递归转换由调用方按原顺序串行执行。
            """
            keyed_paths = [(k, p) for k, p in keyed_paths if p]
            if not keyed_paths:
                return {}
            loaded = await async_ir_load_batch([p for _, p in keyed_paths])
            return {k: ir for (k, _), ir in zip(keyed_paths, loaded, strict=True)}

        async def _recursive_create(current_ir_data: dict[str, Any]):
            """for each agent|workflow, add its MemoryIrConfig into list"""
            if not current_ir_data or not isinstance(current_ir_data, dict):
                return
            node_id = current_ir_data.get("agentId", "") or current_ir_data.get(
                "workflowId", ""
            )
            if not node_id or node_id in visited:
                return
            visited.add(node_id)

            current_memory_ir_data = current_ir_data.get("configs", {}).get(
                "memory", {}
            )
            if current_memory_ir_data:
                all_configs.append(
                    MemoryIrConfig.from_config_dict(current_memory_ir_data)
                )

            current_ir_type = IRConverter.identify_ir(current_ir_data)
            # 显式 null 子节点字段维持串行版 TypeError fail-fast（不加 or []
            # 兜底：静默缺 Memory 配置比构建失败更难发现，三个分支同此约定）
            if current_ir_type == IRType.Agent:
                child_infos = current_ir_data.get("configs", {}).get("workflows", [])
                # 并发预取挂载工作流 IR；空 ir_path 不加载（与原行为一致）
                ir_by_key = await _load_keyed_irs(
                    [
                        (i, info.get("ir_path", ""))
                        for i, info in enumerate(child_infos)
                    ]
                )
                for i in range(len(child_infos)):
                    if i in ir_by_key:
                        await _recursive_create(ir_by_key[i])
            elif current_ir_type == IRType.Workflow:
                child_infos = current_ir_data.get("components", {})
                # 仅 SubWorkflow 组件需要加载子 IR（与原 continue 过滤一致）
                ir_by_key = await _load_keyed_irs(
                    [
                        (
                            i,
                            info.get("configs", {})
                            .get("reference", {})
                            .get("path", ""),
                        )
                        for i, info in enumerate(child_infos)
                        if info.get("type") == NodeType.SUB_WORKFLOW.value
                    ]
                )
                for i, child_workflow_info in enumerate(child_infos):
                    if child_workflow_info.get("type") != NodeType.SUB_WORKFLOW.value:
                        continue
                    if i in ir_by_key:
                        await _recursive_create(ir_by_key[i])
            elif current_ir_type == IRType.MultiAgents:
                agent_infos = current_ir_data.get("configs", {}).get("agents", [])
                workflow_infos = current_ir_data.get("configs", {}).get("workflows", [])
                # 子 Agent 与挂载工作流合并为一次并发预取；递归顺序保持原
                # "先 agents 后 workflows"（key 用复合元组避免两组索引冲突）
                ir_by_key = await _load_keyed_irs(
                    [(("agent", i), info.get("ir_path", ""))
                     for i, info in enumerate(agent_infos)]
                    + [(("workflow", i), info.get("ir_path", ""))
                       for i, info in enumerate(workflow_infos)]
                )
                for i in range(len(agent_infos)):
                    if ("agent", i) in ir_by_key:
                        await _recursive_create(ir_by_key[("agent", i)])
                for i in range(len(workflow_infos)):
                    if ("workflow", i) in ir_by_key:
                        await _recursive_create(ir_by_key[("workflow", i)])

        await _recursive_create(root_ir_data)
        return all_configs

    @staticmethod
    async def get_memory_topics(root_ir_data) -> List[Dict[str, Any]]:
        """
        Recursively get and merge memory topics from the root IR data
        """
        if not root_ir_data or not isinstance(root_ir_data, dict):
            return []
        all_memory_configs = await IRConverter.create_all_memory_config_list(
            root_ir_data
        )

        # merge memory topics
        topic_lists: List[List[Dict[str, Any]]] = []
        for memory_config in all_memory_configs:
            if (
                memory_config.enable_memory
                and memory_config.enable_user_profile
                and memory_config.user_profile_topics
            ):
                topic_lists.append(memory_config.user_profile_topics)

        merged = defaultdict(dict)
        for topic_list in topic_lists:
            for item in topic_list:
                if not isinstance(item, dict):
                    continue
                topic_name = item.get("name")
                tags = item.get("tags")

                if topic_name is None or not isinstance(tags, list):
                    continue

                merged_tags = merged[topic_name]
                for tag in tags:
                    if not isinstance(tag, dict):
                        continue
                    tag_name = tag.get("name")
                    if tag_name is None:
                        continue
                    merged_tags.setdefault(tag_name, tag)

        return [
            {"name": topic_name, "tags": list(tag_map.values())}
            for topic_name, tag_map in merged.items()
        ]

    @staticmethod
    def _validate_agent_ir(ir_data: dict):
        """验证 Agent IR 数据"""
        try:
            AgentIrValidator(**ir_data)
        except ValidationError as exc:
            error_message = format_pydantic_validation_error_message(exc)
            raise JiuWenBaseException(
                StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.code,
                StatusCode.LLM_AGENT_IR_VALIDATE_ERROR.errmsg.format(
                    error_msg=f"Agent_ir validate failed, root_case={error_message}"
                ),
            ) from exc

    @staticmethod
    async def _create_llm_model(
        model_configs: dict,
        cust_headers: dict,
        project_id: str,
        identifiers: "_LLMModelIdentifiers",
    ):
        """创建 LLM 模型"""
        if IRConverter._use_agent_core_model(model_configs):
            return await IRConverter._create_agent_core_llm_model(
                model_configs,
                identifiers.task_id,
                identifiers.agent_id,
                conversation_id=identifiers.conversation_id,
                agent_name=identifiers.agent_name,
            )

        runtime_context = {
            "runtime_context": {
                "workflow_execute_requests_headers_name": {
                    "cust_headers": cust_headers
                },
                "workflow_execute_project_id": {"project_id": project_id},
            }
        }
        return ModelFactory().get_model(
            model_type=model_configs.get("modelType"),
            model_name=model_configs.get("modelName"),
            **(model_configs.get("hyperParameters", {})),
            **(model_configs.get("extension", {})),
            **runtime_context,
        )

    @staticmethod
    def _use_agent_core_model(model_configs: dict) -> bool:
        """Return whether the IR model dependency should be backed by openjiuwen."""
        extension = model_configs.get("extension", {}) or {}
        enabled = extension.get(
            "useAgentCoreModel", extension.get("use_agent_core_model")
        )
        if enabled is not None:
            return str(enabled).lower() == "true"
        if str(os.environ.get(_USE_AGENT_CORE_MODEL_ENV, "true")).lower() != "true":
            return False
        provider = IRConverter._normalize_agent_core_client_provider(
            IRConverter._first_non_empty(
                extension.get("agentCoreClientProvider"),
                extension.get("agent_core_client_provider"),
                extension.get("client_provider"),
                model_configs.get("modelType"),
            )
        )
        return provider in {
            "OpenAI",
            "DashScope",
            "OpenRouter",
            "SiliconFlow",
            "ContractMock",
            "LLM",
        }

    _EPHEMERAL_MODEL_EXTENSION_KEYS = frozenset(
        {
            "x_auth_token",
            "x-auth-token",
            "authorization",
            "agentcoresessionid",
            "agent_core_session_id",
            "session_id",
            "agentcoreagentid",
            "agent_core_agent_id",
            "agent_id",
            "agentcoreagentname",
            "agent_core_agent_name",
            "agent_name",
            "agentcoremodelid",
            "agent_core_model_id",
            "model_id",
        }
    )

    @staticmethod
    def _build_agent_core_model_cache_key(base_model_id: str, model_configs: dict) -> str:
        """为 agent-core 模型注册生成包含关键配置摘要的缓存键，避免同 model_id 参数碰撞。"""
        if not base_model_id:
            return ""
        from jiuwen.extension.wrapper.model_wrapper import AGENT_CORE_MODEL_CACHE_SEP

        model_name = model_configs.get("modelName") or ""
        model_type = model_configs.get("modelType") or ""
        hyper_parameters = model_configs.get("hyperParameters") or {}
        extension = model_configs.get("extension") or {}
        stable_extension = {}
        for k, v in extension.items():
            if isinstance(k, str) and k.lower() not in IRConverter._EPHEMERAL_MODEL_EXTENSION_KEYS:
                stable_extension[k] = v

        has_custom_name = bool(model_name and model_name != base_model_id)
        has_custom_cfg = bool(hyper_parameters or stable_extension or model_type)
        if not has_custom_cfg and not has_custom_name:
            return base_model_id

        fingerprint = {
            "modelName": model_name or base_model_id,
            "modelType": model_type,
            "hyperParameters": hyper_parameters,
            "extension": stable_extension,
        }
        try:
            canonical = json.dumps(
                fingerprint, sort_keys=True, ensure_ascii=False, default=str
            )
        except (TypeError, ValueError):
            # 对象 str() 摘要保持插入序、混合类型键会让 sort_keys 抛 TypeError，
            # 两者都会导致注册失败——此处回退为无摘要键，保证模型仍可注册
            return base_model_id
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        return f"{base_model_id}{AGENT_CORE_MODEL_CACHE_SEP}{digest}"

    @staticmethod
    async def _create_agent_core_llm_model(
        model_configs: dict,
        task_id: str,
        agent_id: str,
        conversation_id: str = "",
        agent_name: str = "",
    ):
        """Create jiuwen model contract layer backed by openjiuwen's ModelWrapper."""
        # Keep openjiuwen-related imports lazy so the legacy ModelFactory path remains unchanged.
        from jiuwen.extension.wrapper.model_wrapper import ModelWrapper
        from jiuwen.integration.agent_core_model_new import AgentCoreModelLayer

        extension = model_configs.get("extension", {}) or {}
        base_model_id = (
            extension.get("agentCoreModelId")
            or extension.get("agent_core_model_id")
            or extension.get("model_id")
            or model_configs.get("modelId")
            or model_configs.get("modelName")
            or ""
        )
        registered_model_id = IRConverter._build_agent_core_model_cache_key(
            base_model_id, model_configs
        )
        session_id = (
            extension.get("agentCoreSessionId")
            or extension.get("agent_core_session_id")
            or extension.get("session_id")
            or conversation_id
            or task_id
            or ""
        )
        resolved_agent_id = (
            extension.get("agentCoreAgentId")
            or extension.get("agent_core_agent_id")
            or extension.get("agent_id")
            or agent_id
            or ""
        )
        resolved_agent_name = (
            extension.get("agentCoreAgentName")
            or extension.get("agent_core_agent_name")
            or extension.get("agent_name")
            or agent_name
            or ""
        )
        model_display_name = await IRConverter._register_agent_core_llm_model(
            registered_model_id, model_configs
        )
        layer = AgentCoreModelLayer(
            runtime=ModelWrapper(),
            default_model_id=registered_model_id,
            default_session_id=session_id,
            default_agent_id=resolved_agent_id,
            model_display_name=model_display_name,
            default_agent_name=resolved_agent_name,
        )
        _track_agent_core_model_layer(registered_model_id, layer)
        return layer

    @staticmethod
    async def _register_agent_core_llm_model(
        model_id: str, model_configs: dict
    ) -> str:
        """Register an openjiuwen model resource and return its display name.

        Uses the configured ModelConfigProvider (via _get_model_config_provider())
        for consistent model configuration across all components. The display
        name (human-readable, from the provider's client config when the
        gateway metadata carries one) is returned so callers can surface it on
        telemetry; empty string when absent — callers keep the plain model_id.
        """

        if not model_id:
            return ""
        if model_id in _AGENT_CORE_REGISTERED_MODEL_IDS:
            _AGENT_CORE_REGISTERED_MODEL_IDS.move_to_end(model_id)
            logger.debug(
                "Agent-core model resource already registered: model_id=%s",
                model_id,
                simple_log="agent-core model resource already registered",
            )
            return _AGENT_CORE_MODEL_DISPLAY_NAMES.get(model_id, "")

        from agent_runtime.common.model_adapters import adapt_ir_converter_model_config
        from jiuwen.extension.wrapper.model_wrapper import strip_model_cache_suffix
        from openjiuwen.core.foundation.llm import Model
        from openjiuwen.core.runner import Runner

        raw_model_id = strip_model_cache_suffix(model_id)
        adapted_conf = adapt_ir_converter_model_config(model_configs, raw_model_id)

        provider = _get_model_config_provider()
        llm_comp_config = await provider.get_llm_config(adapted_conf)

        # 显示名与真身模型同源同值：都读自同一份 client config（OBS 网关
        # provider 从元数据带出；env/IR provider 无此字段则为空串）。
        model_display_name = str(
            getattr(
                getattr(llm_comp_config, "model_client_config", None),
                "model_display_name",
                "",
            )
            or ""
        )

        # Extract model name for logging
        model_name = model_configs.get("modelName") or raw_model_id

        try:
            from agent_runtime.common.request_scoped_model import (
                bind_request_scoped_auth,
            )

            model_instance = Model(
                model_client_config=llm_comp_config.model_client_config,
                model_config=llm_comp_config.model_config,
            )
            # IR 策略的 X-Auth-Token 属请求级凭证：注册进 resource_mgr 的
            # Model 跨执行复用，token 由代理在每次调用时按当次请求注入。
            model_instance = bind_request_scoped_auth(
                model_instance, llm_comp_config.model_client_config
            )
        except Exception as exc:
            logger.error(
                f"Failed to create agent-core model resource: model_id={model_id}, "
                f"model_name={model_name}, error={exc}",
                simple_log=(
                    f"failed to create agent-core model resource: "
                    f"model_id={model_id}, model_name={model_name}, error={exc}"
                ),
            )
            raise

        def model_factory():
            return model_instance

        add_result = Runner.resource_mgr.add_model(
            model_id=model_id, model=model_factory
        )

        # Check registration result
        is_ok = getattr(add_result, "is_ok", None)
        succeeded = bool(is_ok()) if callable(is_ok) else True

        if not succeeded:
            if "resource already exist" in str(add_result):
                _record_agent_core_registered_model(
                    model_id, model_display_name, Runner.resource_mgr
                )
                logger.info(
                    f"Agent-core model resource already exists in runner: model_id={model_id}",
                    simple_log="agent-core model resource already exists",
                )
                return model_display_name
            raise RuntimeError(
                f"Failed to register agent-core model resource: {add_result}"
            )

        _record_agent_core_registered_model(
            model_id, model_display_name, Runner.resource_mgr
        )
        logger.info(
            f"Registered agent-core model resource: model_id={model_id}, model={model_name}",
            simple_log="registered agent-core model resource",
        )
        return model_display_name

    @staticmethod
    def _resolve_legacy_model_config(model_configs: dict) -> dict:
        """Resolve jiuwen model config so the openjiuwen model can reuse existing settings."""
        model_factory = ModelFactory()
        model_type = model_configs.get("modelType")
        model_name = model_configs.get("modelName")
        extension = model_configs.get("extension", {}) or {}
        hyper_parameters = model_configs.get("hyperParameters", {}) or {}
        resolver_kwargs = {**hyper_parameters, **extension}
        resolved_config = None
        if model_factory.model_resolver:
            resolved_config = model_factory.model_resolver(
                model_type, model_name, **resolver_kwargs
            )
        if not resolved_config:
            resolved_config = model_factory.default_model_resolver(
                model_type, model_name, **resolver_kwargs
            )
        return dict(resolved_config or {})

    @staticmethod
    def _filter_model_config_kwargs(config_cls, values: dict) -> dict:
        """Keep only fields supported by the installed openjiuwen config class."""
        fields = getattr(config_cls, "model_fields", None) or getattr(
            config_cls, "__fields__", None
        )
        clean_values = {
            key: value for key, value in values.items() if value is not None
        }
        if not fields:
            return clean_values
        return {key: value for key, value in clean_values.items() if key in fields}

    @staticmethod
    def _normalize_agent_core_client_provider(provider: str) -> str:
        """Map jiuwen model types to openjiuwen client provider names."""
        provider_aliases = {
            "dashscope": "DashScope",
            "openai": "OpenAI",
            "openrouter": "OpenRouter",
            "qwen": "OpenAI",
            "deepseek": "OpenAI",
            "siliconflow": "SiliconFlow",
        }
        if not provider:
            return provider
        return provider_aliases.get(str(provider).lower(), provider)

    @staticmethod
    def _use_legacy_direct_model(client_provider: str, api_base: str) -> bool:
        """Return whether a legacy full chat-completions endpoint should be called directly."""
        if str(client_provider).lower() != "openai" or not api_base:
            return False
        normalized_path = str(api_base).split("?", 1)[0].replace("\\", "/").lower()
        return "/chat/completions/" in normalized_path

    @staticmethod
    def _resolve_agent_core_ssl_values(
        api_base: str, extension: dict, resolved_config: dict
    ) -> dict:
        """Translate legacy jiuwen SSL config to openjiuwen's strict SSL fields."""
        explicit_verify = IRConverter._first_non_empty(
            extension.get("verify_ssl"),
            extension.get("verifySSL"),
            extension.get("ssl_verify"),
            extension.get("sslVerify"),
            extension.get("ssl_mode"),
            extension.get("sslMode"),
            resolved_config.get("verify_ssl"),
            resolved_config.get("verifySSL"),
            resolved_config.get("ssl_verify"),
            resolved_config.get("sslVerify"),
            resolved_config.get("ssl_mode"),
            resolved_config.get("sslMode"),
        )
        ssl_cert = IRConverter._first_non_empty(
            extension.get("ssl_cert"),
            extension.get("sslCert"),
            extension.get("ssl_certificate"),
            extension.get("sslCertificate"),
            extension.get("cert_path"),
            extension.get("certPath"),
            resolved_config.get("ssl_cert"),
            resolved_config.get("sslCert"),
            resolved_config.get("ssl_certificate"),
            resolved_config.get("sslCertificate"),
            resolved_config.get("cert_path"),
            resolved_config.get("certPath"),
        )

        if explicit_verify is not None:
            verify_ssl = IRConverter._to_bool(explicit_verify)
        else:
            legacy_verify = ModelUtil.parse_ssl_verify()
            if isinstance(legacy_verify, str):
                verify_ssl = True
                ssl_cert = ssl_cert or legacy_verify
            else:
                verify_ssl = bool(legacy_verify)

        if (
            str(api_base or "").lower().startswith("http://")
            and explicit_verify is None
        ):
            verify_ssl = False
        if verify_ssl and not ssl_cert:
            verify_ssl = False
        return {"verify_ssl": verify_ssl, "ssl_cert": ssl_cert}

    @staticmethod
    def _to_bool(value) -> bool:
        """Convert legacy bool-like config values to bool."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "y", "on"}
        return bool(value)

    @staticmethod
    def _agent_core_resource_add_succeeded(add_result) -> bool:
        """Return whether openjiuwen resource registration returned Ok."""
        is_ok = getattr(add_result, "is_ok", None)
        return bool(is_ok()) if callable(is_ok) else True

    @staticmethod
    def _agent_core_resource_already_exists(add_result) -> bool:
        """Return whether openjiuwen resource registration failed because it already exists."""
        return "resource already exist" in str(add_result)

    @staticmethod
    def _first_non_empty(*values):
        """Return the first value that is not None and not an empty string."""
        for value in values:
            if value is not None and value != "":
                return value
        return None

    @staticmethod
    def _set_child_agents_metadata(agent_config, ir_data: dict):
        """设置子 Agent 元数据"""
        child_agents = ir_data.get("configs", {}).get("agents", [])
        if not child_agents:
            return
        child_metadata_list = []
        for child in child_agents:
            child_metadata = AgentMetaData(
                id=child.get("id"),
                name=child.get("name"),
                description=child.get("description", ""),
                ir_path=child.get("ir_path"),
                mode=child.get("mode", "Controller"),
            )
            child_metadata_list.append(child_metadata)
            # routine 元数据添加日志，降级为 DEBUG 并加守卫
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "Added child agent metadata: id=%s, mode=%s",
                    child.get("id"),
                    child.get("mode"),
                    simple_log="added child agent metadata",
                )
        agent_config.child_agents_metadata = child_metadata_list

    @staticmethod
    def _finalize_agent(
        agent,
        agent_config,
        task_model,
        ir_data: dict,
        cust_headers: dict,
        conversation_id: str = "",
    ):
        """完成 Agent 初始化"""
        if ir_data.get("configs").get("mode") == "ToolUse":
            AgentIrUtils.register_system_prompt(
                agent_config.task_id + "-toolUseAgent", "tool_use_agent"
            )
            AgentIrUtils.register_system_prompt(
                agent_config.task_id,
                "tool_use_planner",
                ir_data.get("configs").get("sysPromptTemplate"),
            )
            AgentIrUtils.update_plugins_from_ir(
                agent, ir_data, conversation_id=conversation_id
            )
            AgentIrUtils.update_mcps_from_ir(agent, ir_data, cust_headers=cust_headers)
            return agent
        return AgentIrUtils.update_prompt_plugin(
            agent_config.task_id,
            agent,
            task_model,
            ir_data,
            cust_headers=cust_headers,
            conversation_id=conversation_id,
        )

    @staticmethod
    def _wrap_agent_with_facade(agent):
        """Wrap the commercial agent with OpenJiuwenAgentFacade when enabled."""
        if os.getenv(_BASE_AGENT_SWITCH, "false").strip().lower() not in {
            "1",
            "true",
            "yes",
            "on",
        }:
            return agent

        from jiuwen.integration.openjiuwen_agent_facade import OpenJiuwenAgentFacade

        if isinstance(agent, OpenJiuwenAgentFacade):
            return agent
        return OpenJiuwenAgentFacade(agent)


def _normalize_end_config(configs: dict) -> dict | None:
    if not configs:
        return None
    if not configs.get("responseTemplate"):
        return None
    return configs


def _normalize_intent_detection_config(configs: dict) -> dict:
    normalized = dict(configs or {})
    llm_config = dict(normalized.get("llm") or {})
    model_config = dict(llm_config.get("model") or {})
    extension = dict(model_config.get("extension") or {})
    extension.setdefault("api_key", os.getenv("LLM_API_KEY", "mock-api-key"))
    extension.setdefault("api_base", os.getenv("LLM_API_BASE", "http://localhost/v1"))
    extension.setdefault(
        "verify_ssl", os.getenv("LLM_VERIFY_SSL", "false").lower() == "true"
    )
    model_config["extension"] = extension
    model_config["modelType"] = _normalize_model_provider(model_config.get("modelType"))
    llm_config["model"] = model_config
    normalized["llm"] = llm_config
    return normalized


def _normalize_model_provider(provider: Any) -> str:
    provider_text = str(provider or "").strip()
    if provider_text.startswith("llm_"):
        return provider_text
    return os.getenv("LLM_PROVIDER", "llm_OpenAI")


def _build_questioner_config(configs: dict) -> QuestionerConfig:
    model_config = configs.get("model") or {}
    return QuestionerConfig(
        model_name=model_config.get("modelName") or configs.get("modelName") or "",
        model_type=_normalize_model_provider(
            model_config.get("modelType") or configs.get("modelType")
        ),
        response_type=configs.get("responseType", "reply_directly"),
        extract_fields_from_response=bool(
            configs.get("extractFieldsFromResponse", True)
        ),
        with_chat_history=bool(configs.get("withChatHistory", False)),
        chat_history_max_rounds=int(
            configs.get("chatHistoryMaxRounds")
            or configs.get("chatHistoryMaxTurn")
            or 0
        ),
        extra_prompt_for_fields_extraction=configs.get("extraPromptForFieldsExtraction")
        or "",
        question_content=configs.get("questionContent") or "",
        question_construction_method=configs.get("questionConstructionMethod")
        or "rule_based",
        cn_fields_name=configs.get("cnFieldsName") or {},
        max_response=int(configs.get("maxResponse") or 3),
        option_content=configs.get("optionContent") or [],
        key_fields=_build_questioner_fields(configs),
        input_complement=bool(configs.get("inputComplement", False)),
        type_complement=configs.get("typeComplement") or "",
        hyper_parameters=model_config.get("hyperParameters")
        or configs.get("hyperParameters")
        or {},
        extension=model_config.get("extension") or configs.get("extension") or {},
        prompt_template=None,
        example_content=configs.get("exampleContent") or "",
        rails_config=configs.get("railsConfig") or {},
        accept_language=configs.get("acceptLanguage") or "zh",
        # 新增字段（补齐缺失的参数配置）
        allow_node_confirm=bool(configs.get("allowNodeConfirm", False)),
        need_user_confirm=bool(configs.get("needUserConfirm", True)),
        allow_node_break=bool(configs.get("allowNodeBreak", False)),
        enum_visible=bool(configs.get("enumVisible", False)),
        user_break=bool(configs.get("userBreak", False)),
        auto_ask_template=configs.get("autoAskTemplate") or "",
        mode=configs.get("mode") or "effect",
        assist_recognize=bool(configs.get("assistRecognize", False)),
        assist_example=configs.get("assistExample") or "",
        template_anthropomorphic=bool(configs.get("templateAnthropomorphic", False)),
    )


def _build_questioner_fields(configs: dict) -> list[FieldInfo]:
    raw_fields = configs.get("fieldNames") or configs.get("keyFields") or []
    if not raw_fields:
        raw_fields = (configs.get("userFields") or {}).get("inputs") or []
    fields = []
    for item in raw_fields:
        if not isinstance(item, dict):
            continue
        field_name = (
            item.get("fieldName")
            or item.get("field_name")
            or item.get("id")
            or item.get("name")
        )
        if not field_name:
            continue
        fields.append(
            FieldInfo(
                field_name=str(field_name),
                description=str(
                    item.get("description") or item.get("desc") or field_name
                ),
                type=str(item.get("type") or "string"),
                cn_field_name=str(
                    item.get("cnFieldName") or item.get("cn_field_name") or ""
                ),
                required=bool(item.get("required", False)),
                default_value=item.get("defaultValue")
                or item.get("default_value")
                or "",
                reflection=bool(item.get("reflection", False)),
            )
        )
    return fields


def _build_start_inputs_schema(node: dict) -> dict:
    inputs_schema = {
        "query": "${query}",
        "sys": "${sys}",
        "global_variables": "${global_variables}",
    }
    raw_inputs = _convert_schema(node.get("inputs") or {})
    for reference_path in _iter_reference_paths(raw_inputs):
        root = _resolve_start_input_name(reference_path)
        if not root or root in {"query", "sys", "global_variables"}:
            continue
        inputs_schema[root] = "${" + root + "}"
    configs = node.get("configs") or {}
    for field in (configs.get("userFields") or {}).get("inputs") or []:
        if not isinstance(field, dict):
            continue
        field_id = field.get("id")
        if not field_id:
            continue
        inputs_schema[str(field_id)] = "${" + str(field_id) + "}"
    return inputs_schema


def _attach_node_def(component, node: dict, configs: dict) -> None:
    """Attach trimmed node_def to component instance for callback use.

    仅保留 type_convert_inputs / node_perf_start 回调必需的字段，避免
    checkpoint 序列化冗余（component 实例不进 checkpoint，但保持轻量）。
    """
    if component is None:
        return
    uf = configs.get("userFields") or {}
    sf = configs.get("systemFields") or {}
    try:
        node_def = {
            "node_name": node.get("name", ""),
            "node_type": node.get("type", ""),
            "configs": {
                "userFields": {
                    "inputs": uf.get("inputs", []),
                    "outputs": uf.get("outputs", []),
                },
                "systemFields": {
                    "inputs": sf.get("inputs", []),
                    "outputs": sf.get("outputs", []),
                },
            },
        }
        setattr(component, "_node_def", node_def)
    except Exception:
        # 某些组件实例可能用 __slots__ 或限制属性设置，忽略以不阻塞主流程
        logger.debug(
            "Failed to attach _node_def to component %r",
            type(component).__name__,
            exc_info=True,
        )


def _add_workflow_comp_with_exception(
    workflow: Workflow | LoopGroup,
    comp_id: str,
    component,
    *,
    timeout: float,
    max_retries: int,
    exception_config: ExceptionConfig | None,
    inputs_schema=None,
    stream_inputs_schema=None,
    comp_ability=None,
    wait_for_all: bool | None = None,
    node_name: str | None = None,
) -> None:
    """Register a component on Workflow or LoopGroup.

    LoopGroup.add_workflow_comp does not accept exception-process kwargs; loop body
    components are registered via LoopGroup inside _create_component.
    """
    kwargs = {}
    if inputs_schema is not None:
        kwargs["inputs_schema"] = inputs_schema
    if stream_inputs_schema is not None:
        kwargs["stream_inputs_schema"] = stream_inputs_schema
    if comp_ability is not None:
        kwargs["comp_ability"] = comp_ability
    if wait_for_all:
        kwargs["wait_for_all"] = True
    if node_name is not None:
        # Only pass name if the underlying Workflow supports it (openjiuwen >= 0.1.18)
        supports_name = (
            _LOOP_GROUP_ADD_COMP_SUPPORTS_NAME
            if isinstance(workflow, LoopGroup)
            else _WORKFLOW_ADD_COMP_SUPPORTS_NAME
        )
        if supports_name:
            kwargs["name"] = node_name
    if isinstance(workflow, LoopGroup):
        # LoopGroup 不接收 timeout/exception_config 参数；但异常配置必须落到
        # 其内部 workflow_spec.comp_configs[comp_id]，否则循环体内节点的异常
        # 恢复（defaultOutputs/errorBranch）在循环内失效，任何节点异常都会直接
        # 中断整个循环（实测复现）。访问 spec 用防御式 getattr，兼容测试桩。
        workflow.add_workflow_comp(comp_id, component, **kwargs)
        spec = getattr(workflow, "_workflow_spec", None)
        spec_cfg = getattr(spec, "comp_configs", None) if spec is not None else None
        if spec_cfg is not None:
            node_cfg = spec_cfg.get(comp_id)
            if node_cfg is not None and exception_config is not None:
                node_cfg.exception_config = exception_config
                node_cfg.timeout = timeout
                node_cfg.max_retries = max_retries
    else:
        workflow.add_workflow_comp(
            comp_id,
            component,
            timeout=timeout,
            max_retries=max_retries,
            exception_config=exception_config,
            **kwargs,
        )


_NO_EXCEPTION_TYPES = frozenset({"jiuwen.loop", "jiuwen.exception"})
_NO_RETRY_TYPES = frozenset({"jiuwen.subWorkflow", "jiuwen.workflowComposite"})


# handle_type 规范值（与 jiuwen.orchestration.flow.constant 的 EXCEPTION_HANDLE_* 同值），
# 键为小写形态供大小写不敏感归一。注意：下游 bpmn_workflow 以驼峰常量比较 handle_type，
# 历史上此处 .lower() 后直接存储，导致 defaultOutputs 分支在 IR 注册路径上永不可达。
_CANONICAL_EXCEPTION_HANDLE_TYPES = {
    "interrupt": "interrupt",
    "defaultoutputs": "defaultOutputs",
    "default_outputs": "defaultOutputs",
    "errorbranch": "errorbranch",
    "error_branch": "errorbranch",
}

# HTTP 节点默认输出模板键（snake_case）→ 组件输出键（驼峰）别名，
# 不别名则兜底路径上 End 引用 statusCode/errorMessage 取空。
_HTTP_OUTPUT_KEY_ALIASES = {
    "status_code": "statusCode",
    "error_message": "errorMessage",
}

# 组件 process_inputs 保留键：用户字段平铺到顶层时避让，防覆盖组件读取通道。
# query 与前端禁名清单同口径：用户行叫 query 时平铺出的顶层 query 键组件
# 并不读取（只读 query_parameters），静默忽略不如告警跳过；headers 等同理
_HTTP_RESERVED_INPUT_KEYS = frozenset(
    {"query", "query_parameters", "headers", "authentication", "body", "method", "url"}
)

# 匹配"引号字符串（双/单引号，含转义）"、"{{占位符}}"或"裸 true/false/null 令牌"：
# 前三者整体被第一分支消费，内部内容不受替换影响：
# - {"msg": "true story"} / {'msg': 'true story'} 串内单词不改写（body 允许
#   Python 字面量形态，组件走 ast.literal_eval，单引号串是合法输入）；
# - {{true}} / {{null}} 占位符内裸词是变量名，改写成 {{True}} 后无法按原始
#   key 解析，body 解析失败会被组件静默丢弃。
_JSON_LITERAL_TOKEN_RE = re.compile(
    r'("(?:[^"\\]|\\.)*"'  # 双引号字符串（含转义）
    r"|'(?:[^'\\]|\\.)*'"  # 单引号字符串（含转义）
    r"|\{\{[^{}]*\}\}"  # {{占位符}}整段保护
    r")|\b(true|false|null)\b"
)
_JSON_LITERAL_TO_PYTHON = {"true": "True", "false": "False", "null": "None"}


def _pythonize_json_literals(template: Any) -> Any:
    """把 JSON body 模板中裸写的 true/false/null 改写为 Python 字面量。

    组件以 ast.literal_eval 解析 body 模板（G3）：JSON 小写布尔/null 非法 →
    解析失败返回 {} → 整个 body 静默不发且无告警。body 发出前经 json.dumps
    序列化回 true/false/null，故该预处理不改变线上语义。
    """
    if not isinstance(template, str):
        return template
    return _JSON_LITERAL_TOKEN_RE.sub(
        lambda m: m.group(0) if m.group(1) else _JSON_LITERAL_TO_PYTHON[m.group(2)],
        template,
    )


def _remap_http_inputs_schema(inputs_schema: Any, configs: dict | None) -> Any:
    """重排 EI.http 的 inputs 货架，补齐三个消费缺口：

    - G1：组件读 inputs['query_parameters']，IR 货架键为 query → 改名；
    - G2：组件 {{}} 替换只遍历顶层 inputs，IR 把用户字段挂在 userFields 键下 → 平铺；
    - G4：configs.auth（Java 产出 {scope, headers:{k:v}, query:{k:v}}）无人消费，
      组件自带 authentication 通道未实现 query 域 → 直接并入两个货架；
      用户手配行优先（setdefault），auth 不覆盖用户显式配置。
    """
    if not isinstance(inputs_schema, dict):
        return inputs_schema
    query = inputs_schema.get("query")
    existing_query_parameters = inputs_schema.get("query_parameters")
    headers = inputs_schema.get("headers")
    remapped: dict[str, Any] = {
        # schema 已含 query_parameters（调用方直接给组件形态，
        # 或函数被重复调用）时合并而非重置——末尾兜底循环会因该键已在
        # remapped 中而跳过，重置将丢失已有值。同名键 query（IR 原生货架）优先。
        "query_parameters": {
            **(
                dict(existing_query_parameters)
                if isinstance(existing_query_parameters, dict)
                else {}
            ),
            **(dict(query) if isinstance(query, dict) else {}),
        },
        "headers": dict(headers) if isinstance(headers, dict) else {},
    }
    user_fields = inputs_schema.get("userFields")
    if isinstance(user_fields, dict):
        for key, value in user_fields.items():
            if key in _HTTP_RESERVED_INPUT_KEYS:
                logger.warning(
                    f"EI.http user field {key!r} collides with component reserved "
                    "input key; skipped in inputs remap"
                )
                continue
            remapped[key] = value
    auth = (configs or {}).get("auth")
    if isinstance(auth, dict):
        # auth.headers/auth.query 为真值非 dict 形态（字符串/列表，API 直写或
        # 导入 DSL 畸形数据）时直接 .items() 会 AttributeError 打断整段 IR
        # 转换——按形态甄别：畸形子字段仅跳过合并并告警，用户货架与另一
        # 鉴权域不受影响
        auth_headers = auth.get("headers") or {}
        if not isinstance(auth_headers, dict):
            logger.warning(
                f"EI.http configs.auth.headers 非对象"
                f"（{type(auth_headers).__name__}），跳过合并"
            )
            auth_headers = {}
        for key, value in auth_headers.items():
            remapped["headers"].setdefault(key, value)
        auth_query = auth.get("query") or {}
        if not isinstance(auth_query, dict):
            logger.warning(
                f"EI.http configs.auth.query 非对象"
                f"（{type(auth_query).__name__}），跳过合并"
            )
            auth_query = {}
        for key, value in auth_query.items():
            remapped["query_parameters"].setdefault(key, value)
    for key, value in inputs_schema.items():
        if key not in ("query", "headers", "userFields") and key not in remapped:
            remapped[key] = value
    return remapped


def _synthesize_exception_process(node: dict) -> dict | None:
    """为只写 exceptionEnable/exceptionSuppression 的 EI.http 节点合成 exceptionProcess。

    HTTP 节点前端不产出 exceptionProcess，缺此 fallback 时开启异常处理仍直接
    中断（G5）。合成仅限 EI.http：其他节点类型的
    exceptionProcess 由各自前端产出，缺失时保持既有语义，泛化合成会改变
    HTTP 以外节点的既有异常行为。
    """
    if node.get("type") != "EI.http":
        return None
    configs = node.get("configs") or {}
    # exceptionSuppression 是前端编辑器直绑的 JSON 串：用户清空内容后存 ''，
    # 语义为"开启异常处理 + 空默认输出"，不得按未配置回退 interrupt
    suppression = configs.get("exceptionSuppression")
    if not configs.get("exceptionEnable") or suppression is None:
        return None
    if isinstance(suppression, dict):
        # API 直写形态已是对象：不得再过 json.loads（抛 TypeError 被捕获后
        # 回退空默认输出，用户已配置的兜底值被静默丢弃），直接进别名归一
        default_outputs = suppression
    else:
        try:
            default_outputs = json.loads(suppression) if suppression else {}
        except (TypeError, ValueError):
            logger.warning(
                f"node {node.get('id')} exceptionSuppression 非合法 JSON，"
                "按开启异常处理语义回退空默认输出"
            )
            default_outputs = {}
    if isinstance(default_outputs, dict):
        default_outputs = {
            _HTTP_OUTPUT_KEY_ALIASES.get(key, key): value
            for key, value in default_outputs.items()
        }
    else:
        # 合法 JSON 但非对象（数组/字符串/数字）：异常恢复按 dict 消费
        # （_merge_dicts 对其 .items() 合并），原样透传会 AttributeError
        # 导致恢复失败，按开启异常处理语义回退空默认输出
        logger.warning(
            f"node {node.get('id')} exceptionSuppression 为合法 JSON 但非对象"
            f"（{type(default_outputs).__name__}），回退空默认输出"
        )
        default_outputs = {}
    return {"handleType": "defaultOutputs", "defaultOutputs": default_outputs}


def _parse_exception_config(node: dict) -> ExceptionConfig | None:
    """从 IR 节点的 configs.exceptionProcess 中解析异常处理配置。
    无 exceptionProcess 时尝试 exceptionEnable/exceptionSuppression 合成（见上）。
    """
    ep = (node.get("configs") or {}).get("exceptionProcess")
    if not ep:
        ep = _synthesize_exception_process(node)
    if not ep:
        return None

    from jiuwen.orchestration.flow.constant import (
        DEFAULT_EXECUTION_NODE_TIMEOUT,
        EXCEPTION_HANDLE_INTERRUPT,
    )

    node_type = node.get("type", "")
    # MCP 节点的 outputs_schema 使用类型描述符（如 {"type": "array"}），
    # 不适合作为 get_by_schema 的提取模板。置空后 _post_invoke 跳过 schema 提取，
    # 错误恢复结果（defaultOutputs）直接通过。
    # EI.http 输出为扁平 kv 同款道理：置空让兜底输出键原样通过。
    if node_type in ("jiuwen.mcp", "jiuwen.flowMcp", "EI.http"):
        outputs_schema = {}
    else:
        outputs_schema = _convert_schema(node.get("outputs") or {})

    timeout = ep.get("timeout", DEFAULT_EXECUTION_NODE_TIMEOUT)
    if not isinstance(timeout, (int, float)) or timeout < 0:
        timeout = DEFAULT_EXECUTION_NODE_TIMEOUT

    retry_times = ep.get("retryTimes", 0)
    if not isinstance(retry_times, int) or retry_times < 0:
        retry_times = 0

    handle_type = _CANONICAL_EXCEPTION_HANDLE_TYPES.get(
        str(ep.get("handleType", EXCEPTION_HANDLE_INTERRUPT)).strip().lower(),
        EXCEPTION_HANDLE_INTERRUPT,
    )
    return ExceptionConfig(
        handle_type=handle_type,
        timeout=timeout,
        retry_times=retry_times,
        default_outputs=ep.get("defaultOutputs", {}),
        outputs_schema=outputs_schema,
        _node_type=node_type,
        is_config=True,
    )


def _resolve_branch_condition(
    source_node: dict, source_type: str, branch_id: str
) -> str:
    if "@@" in branch_id:
        parts = branch_id.split("@@")
        if len(parts) == 2:
            source_id = parts[0]
            idx = parts[1].split("_")[1] if "_" in parts[1] else "0"
            if idx == "1":
                return f"${{{source_id}.result}} == '1'"
            return f"${{{source_id}.result}} != '1'"

    if source_type == "jiuwen.branch":
        branch_config = _find_branch_config(source_node, branch_id)
        if branch_config is None:
            return "True"
        return _apply_none_short_circuit(
            _normalize_branch_expression(
                branch_config.get("boolExpression") or "True"
            )
        )
    if source_type == "jiuwen.intentDetection":
        branch_config = _find_branch_config(source_node, branch_id)
        branch_class = _intent_branch_class(branch_config, branch_id)
        return f'${{{source_node.get("id")}.result}} == "{branch_class}"'
    return "True"


def _find_branch_config(source_node: dict, branch_id: str) -> dict | None:
    configs = source_node.get("configs") or {}
    branches = configs.get("branches") or []
    suffix = branch_id.replace(f"{source_node.get('id')}_", "", 1)
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        current_id = str(branch.get("id") or "")
        if current_id == branch_id or current_id == suffix:
            return branch
    return None


def _intent_branch_class(branch_config: dict | None, branch_id: str) -> str:
    raw_id = str((branch_config or {}).get("id") or branch_id)
    match = re.search(r"branch_(\d+)", raw_id)
    if not match:
        return "\u5206\u7c7b0"
    return f"\u5206\u7c7b{match.group(1)}"


def _aggregate_inputs_schema(inputs_schema: dict) -> dict:
    """Aggregate reads group keys from userFields; flatten IR nesting for registration."""
    user_fields = inputs_schema.get("userFields")
    if isinstance(user_fields, dict):
        return dict(user_fields)
    return inputs_schema


def _normalize_list(value: Any) -> list:
    if not value:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _extract_ref_source_id(value: Any) -> str | None:
    """Extract source component ID from a variable reference like ${node_llm.userFields.raw_output}."""
    if (
        not isinstance(value, str)
        or not value.startswith("${")
        or not value.endswith("}")
    ):
        return None
    inner = value[2:-1]
    if not inner or "." not in inner:
        return None
    return inner.split(".")[0]


def _split_inputs_schema_by_source(
    schema: dict, stream_source_ids: set[str]
) -> tuple[dict | None, dict | None]:
    """Split input schema into batch and stream parts based on referenced source component type.

    Leaf fields referencing stream source components go to stream_schema.
    Others go to batch_schema.  This avoids duplicate keys between
    inputs_schema and stream_inputs_schema validation.

    Returns (batch_schema_or_None, stream_schema_or_None).
    """
    batch_schema: dict = {}
    stream_schema: dict = {}
    for category, fields in schema.items():
        if not isinstance(fields, dict):
            batch_schema[category] = fields
            continue
        batch_fields: dict = {}
        stream_fields: dict = {}
        for field_name, value in fields.items():
            source_id = _extract_ref_source_id(value)
            if source_id is not None and source_id in stream_source_ids:
                stream_fields[field_name] = value
            else:
                batch_fields[field_name] = value
        if batch_fields:
            batch_schema[category] = batch_fields
        if stream_fields:
            stream_schema[category] = stream_fields
    return (batch_schema or None), (stream_schema or None)


def _rewrite_stream_schema_refs(
    schema: dict, source_to_done: dict[str, str]
) -> dict:
    """Rewrite ${source_id.field} refs to use _parallel_done node IDs.

    In parallel joins the stream producer is the _parallel_done node, not the
    original source.  StreamProcessor routes chunks by producer_id, so schema
    refs must point to the _parallel_done node for value resolution.
    """
    if not isinstance(schema, dict) or not source_to_done:
        return schema
    result: dict = {}
    for key, value in schema.items():
        if isinstance(value, dict):
            result[key] = _rewrite_stream_schema_refs(value, source_to_done)
        else:
            source_id = _extract_ref_source_id(value) if isinstance(value, str) else None
            if source_id and source_id in source_to_done:
                inner = value[2:-1]
                result[key] = "${" + source_to_done[source_id] + inner[len(source_id):] + "}"
            else:
                result[key] = value
    return result


def _convert_schema(value: Any) -> Any:
    if isinstance(value, dict):
        converted = {key: _convert_schema(item) for key, item in value.items()}
        if str(converted.get("sourceType") or "").lower() == "reference" and isinstance(
            converted.get("value"), str
        ):
            converted["value"] = _convert_reference_value(converted["value"])
        return converted
    if isinstance(value, list):
        converted_items = [_convert_schema(item) for item in value]
        compacted = _compact_named_input_items(converted_items)
        if compacted is not None:
            return compacted
        return converted_items
    if isinstance(value, str):
        return _convert_string_schema(value)
    return value


def _convert_string_schema(value: str) -> str:
    # If value already looks like a ref path (starts with ${), preserve it
    # _convert_reference_value would strip the ${} wrapper and break is_ref_path checks
    if value.startswith("${") and value.endswith("}"):
        return value
    match = _REFERENCE_PATTERN.match(value)
    if match:
        return _convert_reference_value(match.group(1))
    if "{" not in value or "}" not in value:
        return value
    return _REFERENCE_TOKEN_PATTERN.sub(
        lambda item: _convert_reference_value(item.group(1)),
        value,
    )


def _convert_reference_value(reference: str) -> str:
    normalized_path = _normalize_reference_path(reference)
    if normalized_path.startswith("${") and normalized_path.endswith("}"):
        return normalized_path
    return "${" + normalized_path + "}"


def _normalize_reference_path(reference: str) -> str:
    parts = [segment.strip() for segment in str(reference).split(".")]
    normalized_parts = [
        _REFERENCE_ALIASES.get(segment, segment) for segment in parts if segment
    ]
    return ".".join(normalized_parts)


def _iter_reference_paths(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _iter_reference_paths(item)
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_reference_paths(item)
        return
    if not isinstance(value, str):
        return
    open_match = _OPEN_REFERENCE_PATTERN.match(value)
    if open_match:
        yield _normalize_reference_path(open_match.group(1))
        return
    exact_match = _REFERENCE_PATTERN.match(value)
    if exact_match:
        yield _normalize_reference_path(exact_match.group(1))
        return
    for match in _OPEN_REFERENCE_TOKEN_PATTERN.finditer(value):
        yield _normalize_reference_path(match.group(1))
    for match in _REFERENCE_TOKEN_PATTERN.finditer(value):
        yield _normalize_reference_path(match.group(1))


def _resolve_start_input_name(reference_path: str) -> str | None:
    normalized = _normalize_reference_path(reference_path)
    if normalized in {"query", "sys", "memory", "conversationHistory"}:
        return normalized
    if normalized.startswith("start.userFields."):
        return normalized.split(".", 2)[-1] or None
    if normalized.startswith("start.systemFields."):
        field_name = normalized.split(".", 2)[-1]
        if field_name == "query":
            return "query"
        if field_name == "sys":
            return "sys"
        if field_name == "conversationHistory":
            return "conversationHistory"
        return field_name or None
    return normalized.split(".", 1)[0] or None


def _normalize_branch_expression(expression: str) -> str:
    converted = _convert_string_schema(expression)
    converted = converted.replace("&&", " and ").replace("||", " or ")
    converted = _NEGATION_PATTERN.sub(" not ", converted)
    return " ".join(converted.split())


_LENGTH_COMPARE_PATTERN = re.compile(
    r"length\((\$\{[^{}]+\})\)\s*(<=|>=|<|>)\s*(-?\d+(?:\.\d+)?)"
)


def _apply_none_short_circuit(expression: str) -> str:
    """对 length(${ref}) 大小比较加 None 短路，对齐商用版 None 走 default 的语义。

    openjiuwen core 的 _safe_len(None) 返回 0，导致 `length(None) <= 0`
    求值为 True 而误走 if 分支；商用版 jiuwen 层对 None 参与比较
    （除 ==/!=）直接判定失败。此处改写为
    `(not (${ref} is None) and length(${ref}) <= 0)`，None 时条件为
    False 走 default，非 None 值行为不变。core 的 _safe_len 对 None
    返回 0 不抛错，因此 and 组合即使非短路求值也不会报错。
    """
    if not expression:
        return expression

    def _repl(match: re.Match) -> str:
        ref = match.group(1)
        return "(not ({} is None) and {})".format(ref, match.group(0))

    return _LENGTH_COMPARE_PATTERN.sub(_repl, expression)


def _compact_named_input_items(items: list[Any]) -> dict[str, Any] | None:
    if not items or not all(isinstance(item, dict) for item in items):
        return None
    compacted: dict[str, Any] = {}
    for item in items:
        field_name = item.get("name") or item.get("id") or item.get("fieldName")
        if not field_name:
            return None
        if "value" in item:
            compacted[str(field_name)] = item["value"]
            continue
        if "default" in item:
            compacted[str(field_name)] = item["default"]
            continue
        return None
    return compacted

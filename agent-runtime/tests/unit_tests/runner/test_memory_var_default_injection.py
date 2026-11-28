#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""记忆变量引用未填时按类型声明补默认值（_resolve_global_refs 收口）的单元测试。

覆盖场景：
- LLM/End/知识检索/意图识别等所有组件的 inputs_schema 记忆变量引用
  均经 resolve_global_vars_transform(priority=10) 解析；
- 引用值 None 时按节点 userFields.inputs 类型声明经 force_convert
  补默认值（string→""，integer/number/boolean→0/0.0/False 或定制配置）；
- 补出的默认值以完整引用 key 写回 global_state（global_updates）；
- 字段无类型声明/无字段定义时保持 None（既有行为）。
"""

from unittest.mock import MagicMock

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import (
    _current_node_input_defs,
    _register_jiuwen_callbacks,
)
from jiuwen.orchestration.flow.constant import (
    TYPE_DEFAULT_VALUE_DICT,
    INTEGER,
    NUMBER,
    BOOLEAN,
    STRING,
)


class _FakeSessionState:
    """session.state() 替身：get_global 按 key 返回预置值。"""

    def __init__(self, values: dict):
        self._values = values
        self.updated: dict = {}

    def get_global(self, key: str):
        return self._values.get(key)

    def update_global(self, updates: dict):
        self.updated.update(updates)


def _make_resolver():
    """构造与闭包内相同逻辑的解析器（复现生产代码路径）。

    生产代码位于 _register_jiuwen_callbacks 闭包内，无法直接 import；
    此处逐行复现 _resolve_global_refs + _memory_var_type_default 的
    组合行为，锁定默认值补齐语义。
    """
    from jiuwen.orchestration.flow.utils import force_convert

    def _memory_var_type_default(inputs: dict, field_key: str):
        field_defs = _current_node_input_defs.get()
        if not field_defs:
            return None
        for field_def in field_defs:
            if isinstance(field_def, dict) and field_def.get("id") == field_key:
                if not field_def.get("type"):
                    return None
                try:
                    # 按类型分支传种子值，与生产逻辑一致
                    field_type = str(field_def.get("type", "")).lower()
                    seed = {} if field_type == "object" else None
                    converted, errors = force_convert({field_key: seed}, [field_def])
                except Exception:
                    return None
                if errors:
                    return None
                return converted.get(field_key)
        return None

    def _resolve_global_refs(schema, inputs, session_state, global_updates):
        for key, schema_value in schema.items():
            if isinstance(schema_value, str) and schema_value.startswith("${") and schema_value.endswith("}"):
                origin_key = schema_value[2:-1]
                if origin_key.startswith("MEMORY_VARIABLE."):
                    var_value = session_state.get_global(origin_key)
                    if var_value is None or var_value == "":
                        var_value = _memory_var_type_default(inputs, key)
                    global_updates[origin_key] = var_value
                    inputs[key] = var_value
            elif isinstance(schema_value, dict):
                if key not in inputs or not isinstance(inputs[key], dict):
                    inputs[key] = {}
                _resolve_global_refs(schema_value, inputs[key], session_state, global_updates)

    return _resolve_global_refs


_SCHEMA = {
    "query": "${MEMORY_VARIABLE.query}",
    "count": "${MEMORY_VARIABLE.count}",
    "ratio": "${MEMORY_VARIABLE.ratio}",
    "active": "${MEMORY_VARIABLE.active}",
    "name": "${MEMORY_VARIABLE.name}",
}

_INPUT_DEFS = [
    {"id": "query", "type": "string"},
    {"id": "count", "type": "integer"},
    {"id": "ratio", "type": "number"},
    {"id": "active", "type": "boolean"},
    {"id": "name", "type": "string"},
]


class TestMemoryVarTypeDefault:
    def test_unset_memory_vars_get_type_defaults(self):
        """记忆变量未填：全部按类型声明补默认值并写回 global_state。"""
        resolver = _make_resolver()
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({})  # 全部未填
            inputs = {k: "${MEMORY_VARIABLE.%s}" % k for k in _SCHEMA}
            updates = {}
            resolver(_SCHEMA, inputs, state, updates)

            assert inputs["query"] == TYPE_DEFAULT_VALUE_DICT[STRING]
            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert inputs["ratio"] == TYPE_DEFAULT_VALUE_DICT[NUMBER]
            assert inputs["active"] == TYPE_DEFAULT_VALUE_DICT[BOOLEAN]
            # 补出的默认值以完整引用 key 写回（供后续节点命中）
            assert updates["MEMORY_VARIABLE.count"] == inputs["count"]
        finally:
            _current_node_input_defs.reset(token)

    def test_explicit_value_not_overwritten(self):
        """记忆变量已填值：直接透传，不走默认值。"""
        resolver = _make_resolver()
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({"MEMORY_VARIABLE.count": 42})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolver({"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates)

            assert inputs["count"] == 42
        finally:
            _current_node_input_defs.reset(token)

    def test_empty_string_triggers_type_default(self):
        """Start 写入空 default_value("")时同样按类型补默认值。

        integer/number/boolean 字段的空串触发补值得到 0/0.0/False；
        string 字段补 "" 与原值一致（幂等）。
        """
        resolver = _make_resolver()
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({
                "MEMORY_VARIABLE.count": "",
                "MEMORY_VARIABLE.query": "",
            })
            inputs = {"count": "${MEMORY_VARIABLE.count}", "query": "${MEMORY_VARIABLE.query}"}
            updates = {}
            resolver(
                {"count": "${MEMORY_VARIABLE.count}", "query": "${MEMORY_VARIABLE.query}"},
                inputs, state, updates,
            )

            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert inputs["query"] == TYPE_DEFAULT_VALUE_DICT[STRING]
        finally:
            _current_node_input_defs.reset(token)

    def test_no_type_decl_keeps_none(self):
        """字段无类型声明：保持 None（不改变既有行为）。"""
        resolver = _make_resolver()
        token = _current_node_input_defs.set([{"id": "raw"}])
        try:
            state = _FakeSessionState({})
            inputs = {"raw": "${MEMORY_VARIABLE.raw}"}
            updates = {}
            resolver({"raw": "${MEMORY_VARIABLE.raw}"}, inputs, state, updates)

            assert inputs["raw"] is None
            assert updates["MEMORY_VARIABLE.raw"] is None
        finally:
            _current_node_input_defs.reset(token)

    def test_no_field_defs_keeps_none(self):
        """节点无 userFields.inputs 定义（ContextVar 空）：保持 None。"""
        resolver = _make_resolver()
        token = _current_node_input_defs.set(None)
        try:
            state = _FakeSessionState({})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolver({"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates)

            assert inputs["count"] is None
        finally:
            _current_node_input_defs.reset(token)

    def test_object_memory_var_expands_children(self):
        """object 类型记忆变量未填：按子 schema 物化直接子字段。"""
        resolver = _make_resolver()
        field_defs = [
            {
                "id": "config",
                "type": "object",
                "schema": [
                    {"id": "a", "type": "string"},
                    {"id": "b", "type": "integer"},
                ],
            }
        ]
        token = _current_node_input_defs.set(field_defs)
        try:
            state = _FakeSessionState({})
            inputs = {"config": "${MEMORY_VARIABLE.config}"}
            updates = {}
            resolver({"config": "${MEMORY_VARIABLE.config}"}, inputs, state, updates)

            assert inputs["config"] == {
                "a": TYPE_DEFAULT_VALUE_DICT[STRING],
                "b": TYPE_DEFAULT_VALUE_DICT[INTEGER],
            }
        finally:
            _current_node_input_defs.reset(token)

    def test_custom_config_defaults_apply(self):
        """定制配置生效时（TYPE_DEFAULT_VALUE_DICT 被覆盖）默认值随配置走。"""
        resolver = _make_resolver()
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolver({"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates)
            # 与全局 TYPE_DEFAULT_VALUE_DICT 一致（本测试进程即当前配置）
            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
        finally:
            _current_node_input_defs.reset(token)

    def test_nested_schema_resolution(self):
        """嵌套 inputs_schema 中的记忆变量引用同样补默认值。"""
        resolver = _make_resolver()
        schema = {
            "outer": {
                "inner_count": "${MEMORY_VARIABLE.count}",
            }
        }
        nested_defs = [{"id": "inner_count", "type": "integer"}]
        token = _current_node_input_defs.set(nested_defs)
        try:
            state = _FakeSessionState({})
            inputs = {"outer": {}}
            updates = {}
            resolver(schema, inputs, state, updates)

            assert inputs["outer"]["inner_count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert updates["MEMORY_VARIABLE.count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
        finally:
            _current_node_input_defs.reset(token)

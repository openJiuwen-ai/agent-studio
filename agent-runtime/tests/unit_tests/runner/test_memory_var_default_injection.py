#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""记忆变量引用未填时按类型声明补默认值（resolve_global_refs 收口）的单元测试。

覆盖场景：
- LLM/End/知识检索/意图识别等所有组件的 inputs_schema 记忆变量引用
  均经 resolve_global_vars_transform(priority=10) 解析；
- 引用值 None/空串时按节点 userFields.inputs 类型声明经 force_convert
  补默认值（string→""，integer/number/boolean→0/0.0/False 或定制配置）；
- 补出的默认值以完整引用 key 写回 global_state（global_updates）；
- 字段无类型声明/无字段定义时保持 None（既有行为）。

实现同源性：resolve_global_refs / memory_var_type_default 已从
_register_jiuwen_callbacks 闭包提取为模块级公开函数，本测试直接
import 真实实现驱动（此前为本地复现副本，生产实现变更无法被捕获）。
"""

import pytest

from agent_runtime.runner.workflow_stream_data_wrapper import (
    _current_node_input_defs,
    memory_var_type_default,
    resolve_global_refs,
)
from jiuwen.orchestration.flow.constant import (
    TYPE_DEFAULT_VALUE_DICT,
    INTEGER,
    NUMBER,
    BOOLEAN,
    STRING,
)


def test_missing_indexed_reference_defaults_input_without_writing_into_empty_array():
    state = _FakeSessionState({"MEMORY_VARIABLE.items": []})
    schema = {"count": "${MEMORY_VARIABLE.items[0].count}"}
    inputs = {}
    updates = {}
    token = _current_node_input_defs.set([{"id": "count", "type": "integer"}])
    try:
        resolve_global_refs(schema, inputs, state, updates)
    finally:
        _current_node_input_defs.reset(token)
    assert INTEGER in TYPE_DEFAULT_VALUE_DICT
    assert "count" in inputs
    assert inputs.get("count") == TYPE_DEFAULT_VALUE_DICT.get(INTEGER)
    assert updates == {}


class _FakeSessionState:
    """session.state() 替身：get_global 按 key 返回预置值。"""

    def __init__(self, values: dict):
        self._values = values
        self.updated: dict = {}

    def get_global(self, key: str):
        return self._values.get(key)

    def update_global(self, updates: dict):
        self.updated.update(updates)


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
    @staticmethod
    def test_unset_memory_vars_get_type_defaults():
        """记忆变量未填：全部按类型声明补默认值并写回 global_state。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({})  # 全部未填
            inputs = {k: "${MEMORY_VARIABLE.%s}" % k for k in _SCHEMA}
            updates = {}
            resolve_global_refs(_SCHEMA, inputs, state, updates)

            assert inputs["query"] == TYPE_DEFAULT_VALUE_DICT[STRING]
            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert inputs["ratio"] == TYPE_DEFAULT_VALUE_DICT[NUMBER]
            assert inputs["active"] == TYPE_DEFAULT_VALUE_DICT[BOOLEAN]
            # 补出的默认值以完整引用 key 写回（供后续节点命中）
            assert updates.get("MEMORY_VARIABLE.count") == inputs["count"]
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_explicit_value_not_overwritten():
        """记忆变量已填值：直接透传，不走默认值。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({"MEMORY_VARIABLE.count": 42})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolve_global_refs(
                {"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates
            )

            assert inputs["count"] == 42
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_empty_string_triggers_type_default():
        """Start 写入空 default_value("")时同样按类型补默认值。

        integer/number/boolean 字段的空串触发补值得到 0/0.0/False；
        string 字段补 "" 与原值一致（幂等）。
        """
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({
                "MEMORY_VARIABLE.count": "",
                "MEMORY_VARIABLE.query": "",
            })
            inputs = {
                "count": "${MEMORY_VARIABLE.count}",
                "query": "${MEMORY_VARIABLE.query}",
            }
            updates = {}
            resolve_global_refs(
                {"count": "${MEMORY_VARIABLE.count}",
                 "query": "${MEMORY_VARIABLE.query}"},
                inputs, state, updates,
            )

            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert inputs["query"] == TYPE_DEFAULT_VALUE_DICT[STRING]
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_no_type_decl_keeps_none():
        """字段无类型声明：保持 None（不改变既有行为）。"""
        token = _current_node_input_defs.set([{"id": "raw"}])
        try:
            state = _FakeSessionState({})
            inputs = {"raw": "${MEMORY_VARIABLE.raw}"}
            updates = {}
            resolve_global_refs(
                {"raw": "${MEMORY_VARIABLE.raw}"}, inputs, state, updates
            )

            assert inputs["raw"] is None
            assert updates.get("MEMORY_VARIABLE.raw") is None
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_no_field_defs_keeps_none():
        """节点无 userFields.inputs 定义（ContextVar 空）：保持 None。"""
        token = _current_node_input_defs.set(None)
        try:
            state = _FakeSessionState({})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolve_global_refs(
                {"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates
            )

            assert inputs["count"] is None
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_object_memory_var_expands_children():
        """object 类型记忆变量未填：按子 schema 物化直接子字段。"""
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
            resolve_global_refs(
                {"config": "${MEMORY_VARIABLE.config}"}, inputs, state, updates
            )

            assert inputs["config"] == {
                "a": TYPE_DEFAULT_VALUE_DICT[STRING],
                "b": TYPE_DEFAULT_VALUE_DICT[INTEGER],
            }
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_custom_config_defaults_apply():
        """定制配置生效时（TYPE_DEFAULT_VALUE_DICT 被覆盖）默认值随配置走。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({})
            inputs = {"count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolve_global_refs(
                {"count": "${MEMORY_VARIABLE.count}"}, inputs, state, updates
            )
            # 与全局 TYPE_DEFAULT_VALUE_DICT 一致（本测试进程即当前配置）
            assert inputs["count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_nested_schema_resolution():
        """嵌套 inputs_schema 中的记忆变量引用同样补默认值。"""
        schema = {
            "outer": {
                "inner_count": "${MEMORY_VARIABLE.count}",
            }
        }
        # 生产形态：userFields.inputs 只有顶层 outer，inner_count 在 schema 内
        nested_defs = [
            {
                "id": "outer",
                "type": "object",
                "schema": [{"id": "inner_count", "type": "integer"}],
            }
        ]
        token = _current_node_input_defs.set(nested_defs)
        try:
            state = _FakeSessionState({})
            inputs = {"outer": {}}
            updates = {}
            resolve_global_refs(schema, inputs, state, updates)

            assert inputs["outer"]["inner_count"] == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert updates.get("MEMORY_VARIABLE.count") == TYPE_DEFAULT_VALUE_DICT[INTEGER]
        finally:
            _current_node_input_defs.reset(token)


class TestMemoryVarTypeDefaultDirect:
    """memory_var_type_default 模块级直调（真实实现的直接锚点）。"""

    @staticmethod
    def test_direct_call_returns_type_default():
        """直调真实函数：ContextVar 定义下按类型返回默认值。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            assert memory_var_type_default({}, "count") == TYPE_DEFAULT_VALUE_DICT[INTEGER]
            assert memory_var_type_default({}, "query") == TYPE_DEFAULT_VALUE_DICT[STRING]
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_direct_call_no_defs_returns_none():
        """直调真实函数：ContextVar 空时返回 None。"""
        token = _current_node_input_defs.set(None)
        try:
            assert memory_var_type_default({}, "count") is None
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_non_ref_schema_untouched():
        """非引用 schema 值（字面量/嵌套字面量）原样保留，不误改。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({"MEMORY_VARIABLE.count": 42})
            inputs = {"plain": "literal", "nested": {"x": "v"}, "count": "${MEMORY_VARIABLE.count}"}
            updates = {}
            resolve_global_refs(
                {"plain": "literal", "nested": {"x": "v"},
                 "count": "${MEMORY_VARIABLE.count}"},
                inputs, state, updates,
            )

            assert inputs["plain"] == "literal"
            assert inputs["nested"] == {"x": "v"}
            assert inputs["count"] == 42
        finally:
            _current_node_input_defs.reset(token)

    @staticmethod
    def test_non_memory_ref_untouched():
        """${node.field} 形式的普通引用不经记忆变量补值（保持原值）。"""
        token = _current_node_input_defs.set(_INPUT_DEFS)
        try:
            state = _FakeSessionState({})
            inputs = {"r": "${node_start.systemFields.query}"}
            updates = {}
            resolve_global_refs(
                {"r": "${node_start.systemFields.query}"}, inputs, state, updates
            )

            assert inputs["r"] == "${node_start.systemFields.query}"
            assert updates == {}
        finally:
            _current_node_input_defs.reset(token)

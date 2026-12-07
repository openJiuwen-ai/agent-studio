#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# 白盒断言：调试 trace 事件的生成入口是 WorkflowStreamDataWrapper 的
# 受保护方法 _convert_trace_schema_to_stream_data，无公开入口可触发，
# 断言必须直接调用该方法，故按测试需要豁免受保护成员访问检查。
# pylint: disable=protected-access
"""调试面板 inputs 数值回显的单元测试。

前端 JSON 阅读器以 String(value) 渲染数字（float 0.0 → "0"），因此
调试 trace 的 inputs 展示副本需把 number/integer/boolean 声明下的标量
值转成字符串（"0.0"/"0"/"False"），才能与声明类型/旧架构字符串形态
一致。覆盖场景：

- userFields/systemFields 分组结构下按字段定义转换；
- number → "0.0"；integer → "0"；boolean → "False"；string 保持原值；
- object 子字段按 schema 递归转换；
- array 元素按 schema 转换；
- 无变化时返回原对象（不产生多余拷贝，payload 不被修改）；
- _convert_trace_schema_to_stream_data 产出的调试事件带字符串回显。
"""

from copy import deepcopy
from math import isclose
from types import SimpleNamespace

from agent_runtime.runner.workflow_stream_data_wrapper import (
    WorkflowStreamDataWrapper,
    _stringify_debug_display_inputs,
)

NODE_DEF = {
    "node_name": "大模型",
    "node_type": "LLM",
    "configs": {
        "userFields": {
            "inputs": [
                {"id": "a", "type": "string"},
                {"id": "b", "type": "integer"},
                {"id": "c", "type": "number"},
                {"id": "d", "type": "boolean"},
                {
                    "id": "e",
                    "type": "object",
                    "schema": [
                        {"id": "a", "type": "string"},
                        {"id": "b", "type": "integer"},
                        {"id": "c", "type": "number"},
                        {"id": "d", "type": "boolean"},
                    ],
                },
                {"id": "f", "type": "array", "schema": {"id": "", "type": "string"}},
            ],
            "outputs": [],
        },
        "systemFields": {"inputs": [], "outputs": []},
    },
}

GROUPED_INPUTS = {
    "userFields": {
        "a": "",
        "b": 0,
        "c": 0.0,
        "d": False,
        "e": {"a": "", "b": 0, "c": 0.0, "d": False},
        "f": [],
        "query": "123123123",
    },
    "systemFields": {},
}

# Start 节点的记忆变量声明在 preDefinedFields（id == "memory"）中，
# userFields 只包含用户输入参数
START_NODE_DEF = {
    "node_name": "开始",
    "node_type": "jiuwen.start",
    "configs": {
        "userFields": {
            "inputs": [{"id": "query", "type": "string"}],
            "outputs": [],
        },
        "systemFields": {"inputs": [], "outputs": []},
        "preDefinedFields": {
            "inputs": [
                {
                    "id": "memory",
                    "type": "object",
                    "schema": [
                        {"id": "b", "type": "integer"},
                        {"id": "c", "type": "number"},
                        {"id": "d", "type": "boolean"},
                    ],
                }
            ]
        },
    },
}


def test_scalar_fields_stringified_in_grouped_inputs():
    """number/integer/boolean（含 object 子字段）回显为字符串，string 保持原值。"""
    result = _stringify_debug_display_inputs(GROUPED_INPUTS, NODE_DEF)

    target = result["userFields"]
    assert target["c"] == "0.0"
    assert target["b"] == "0"
    assert target["d"] == "False"
    assert target["e"] == {"a": "", "b": "0", "c": "0.0", "d": "False"}
    assert target["a"] == ""
    assert target["f"] == []
    assert target["query"] == "123123123"
    assert result["systemFields"] == {}

    # 仅生成展示副本，原始数据不被修改
    assert isclose(GROUPED_INPUTS["userFields"]["c"], 0.0)
    assert GROUPED_INPUTS["userFields"]["b"] == 0
    assert isclose(GROUPED_INPUTS["userFields"]["e"]["c"], 0.0)
    assert GROUPED_INPUTS["userFields"]["e"]["d"] is False


def test_number_declared_int_value_gains_decimal():
    """number 声明下的 int 值（前端未填输入框上报 0）回显为 "0.0"。"""
    node_def = {
        "configs": {"userFields": {"inputs": [{"id": "n", "type": "number"}]}}
    }
    inputs = {"userFields": {"n": 0}}

    result = _stringify_debug_display_inputs(inputs, node_def)

    assert result["userFields"]["n"] == "0.0"
    # 原始数据保持 int
    assert inputs["userFields"]["n"] == 0


def test_number_declared_bool_not_converted():
    """bool 不是合法 number 值，不参与转换（保原值由上游兜底）。"""
    node_def = {
        "configs": {"userFields": {"inputs": [{"id": "n", "type": "number"}]}}
    }
    inputs = {"userFields": {"n": True}}

    assert _stringify_debug_display_inputs(inputs, node_def)["userFields"]["n"] is True


def test_array_number_elements_stringified():
    """array 元素按 schema 声明为 number 时逐个字符串化。"""
    node_def = {
        "configs": {
            "userFields": {
                "inputs": [
                    {
                        "id": "nums",
                        "type": "array",
                        "schema": {"id": "", "type": "number"},
                    }
                ]
            }
        }
    }
    inputs = {"userFields": {"nums": [0.0, 1.5, 2]}}

    result = _stringify_debug_display_inputs(inputs, node_def)

    assert result["userFields"]["nums"] == ["0.0", "1.5", "2.0"]


def test_unchanged_inputs_return_same_object():
    """没有需要转换的字段时返回原对象，避免多余拷贝。"""
    inputs = {"userFields": {"a": "text", "query": "hello"}}

    assert _stringify_debug_display_inputs(inputs, NODE_DEF) is inputs


def test_flat_inputs_shape_supported():
    """扁平输入（旧 trace 形态）按 userFields 定义匹配顶层 key。"""
    inputs = {"a": "", "b": 0, "c": 0.0, "d": False, "other": 7.0}

    result = _stringify_debug_display_inputs(inputs, NODE_DEF)

    assert result["c"] == "0.0"
    assert result["b"] == "0"
    assert result["d"] == "False"
    # 无字段定义的 key 原样保留
    assert isclose(result["other"], 7.0)


def test_start_global_variables_stringified():
    """Start 节点记忆变量挂在 global_variables 下时按 memory 声明转换。"""
    inputs = {
        "query": "hello",
        "global_variables": {"b": 0, "c": 0.0, "d": False, "userId": "u-1"},
    }

    result = _stringify_debug_display_inputs(inputs, START_NODE_DEF)

    global_vars = result["global_variables"]
    assert global_vars["b"] == "0"
    assert global_vars["c"] == "0.0"
    assert global_vars["d"] == "False"
    assert global_vars["userId"] == "u-1"
    assert result["query"] == "hello"
    # 原始数据保持类型化数值
    assert isclose(inputs["global_variables"]["c"], 0.0)
    assert inputs["global_variables"]["b"] == 0


def test_start_memory_definition_takes_precedence():
    """memory 声明优先于 userFields：同名字段按记忆变量类型转换。"""
    node_def = {
        "configs": {
            # userFields 把 c 声明为 string，memory 声明为 number
            "userFields": {"inputs": [{"id": "c", "type": "string"}]},
            "preDefinedFields": {
                "inputs": [
                    {
                        "id": "memory",
                        "type": "object",
                        "schema": [{"id": "c", "type": "number"}],
                    }
                ]
            },
        }
    }
    inputs = {"global_variables": {"c": 0.0}}

    result = _stringify_debug_display_inputs(inputs, node_def)

    assert result["global_variables"]["c"] == "0.0"


def test_start_global_variables_falls_back_to_user_fields():
    """节点定义无 preDefinedFields 时回退 userFields 声明（旧 trace 兼容）。"""
    inputs = {"query": "hello", "global_variables": {"c": 0.0}}

    result = _stringify_debug_display_inputs(inputs, NODE_DEF)

    assert result["global_variables"]["c"] == "0.0"


def test_missing_node_def_returns_inputs_unchanged():
    """节点定义缺失时不做转换。"""
    assert _stringify_debug_display_inputs(GROUPED_INPUTS, {}) is GROUPED_INPUTS
    assert _stringify_debug_display_inputs(GROUPED_INPUTS, None) is GROUPED_INPUTS


def test_trace_event_preserves_input_types_and_provides_display_values():
    wrapper = WorkflowStreamDataWrapper(
        execution_id="exec-1",
        is_debug=True,
        conversation_id="conv-1",
        node_id_to_name={"wf-1": {"node_llm": NODE_DEF}},
    )
    payload = {
        "status": "finish",
        "componentId": "node_llm",
        "workflowId": "wf-1",
        "componentName": "大模型",
        "componentType": "LLMChain",
        "inputs": deepcopy(GROUPED_INPUTS),
        "outputs": {},
    }
    payload["inputs"]["userFields"]["a"] = "0"

    event = wrapper._convert_trace_schema_to_stream_data(
        SimpleNamespace(payload=payload)
    )

    data = event["data"]
    actual = data["inputs"]["userFields"]
    assert actual["a"] == "0"
    assert isinstance(actual["c"], float)
    assert actual["b"] == 0
    assert actual["d"] is False
    assert isinstance(actual["e"]["c"], float)
    shown = data["metaData"]["display_inputs"]["userFields"]
    assert shown["c"] == "0.0"
    assert shown["b"] == "0"
    assert shown["d"] == "False"
    assert shown["e"]["c"] == "0.0"
    # trace payload 本身保持类型化数值（仅展示副本被转换）
    assert payload["inputs"]["userFields"]["c"] == 0.0


def test_workflow_id_miss_falls_back_to_component_id_with_node_def():
    """workflowId 未命中时按 componentId 跨工作流回退，节点定义也要取回。

    否则 name 虽能回退，但 node_def 仍为空，display_inputs 缺失，
    调试面板退回未字符串化的原始 inputs。
    """
    wrapper = WorkflowStreamDataWrapper(
        execution_id="exec-1",
        is_debug=True,
        conversation_id="conv-1",
        node_id_to_name={"wf-1": {"node_llm": NODE_DEF}},
    )
    payload = {
        "status": "finish",
        "componentId": "node_llm",
        "workflowId": "wf-unknown",
        "componentName": "",
        "componentType": "LLMChain",
        "inputs": deepcopy(GROUPED_INPUTS),
        "outputs": {},
    }

    event = wrapper._convert_trace_schema_to_stream_data(
        SimpleNamespace(payload=payload)
    )

    data = event["data"]
    assert data["componentName"] == "大模型"
    shown = data["metaData"]["display_inputs"]["userFields"]
    assert shown["c"] == "0.0"
    assert shown["b"] == "0"

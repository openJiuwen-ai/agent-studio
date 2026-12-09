# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""ToolFormatter._filter_visible_parameters 必填参数提升与 JSON Schema 规范化测试。"""

import copy

from jiuwen.controller.utils.utils import ToolFormatter, WorkspaceUtils

_filter_visible_parameters = getattr(ToolFormatter, "_filter_visible_parameters")


def _assert_no_invalid_schema_keys(node):
    """递归校验任意层级均不残留布尔型 required 与非标准 visible 键。"""
    if not isinstance(node, dict):
        return
    assert "visible" not in node
    assert not isinstance(node.get("required"), bool)
    props = node.get("properties")
    if isinstance(props, dict):
        for prop in props.values():
            _assert_no_invalid_schema_keys(prop)
    items = node.get("items")
    if isinstance(items, dict):
        _assert_no_invalid_schema_keys(items)


def test_hoists_boolean_required_and_strips_non_standard_keys():
    """字段级 required: true 应提升到顶层 required 数组，并移除字段级布尔 required 和 visible。"""
    wf_info = {
        "name": "travel_query",
        "description": "旅游查询",
        "arguments": None,
        "parameters": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "城市",
                    "required": True,
                    "visible": True,
                },
                "days": {
                    "type": "integer",
                    "description": "天数",
                    "required": False,
                    "visible": True,
                },
                "secret": {
                    "type": "string",
                    "description": "隐藏参数",
                    "required": True,
                    "visible": False,
                },
            },
            "required": [],
        },
    }
    snapshot = copy.deepcopy(wf_info)

    filtered = _filter_visible_parameters(wf_info)

    # 不修改上游原始 dict
    assert wf_info == snapshot
    params = filtered["parameters"]
    assert params["required"] == ["city"]
    assert set(params["properties"].keys()) == {"city", "days"}
    _assert_no_invalid_schema_keys(params)


def test_preserves_nested_object_required_list_and_normalizes_nested_booleans():
    """不得误删嵌套 object 合法的 list 类型 required，同时递归提升嵌套（含省略 type）字段的布尔 required。"""
    wf_info = {
        "name": "nested_wf",
        "description": "嵌套工作流",
        "parameters": {
            "type": "object",
            "properties": {
                "std_obj": {
                    "type": "object",
                    "description": "已有标准 required 数组",
                    "properties": {
                        "a": {"type": "string"},
                        "b": {"type": "string"},
                    },
                    "required": ["a"],
                },
                "bool_obj": {
                    "type": "object",
                    "description": "来自 get_workflow_params 的嵌套对象",
                    "required": True,
                    "properties": {
                        "keyword": {"type": "string", "required": True},
                        "limit": {"type": "integer", "required": False},
                    },
                },
                "implicit_obj": {
                    "description": "省略显式 type 的对象 schema",
                    "required": True,
                    "properties": {
                        "code": {"type": "string", "required": True, "visible": True},
                    },
                },
            },
            "required": ["std_obj"],
        },
    }

    filtered = _filter_visible_parameters(wf_info)
    params = filtered["parameters"]

    assert params["required"] == ["std_obj", "bool_obj", "implicit_obj"]
    assert params["properties"]["std_obj"]["required"] == ["a"]
    assert params["properties"]["bool_obj"]["required"] == ["keyword"]
    assert params["properties"]["implicit_obj"]["required"] == ["code"]
    _assert_no_invalid_schema_keys(params)


def test_normalizes_array_items_nested_object_schema():
    """array.items 为对象 schema 时，应递归提升其子字段的布尔型 required 并清理非标准键。"""
    wf_info = {
        "name": "batch_wf",
        "description": "批量工作流",
        "parameters": {
            "type": "object",
            "properties": {
                "records": {
                    "type": "array",
                    "description": "记录列表",
                    "required": True,
                    "visible": True,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "required": True, "visible": True},
                            "note": {"type": "string", "required": False, "visible": True},
                            "hidden": {"type": "string", "required": True, "visible": False},
                        },
                        "required": [],
                    },
                }
            },
            "required": [],
        },
    }

    filtered = _filter_visible_parameters(wf_info)
    params = filtered["parameters"]
    items = params["properties"]["records"]["items"]

    assert params["required"] == ["records"]
    assert items["required"] == ["id"]
    assert set(items["properties"].keys()) == {"id", "note"}
    _assert_no_invalid_schema_keys(params)


def test_workspace_get_workflow_params_end_to_end_normalization():
    """真实工作流 IR 经 get_workflow_params + _filter_visible_parameters 后应产出合法 JSON Schema。"""
    workflow_ir = {
        "name": "weather_flow",
        "description": "天气查询",
        "components": [
            {
                "type": "jiuwen.start",
                "inputs": {"city": "${city}"},
                "configs": {
                    "systemFields": {
                        "inputs": [
                            {"id": "query", "type": "string", "description": "用户提问", "required": True},
                        ]
                    },
                    "userFields": {
                        "inputs": [
                            {"id": "city", "type": "String", "description": "城市", "required": True},
                            {"id": "unit", "type": "String", "description": "单位", "required": False},
                            {
                                "id": "extra",
                                "type": "object",
                                "description": "扩展条件",
                                "required": False,
                                "schema": [
                                    {"id": "lang", "type": "String", "description": "语言", "required": True},
                                ],
                            },
                        ]
                    },
                },
            }
        ],
    }

    wf_params = WorkspaceUtils.get_workflow_params(workflow_ir)
    wf_params["arguments"] = [{"name": "unit", "visible": False}]

    filtered = _filter_visible_parameters(wf_params)
    params = filtered["parameters"]

    assert params["required"] == ["query", "city"]
    assert "unit" not in params["properties"]
    assert params["properties"]["extra"]["required"] == ["lang"]
    _assert_no_invalid_schema_keys(params)


def test_drops_non_dict_property_entries():
    """properties 中的非 dict 异常项应被忽略，不得透传到输出 schema 或 required 列表。"""
    wf_info = {
        "name": "malformed_props_wf",
        "description": "异常属性过滤测试",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "required": True, "visible": True},
                "bad_none": None,
                "bad_list": ["unexpected"],
                "bad_str": "not-a-schema",
            },
            "required": ["bad_none", "bad_list"],
        },
    }

    filtered = _filter_visible_parameters(wf_info)
    params = filtered["parameters"]

    assert set(params["properties"].keys()) == {"city"}
    assert params["required"] == ["city"]
    _assert_no_invalid_schema_keys(params)

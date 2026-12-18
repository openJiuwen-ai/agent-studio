# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Param.format_functions 嵌套 object 与 array<object> JSON Schema 生成测试。"""

from types import SimpleNamespace

from jiuwen.plugin.models.param import Param


def test_array_of_objects_generates_valid_items_schema():
    """array<object> 参数应生成包含 type=object、properties 与同级 required 的 items。"""
    items_param = Param(
        name="items",
        description="批量查询列表",
        param_type="array<object>",
        required=True,
        visible=True,
        schema=[
            Param(name="id", description="记录ID", param_type="string", required=True, visible=True),
            Param(name="tag", description="标签", param_type="string", required=False, visible=True),
            Param(name="internal", description="隐藏字段", param_type="string", required=True, visible=False),
        ],
    )
    tool = SimpleNamespace(name="batch_query", description="批量查询", params=[items_param])

    schema = Param.format_functions(tool)
    items_def = schema["parameters"]["properties"]["items"]

    assert schema["parameters"]["required"] == ["items"]
    assert items_def["type"] == "array"
    assert items_def["items"] == {
        "type": "object",
        "properties": {
            "id": {"description": "记录ID", "type": "string"},
            "tag": {"description": "标签", "type": "string"},
        },
        "required": ["id"],
    }


def test_nested_object_places_required_as_sibling_of_properties():
    """object 参数的 required 必须与 properties 同级，不得写入 properties 内部。"""
    filter_param = Param(
        name="filter",
        description="过滤条件对象",
        param_type="object",
        required=True,
        visible=True,
        schema=[
            Param(name="query", description="关键词", param_type="string", required=True, visible=True),
            Param(name="scope", description="范围", param_type="string", required=True, visible=True),
            Param(name="limit", description="条数", param_type="integer", required=False, visible=True),
        ],
    )
    tool = SimpleNamespace(name="search", description="搜索", params=[filter_param])

    schema = Param.format_functions(tool)
    filter_def = schema["parameters"]["properties"]["filter"]

    assert filter_def["type"] == "object"
    assert filter_def["required"] == ["query", "scope"]
    assert "required" not in filter_def["properties"]
    assert set(filter_def["properties"].keys()) == {"query", "scope", "limit"}


def test_deep_nested_object_and_array_of_objects():
    """多层嵌套（object -> array<object> -> object）每层均应符合 JSON Schema 规范。"""
    payload = Param(
        name="payload",
        description="请求体",
        param_type="object",
        required=True,
        visible=True,
        schema=[
            Param(
                name="groups",
                description="分组列表",
                param_type="array<object>",
                required=True,
                visible=True,
                schema=[
                    Param(name="group_id", description="分组ID", param_type="string", required=True, visible=True),
                    Param(
                        name="meta",
                        description="元信息",
                        param_type="object",
                        required=False,
                        visible=True,
                        schema=[
                            Param(name="owner", description="负责人", param_type="string", required=True, visible=True),
                        ],
                    ),
                ],
            )
        ],
    )
    tool = SimpleNamespace(name="deep_tool", description="多层嵌套工具", params=[payload])

    schema = Param.format_functions(tool)
    payload_def = schema["parameters"]["properties"]["payload"]
    groups_def = payload_def["properties"]["groups"]
    meta_def = groups_def["items"]["properties"]["meta"]

    assert payload_def["required"] == ["groups"]
    assert "required" not in payload_def["properties"]
    assert groups_def["items"]["type"] == "object"
    assert groups_def["items"]["required"] == ["group_id"]
    assert "required" not in groups_def["items"]["properties"]
    assert meta_def["type"] == "object"
    assert meta_def["required"] == ["owner"]
    assert "required" not in meta_def["properties"]

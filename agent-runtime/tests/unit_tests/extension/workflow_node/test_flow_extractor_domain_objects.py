# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access
"""Extractor 领域对象（domain_objects）字段展平测试。

背景：Studio 对象提取节点以嵌套 domain_objects 下发领域对象（IR 内每个对象带 schema），
旧实现只认扁平 field_names，key_fields 为空、prompt 里没有提取目标，试运行返回全默认值。
修复后 format_extractor_configs 在没有 field_names 时把 domain_objects 展平为 field_names
结构（person.name / person.address.city），已有 field_names 的旧格式行为不变。

protected-access：直接调用 _flatten_domain_objects_to_field_names 精确断言展平结果结构，
与 test_flow_sql.py 同一约定。

flow_extractor 顶层依赖 openjiuwen 框架，这里只测纯函数：加载模块时以 stub 顶替框架模块，
加载完成后恢复 sys.modules，不影响同进程的其他测试。
"""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

_MODULE_PATH = (
    Path(__file__).resolve().parents[4]
    / "jiuwen"
    / "extension"
    / "workflow_node"
    / "flow_extractor.py"
)
# flow_extractor 顶层 import 的框架模块，纯函数路径不会真正调用
_FRAMEWORK_MODULES = (
    "jiuwen.extension.workflow_node.utils",
    "openjiuwen.core.common.logging",
    "openjiuwen.core.common.security.user_config",
    "openjiuwen.core.context_engine",
    "openjiuwen.core.foundation.llm",
    "openjiuwen.core.foundation.prompt",
    "openjiuwen.core.graph.executable",
    "openjiuwen.core.session.node",
    "openjiuwen.core.workflow.components.component",
)


class _Stub:
    """框架类型占位：可继承、可任意传参构造。"""

    def __init__(self, *args, **kwargs):
        pass


class _StubModule(types.ModuleType):
    """任意非 dunder 属性都返回占位类的模块。"""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return _Stub


def _load_flow_extractor():
    stubs = {name: _StubModule(name) for name in _FRAMEWORK_MODULES}
    spec = importlib.util.spec_from_file_location("flow_extractor_under_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return module


flow_extractor = _load_flow_extractor()
KEY_FIELDS = flow_extractor.ExtractorKeyword.KEY_FIELDS
CN_FIELDS_NAME = flow_extractor.ExtractorKeyword.CN_FIELDS_NAME


def _leaf(name, type_, description, cn_name=None):
    """DSL schema 叶子字段。"""
    field = {"name": name, "type": type_, "description": description}
    if cn_name is not None:
        field["cn_name"] = cn_name
    return field


def _domain_objects_config(key, domain_objects):
    """对象提取节点 configs：模型信息 + 领域对象，key 取 camel_to_snake 前后两种形态。"""
    return {
        "model": {"modelName": "demo", "modelType": "demo"},
        key: domain_objects,
    }


_PERSON = {
    "id": "person",
    "processingWorkflows": [],
    "schema": [
        _leaf("name", "string", "姓名"),
        _leaf("age", "integer", "年龄", cn_name="岁数"),
    ],
}


def test_flatten_helper_outputs_field_names_structure():
    """展平结果与扁平 field_names 同构：field_name 带对象前缀，cn_field_name 缺省用描述兜底。"""
    field_names = flow_extractor._flatten_domain_objects_to_field_names([_PERSON])

    assert field_names == [
        {"field_name": "person.name", "description": "姓名", "cn_field_name": "姓名"},
        {"field_name": "person.age", "description": "年龄", "cn_field_name": "岁数"},
    ]


@pytest.mark.parametrize("key", ["domain_objects", "domainObjects"])
def test_only_domain_objects_flattened_to_key_fields(key):
    """只有嵌套 domain_objects（或 IR 驼峰 domainObjects）时展平出 key_fields 并带上描述。"""
    config = _domain_objects_config(
        key,
        [_PERSON, {"id": "company", "schema": [_leaf("name", "string", "公司名称")]}],
    )

    formatted = flow_extractor.format_extractor_configs(config)

    assert formatted[KEY_FIELDS] == [
        {"name": "person.name", "desc": "姓名", "default_value": None},
        {"name": "person.age", "desc": "年龄", "default_value": None},
        {"name": "company.name", "desc": "公司名称", "default_value": None},
    ]
    assert formatted[CN_FIELDS_NAME] == {
        "person.name": "姓名",
        "person.age": "岁数",
        "company.name": "公司名称",
    }


def test_nested_schema_joined_with_dot():
    """更深一层的对象继续下钻，用 . 连接为 person.address.city，对象本身不产生字段。"""
    config = _domain_objects_config(
        "domain_objects",
        [
            {
                "id": "person",
                "schema": [
                    _leaf("name", "string", "姓名"),
                    {
                        "name": "address",
                        "type": "object",
                        "description": "地址",
                        "schema": [
                            _leaf("city", "string", "城市"),
                            _leaf("zip", "string", "邮编"),
                        ],
                    },
                ],
            }
        ],
    )

    formatted = flow_extractor.format_extractor_configs(config)

    assert [item["name"] for item in formatted[KEY_FIELDS]] == [
        "person.name",
        "person.address.city",
        "person.address.zip",
    ]
    assert formatted[KEY_FIELDS][1]["desc"] == "城市"


def test_flat_field_names_kept_when_domain_objects_present():
    """旧的扁平 field_names 路径行为不变，且优先于 domain_objects。"""
    config = _domain_objects_config(
        "domain_objects", [{"id": "person", "schema": [_leaf("name", "string", "姓名")]}]
    )
    config["field_names"] = [
        {"field_name": "city", "description": "城市", "cn_field_name": "城市"},
        {"field_name": "date", "description": "日期", "cn_field_name": "日期", "default_value": "今天"},
    ]

    formatted = flow_extractor.format_extractor_configs(config)

    assert formatted[KEY_FIELDS] == [
        {"name": "city", "desc": "城市", "default_value": None},
        {"name": "date", "desc": "日期", "default_value": "今天"},
    ]
    assert formatted[CN_FIELDS_NAME] == {"city": "城市", "date": "日期"}


def test_no_field_definitions_makes_up_nothing():
    """没有字段定义时保持为空，不误造字段；展平不出字段时仍走原 extraConfig 兜底。"""
    formatted = flow_extractor.format_extractor_configs(
        {"model": {"modelName": "demo", "modelType": "demo"}}
    )
    assert KEY_FIELDS not in formatted
    assert CN_FIELDS_NAME not in formatted

    formatted = flow_extractor.format_extractor_configs(
        _domain_objects_config("domain_objects", [{"id": "person"}])
    )
    assert KEY_FIELDS not in formatted
    assert CN_FIELDS_NAME not in formatted

    config = _domain_objects_config("domain_objects", [{"id": "person"}])
    config["extraConfig"] = [
        {"name": "city", "description": "城市", "questionKeyWord": "城市"}
    ]
    formatted = flow_extractor.format_extractor_configs(config)
    assert formatted[KEY_FIELDS] == [{"name": "city", "desc": "城市"}]


@pytest.mark.asyncio
async def test_extractor_init_builds_key_fields_from_ir_config():
    """IR 原始 configs（驼峰 domainObjects）经 init 后 key_fields 就位，模型输入含提取目标。"""
    extractor = flow_extractor.Extractor()
    extractor.init(_domain_objects_config("domainObjects", [_PERSON]), None, None)

    assert [item["name"] for item in extractor.extractor_config.key_fields] == [
        "person.name",
        "person.age",
    ]

    prompt_input = await extractor.create_prompt_template_input([], "张三今年30岁")
    assert "person.name:姓名" in prompt_input["required_params_list"]
    assert "person.age:年龄" in prompt_input["required_params_list"]


def test_array_with_list_or_items_schema_joined_with_dot():
    """兼容形态：array 的 schema 直接是 list 或带 items 时也继续下钻，不用空描述当叶子。

    这两种不是真实 DSL 的形状，真实形状（schema 为单个 item dict）见下一个用例。
    """
    tags_schema = [
        _leaf("name", "string", "标签名"),
        _leaf("score", "integer", "权重", cn_name="分数"),
    ]
    config = _domain_objects_config(
        "domain_objects",
        [
            {
                "id": "person",
                "schema": [
                    _leaf("name", "string", "姓名"),
                    {
                        "name": "tags",
                        "type": "array",
                        "description": "标签列表",
                        "schema": tags_schema,
                    },
                    {
                        "name": "scores",
                        "type": "array",
                        "description": "成绩",
                        "items": {"type": "object", "schema": [_leaf("subject", "string", "科目")]},
                    },
                    _leaf("hobbies", "array", "爱好"),
                ],
            }
        ],
    )

    formatted = flow_extractor.format_extractor_configs(config)

    assert [item["name"] for item in formatted[KEY_FIELDS]] == [
        "person.name",
        "person.tags.name",
        "person.tags.score",
        "person.scores.subject",
        "person.hobbies",
    ]
    assert formatted[KEY_FIELDS][1]["desc"] == "标签名"
    assert formatted[KEY_FIELDS][4]["desc"] == "爱好"
    assert formatted[CN_FIELDS_NAME]["person.tags.score"] == "分数"
    assert formatted[CN_FIELDS_NAME]["person.hobbies"] == "爱好"


@pytest.mark.parametrize(
    "array_item",
    [
        pytest.param({"name": "", "type": "object"}, id="dsl"),
        pytest.param({"id": "", "type": "object"}, id="ir"),
        pytest.param({"name": "tag", "type": "object"}, id="named-item"),
    ],
)
def test_array_with_dsl_item_schema_joined_with_dot(array_item):
    """真实 DSL：array 的 schema 是单个 item 定义（dict），元素子字段在 item 的 schema 里。

    展平为 person.tags.name 而不是只留 person.tags；item 自身的 name/id 不多出一层；
    基本类型数组（item 为 string）没有子字段，数组字段自身即叶子。
    """
    config = _domain_objects_config(
        "domain_objects",
        [
            {
                "id": "person",
                "schema": [
                    _leaf("name", "string", "姓名"),
                    {
                        "name": "tags",
                        "type": "array",
                        "description": "标签列表",
                        "schema": {
                            **array_item,
                            "schema": [
                                _leaf("name", "string", "标签名"),
                                _leaf("score", "integer", "权重", cn_name="分数"),
                            ],
                        },
                    },
                    {
                        "name": "hobbies",
                        "type": "array",
                        "description": "爱好",
                        "schema": {"name": "", "type": "string"},
                    },
                ],
            }
        ],
    )

    formatted = flow_extractor.format_extractor_configs(config)

    assert [item["name"] for item in formatted[KEY_FIELDS]] == [
        "person.name",
        "person.tags.name",
        "person.tags.score",
        "person.hobbies",
    ]
    assert formatted[KEY_FIELDS][1]["desc"] == "标签名"
    assert formatted[CN_FIELDS_NAME]["person.tags.score"] == "分数"
    assert formatted[CN_FIELDS_NAME]["person.hobbies"] == "爱好"

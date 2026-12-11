# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access
"""legacy orchestration Extractor 领域对象（domain_objects）字段展平测试。

与 extension 栈 flow_extractor 同源缺陷：format_extractor_configs 只认扁平 field_names，
不认 Studio 对象提取节点下发的嵌套 domain_objects，导致 key_fields 为空。修复后在没有
field_names 时展平为 person.name / person.address.city，已有 field_names 的旧格式行为不变。

protected-access：直接调用 _flatten_domain_objects_to_field_names 精确断言展平结果结构，
与 test_flow_sql.py 同一约定。

flow_extractor 顶层依赖大量框架模块，这里只测纯函数：ExtractorKeyword 等常量取无外部依赖的
constant.py 真实定义，其余框架模块在加载期间以 stub 顶替，加载完成后恢复 sys.modules，
不影响同进程的其他测试。
"""

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

_FLOW_ROOT = (
    Path(__file__).resolve().parents[5] / "jiuwen" / "orchestration" / "flow"
)
_CONSTANT_NAME = "jiuwen.orchestration.flow.constant"
# flow_extractor 顶层 import 的框架模块，纯函数路径不会真正调用
_FRAMEWORK_MODULES = (
    "jiuwen.common.exception.base",
    "jiuwen.common.exception.status_code",
    "jiuwen.common.llm_service.base",
    "jiuwen.common.llm_service.language_model.base",
    "jiuwen.common.llm_service.model_util",
    "jiuwen.common.log.base",
    "jiuwen.controller.task_planner.planning_modules.prompt_module",
    "jiuwen.orchestration",
    "jiuwen.orchestration.flow.components.util",
    "jiuwen.orchestration.utils",
    "jiuwen.planner.planning_modules.base",
    "jiuwen.prompt",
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


def _load_module(name, path, stubs=()):
    """按文件路径加载模块，stubs 为加载期间临时注入 sys.modules 的 (name, module)。"""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, dict(stubs)):
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return module


_constant = _load_module(_CONSTANT_NAME, _FLOW_ROOT / "constant.py")
flow_extractor = _load_module(
    "jiuwen.orchestration.flow.components.flow_extractor",
    _FLOW_ROOT / "components" / "flow_extractor.py",
    [(_CONSTANT_NAME, _constant)]
    + [(name, _StubModule(name)) for name in _FRAMEWORK_MODULES],
)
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

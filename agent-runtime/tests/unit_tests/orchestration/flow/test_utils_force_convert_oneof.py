# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access

"""
Test force_convert oneOf/empty-value handling (utils.py).

Covers the fix for:
- _convert_one_of_type: None → None when null is a legal subtype;
  "" → None only when string is NOT a legal subtype (string|null keeps ""
  as a valid empty string, preserving original semantics)
- _convert_object/_convert_array: empty string for OPTIONAL params returns
  type default without error residue; for REQUIRED params keeps validation
  error (not silently swallowed)
- _convert_one_of_type: REQUIRED params with "" keep the validation error
  (aligned with _convert_object/_convert_array); None passes through without
  error (consistent with upstream None handling in the sibling converters)
"""

import pytest

from jiuwen.orchestration.flow.utils import (
    WorkflowMetadata,
    force_convert,
    force_convert_component_by_schema_raise_exception,
)


class TestConvertOneOfNullHandling:
    """oneOf (X | null) empty/None value handling"""

    @staticmethod
    def test_object_null_with_none_returns_none():
        """object|null + None → None, no errors"""
        definition = [
            {"id": "cfg", "type": "object | null", "required": False,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": None}, definition)
        assert converted["cfg"] is None
        assert errors == []

    @staticmethod
    def test_object_null_with_empty_string_returns_none():
        """object|null + '' (optional, not filled) → None, no errors"""
        definition = [
            {"id": "cfg", "type": "object | null", "required": False,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": ""}, definition)
        assert converted["cfg"] is None
        assert errors == []

    @staticmethod
    def test_integer_null_with_empty_string_returns_none():
        """integer|null + '' → None (empty is not a valid integer, null is legal)"""
        definition = [{"id": "n", "type": "integer | null", "required": False}]
        converted, errors = force_convert({"n": ""}, definition)
        assert converted["n"] is None
        assert errors == []

    @staticmethod
    def test_boolean_null_with_empty_string_returns_none():
        """boolean|null + '' → None (original bug: bool('') path left error residue)"""
        definition = [{"id": "b", "type": "boolean | null", "required": False}]
        converted, errors = force_convert({"b": ""}, definition)
        assert converted["b"] is None
        assert errors == []

    @staticmethod
    def test_string_null_with_empty_string_keeps_empty_string():
        """string|null + '' → '' ('' is a valid string value, semantics preserved)"""
        definition = [{"id": "s", "type": "string | null", "required": False}]
        converted, errors = force_convert({"s": ""}, definition)
        assert converted["s"] == ""
        assert errors == []

    @staticmethod
    def test_string_null_with_none_returns_none():
        """string|null + None → None"""
        definition = [{"id": "s", "type": "string | null", "required": False}]
        converted, errors = force_convert({"s": None}, definition)
        assert converted["s"] is None
        assert errors == []

    @staticmethod
    def test_object_null_with_valid_dict_converted():
        """object|null + valid dict → converted per schema"""
        definition = [
            {"id": "cfg", "type": "object | null", "required": False,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": {"k": "v"}}, definition)
        assert converted["cfg"] == {"k": "v"}
        assert errors == []


class TestConvertOneOfRequiredEmptyString:
    """required 联合类型参数收到空字符串 → 保留校验错误（与 _convert_object 对齐）"""

    @staticmethod
    def test_required_object_null_empty_string_keeps_error():
        """required object|null + '' → None + 错误保留（必填未填不得静默吞掉）"""
        definition = [
            {"id": "cfg", "type": "object | null", "required": True,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": ""}, definition)
        assert converted["cfg"] is None
        assert len(errors) == 1
        assert "cfg" in errors[0]

    @staticmethod
    def test_required_integer_null_empty_string_keeps_error():
        """required integer|null + '' → None + 错误保留"""
        definition = [{"id": "n", "type": "integer | null", "required": True}]
        converted, errors = force_convert({"n": ""}, definition)
        assert converted["n"] is None
        assert len(errors) == 1
        assert "n" in errors[0]

    @staticmethod
    def test_required_string_null_empty_string_stays_valid_no_error():
        """required string|null + '' → ''，无错误（"" 是合法 string 值，负例）"""
        definition = [{"id": "s", "type": "string | null", "required": True}]
        converted, errors = force_convert({"s": ""}, definition)
        assert converted["s"] == ""
        assert errors == []

    @staticmethod
    def test_required_object_null_none_passes_without_error():
        """required object|null + None → None，无错误

        与 _convert_object(None)/_convert_array(None) 的上游行为一致：
        None 多来自引用解析结果，不做 required 拦截（负例，防过度修复）。
        """
        definition = [
            {"id": "cfg", "type": "object | null", "required": True,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": None}, definition)
        assert converted["cfg"] is None
        assert errors == []


class TestConvertObjectEmptyString:
    """_convert_object empty-string handling (required vs optional)"""

    @staticmethod
    def test_optional_object_empty_string_returns_default_no_error():
        """Optional object + '' → 容器默认值 {}，无错误残留（原始崩溃修复）"""
        definition = [
            {"id": "cfg", "type": "object", "required": False,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": ""}, definition)
        assert converted["cfg"] == {}
        assert errors == []

    @staticmethod
    def test_required_object_empty_string_keeps_error():
        """Required object + '' → validation error kept (not silently swallowed)"""
        definition = [
            {"id": "cfg", "type": "object", "required": True,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": ""}, definition)
        assert converted["cfg"] is None
        assert len(errors) == 1
        assert "cfg" in errors[0]

    @staticmethod
    def test_object_json_string_converted():
        """Object + JSON string → parsed and converted per schema"""
        definition = [
            {"id": "cfg", "type": "object", "required": True,
             "schema": [{"id": "k", "type": "string"}]}
        ]
        converted, errors = force_convert({"cfg": '{"k": "v"}'}, definition)
        assert converted["cfg"] == {"k": "v"}
        assert errors == []


class TestConvertArrayEmptyString:
    """_convert_array empty-string handling (required vs optional)"""

    @staticmethod
    def test_optional_array_empty_string_returns_default_no_error():
        """Optional array + '' → 容器默认值 []，无错误残留"""
        definition = [
            {"id": "items", "type": "array", "required": False,
             "schema": {"id": "", "type": "string"}}
        ]
        converted, errors = force_convert({"items": ""}, definition)
        assert converted["items"] == []
        assert errors == []

    @staticmethod
    def test_required_array_empty_string_keeps_error():
        """Required array + '' → validation error kept"""
        definition = [
            {"id": "items", "type": "array", "required": True,
             "schema": {"id": "", "type": "string"}}
        ]
        converted, errors = force_convert({"items": ""}, definition)
        assert converted["items"] is None
        assert len(errors) == 1
        assert "items" in errors[0]

    @staticmethod
    def test_array_json_string_converted():
        """Array + JSON string → parsed and converted per element schema"""
        definition = [
            {"id": "items", "type": "array", "required": True,
             "schema": {"id": "", "type": "string"}}
        ]
        converted, errors = force_convert({"items": '["a", "b"]'}, definition)
        assert converted["items"] == ["a", "b"]
        assert errors == []


@pytest.mark.parametrize("kind, value, expected", [
    ("integer | null", 42, 42),
    ("number | null", 1.5, 1.5),
    ("string | boolean", False, False),
    ("integer | number", 1.5, 1.5),
    ("integer | number", "1.5", 1.5),
    ("object | string", "hello", "hello"),
    ("array", [1, "two"], [1, "two"]),
    ("array", "[1, 2]", [1, 2]),
])
def test_union_and_bare_array_conversion(kind, value, expected):
    definition = {"id": "p", "type": kind}
    if "object" in kind:
        definition["schema"] = [{"id": "x", "type": "string"}]
    result, errors = force_convert({"p": value}, [definition], allow_bare_array=True)
    assert not errors
    assert result["p"] == expected
    assert type(result["p"]) is type(expected)


@pytest.mark.parametrize("kind", ["array", "integer | number"])
def test_invalid_input_preserves_previous_errors(kind):
    definitions = [{"id": "first", "type": "integer"}, {"id": "p", "type": kind}]
    _, errors = force_convert({"first": "bad", "p": "bad"}, definitions, allow_bare_array=True)
    assert len(errors) == 2
    assert "first" in errors[0]
    assert kind in errors[1]


@pytest.mark.parametrize("node_type", ["jiuwen.plugin", "jiuwen.mcp", "FlowMcp", "FlowApi"])
def test_plugin_inputs_allow_bare_arrays(node_type):
    result = force_convert_component_by_schema_raise_exception(
        {"userFields": {"p": [1, "two"]}},
        {"userFields": {"inputs": [{"id": "p", "type": "array"}]}},
        WorkflowMetadata(node_id="test", node_type=node_type, node_name="test"),
    )
    assert result["userFields"]["p"] == [1, "two"]

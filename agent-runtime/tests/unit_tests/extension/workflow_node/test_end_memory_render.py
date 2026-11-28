# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""End 组件模板变量渲染语义回归（记忆变量空默认值问题）。

旧架构（现网）渲染语义 = Python str：False→"False"、0.0→"0.0"、
容器→repr（空数组 "[]"、对象 "{'a': '', ...}"）。agent-core 流式
TemplateProcessor._render_stream 对变量段直接 yield 原值，若不归一：
布尔帧由前端拼成小写 false、dict 帧进 SSE 变成 [object Object]、
空 list 帧被拼成空文本。本测试钉住归一函数与类型强转的这两条链路。
"""
# pylint: disable=protected-access
from jiuwen.extension.workflow_node.end import End, _stringify_template_vars


class TestStringifyTemplateVars:
    """_stringify_template_vars — 旧架构 Python str 语义归一。"""

    @staticmethod
    def test_bool_and_numbers_python_str_style():
        result = _stringify_template_vars(
            {"d_false": False, "d_true": True, "i": 0, "f": 0.0, "n": 3.14}
        )

        assert result == {
            "d_false": "False",
            "d_true": "True",
            "i": "0",
            "f": "0.0",
            "n": "3.14",
        }

    @staticmethod
    def test_containers_rendered_as_python_repr():
        """容器必须 str 化：否则流式帧以对象进 SSE（[object Object]）。"""
        value = {"a": "", "b": 0, "c": 0.0, "d": False}
        result = _stringify_template_vars({"e": value, "f": [], "g": {}})

        assert result["e"] == "{'a': '', 'b': 0, 'c': 0.0, 'd': False}"
        assert result["f"] == "[]"
        assert result["g"] == "{}"

    @staticmethod
    def test_none_and_strings_untouched():
        result = _stringify_template_vars({"a": "", "s": "v", "n": None})

        assert result == {"a": "", "s": "v", "n": None}

    @staticmethod
    def test_async_generator_passthrough():
        """流式变量必须原样透传，字符串化会破坏逐帧渲染。"""

        async def _gen():
            yield "a"

        agen = _gen()
        result = _stringify_template_vars({"answer": agen, "b": 0})

        assert result["answer"] is agen
        assert result["b"] == "0"


class TestConvertSimpleLegacySemantics:
    """_convert_simple — 容器强转对齐旧架构（空容器不可归一为空串）。"""

    @staticmethod
    def test_empty_array_keeps_brackets():
        assert End._convert_simple([], "array") == "[]"

    @staticmethod
    def test_non_empty_array_python_repr():
        assert End._convert_simple(["a"], "array") == "['a']"

    @staticmethod
    def test_empty_object_keeps_braces():
        assert End._convert_simple({}, "object") == "{}"

    @staticmethod
    def test_non_empty_object_python_repr():
        assert End._convert_simple({"a": 1}, "object") == "{'a': 1}"
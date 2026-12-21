# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""React 链路入参变量默认值回退语义。

仅在键缺失时回退 IR 声明默认值：显式传入的值（含空串/None）视为调用方
已提供，保持接口既有语义——请求方可显式传空值清除/禁用变量（如动态
凭证 Authorization），不会被默认值覆盖注入非预期凭证。

调试面板"未填即不发送"由前端发送侧保证（preview-debug 过滤空值键），
到达本函数时键已缺失，默认值回退随之生效（issue #1805 的动态凭证链路）。
"""
# pylint: disable=protected-access  # 单测需调用模块级私有 helper（仓库既有惯例）

from agent_runtime.runner.react_agent_runner import (
    _merge_declared_defaults,
    _merge_input_defaults,
)


class TestInputDefaultFallback:
    """IR inputs[].default 回退（react_agent_runner._run_streaming_impl 路径）。"""

    @staticmethod
    def test_missing_key_falls_back_to_default():
        """键缺失 → 回退默认值（调试未填值不发送，运行期落到此路径）。"""
        global_vars = {}
        _merge_input_defaults(
            [
                {"name": "Authorization", "default": "Bearer I-token"},
                {"name": "mcp-session-id", "default": "0b-session"},
            ],
            global_vars,
        )
        assert global_vars.get("Authorization") == "Bearer I-token"
        assert global_vars.get("mcp-session-id") == "0b-session"

    @staticmethod
    def test_explicit_empty_string_kept():
        """显式空串保持调用方原意（清除/禁用变量），不回退默认值。"""
        global_vars = {"Authorization": "", "mcp-session-id": ""}
        _merge_input_defaults(
            [
                {"name": "Authorization", "default": "Bearer d"},
                {"name": "mcp-session-id", "default": "0b"},
            ],
            global_vars,
        )
        assert global_vars.get("Authorization") == ""
        assert global_vars.get("mcp-session-id") == ""

    @staticmethod
    def test_non_empty_value_kept():
        """用户已填非空值 → 不被默认值覆盖。"""
        global_vars = {"Authorization": "Bearer user-filled"}
        _merge_input_defaults([{"name": "Authorization", "default": "Bearer d"}], global_vars)
        assert global_vars.get("Authorization") == "Bearer user-filled"

    @staticmethod
    def test_explicit_whitespace_value_kept():
        """显式空白串同样视为已提供（运行时不做空值语义改写）。"""
        global_vars = {"Authorization": "   "}
        _merge_input_defaults([{"name": "Authorization", "default": "Bearer d"}], global_vars)
        assert global_vars.get("Authorization") == "   "

    @staticmethod
    def test_none_default_skipped():
        """IR 未声明默认值 → 不回填。"""
        global_vars = {"Authorization": ""}
        _merge_input_defaults([{"name": "Authorization", "default": None}], global_vars)
        assert global_vars.get("Authorization") == ""

    @staticmethod
    def test_non_string_typed_value_kept():
        """非字符串类型值（int/bool）视为已提供，不回退。"""
        global_vars = {"count": 0, "enabled": False}
        _merge_input_defaults(
            [{"name": "count", "default": 5}, {"name": "enabled", "default": True}],
            global_vars,
        )
        assert global_vars.get("count") == 0
        assert global_vars.get("enabled") is False

    @staticmethod
    def test_malformed_entries_ignored():
        """畸形条目（非 dict / 无 name）跳过，不抛异常。"""
        global_vars = {}
        _merge_input_defaults(
            [None, "bad", {"default": "x"}, {"name": "ok", "default": "v"}],  # type: ignore[list-item]
            global_vars,
        )
        assert global_vars == {"ok": "v"}


class TestDeclaredDefaultsMerging:
    """configs.inputVariables 默认值回退（_parse_prompt_template 路径）。"""

    @staticmethod
    def test_variable_key_missing_falls_back():
        """variable_key/default_value 形态：键缺失回退默认值。"""
        global_vars = {}
        _merge_declared_defaults(
            [{"variable_key": "Authorization", "default_value": "Bearer d"}],
            global_vars,
        )
        assert global_vars.get("Authorization") == "Bearer d"

    @staticmethod
    def test_declared_explicit_empty_value_kept():
        """显式空串保持调用方原意，不回退 DSL 默认值。"""
        global_vars = {"Authorization": ""}
        _merge_declared_defaults(
            [{"variable_key": "Authorization", "default_value": "Bearer dsl-default"}],
            global_vars,
        )
        assert global_vars.get("Authorization") == ""

    @staticmethod
    def test_declared_non_empty_value_kept():
        """用户已填非空值（调试面板值）不被 DSL 默认值覆盖。"""
        global_vars = {"Authorization": "Bearer debug-filled"}
        _merge_declared_defaults(
            [{"variable_key": "Authorization", "default_value": "Bearer dsl-default"}],
            global_vars,
        )
        assert global_vars.get("Authorization") == "Bearer debug-filled"

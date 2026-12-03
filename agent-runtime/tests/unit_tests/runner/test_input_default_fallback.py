# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""React 链路入参变量默认值回退语义（issue #1805）。

前端调试面板的入参变量在用户未填写时会以空串形式随请求发送
（``inputs = {"Authorization": ""}``）；旧逻辑仅在键缺失时回退 IR
默认值，空串键会阻断回退，动态凭证 ``{{inputs.*}}`` 绑定随之无值可取
（restful_api_new 对空白值跳过注入 → 上游 401）。

修复语义：键缺失或值为空白串均视为"未提供"，回退 IR 声明的默认值；
非空值（含显式传入的任意类型值）保持不动。
"""
# pylint: disable=protected-access  # 单测需调用模块级私有 helper（仓库既有惯例）

from agent_runtime.runner.react_agent_runner import (
    _merge_declared_defaults,
    _merge_input_defaults,
)


class TestInputDefaultFallback:
    """IR inputs[].default 回退（react_agent_runner._run_streaming_impl 路径）。"""

    @staticmethod
    def test_empty_string_falls_back_to_default():
        """空串视为未提供 → 回退默认值（动态凭证场景核心修复）。"""
        global_vars = {"Authorization": "", "mcp-session-id": ""}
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
    def test_missing_key_falls_back_to_default():
        """键缺失 → 回退默认值（既有语义保持）。"""
        global_vars = {}
        _merge_input_defaults([{"name": "Authorization", "default": "Bearer d"}], global_vars)
        assert global_vars.get("Authorization") == "Bearer d"

    @staticmethod
    def test_non_empty_value_kept():
        """用户已填非空值 → 不被默认值覆盖。"""
        global_vars = {"Authorization": "Bearer user-filled"}
        _merge_input_defaults([{"name": "Authorization", "default": "Bearer d"}], global_vars)
        assert global_vars.get("Authorization") == "Bearer user-filled"

    @staticmethod
    def test_whitespace_value_falls_back():
        """纯空白串视为未提供（与 wrapper 出站头空值跳过语义一致）。"""
        global_vars = {"Authorization": "   "}
        _merge_input_defaults([{"name": "Authorization", "default": "Bearer d"}], global_vars)
        assert global_vars.get("Authorization") == "Bearer d"

    @staticmethod
    def test_none_default_skipped():
        """IR 未声明默认值 → 不回填（保持原空值）。"""
        global_vars = {"Authorization": ""}
        _merge_input_defaults([{"name": "Authorization", "default": None}], global_vars)
        assert global_vars.get("Authorization") == ""

    @staticmethod
    def test_non_string_typed_value_kept():
        """非字符串类型值（int/bool/dict）视为已提供，不回退。"""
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
    def test_variable_key_empty_value_falls_back():
        """variable_key/default_value 形态：空串同样回退默认值。"""
        global_vars = {"Authorization": ""}
        _merge_declared_defaults(
            [{"variable_key": "Authorization", "default_value": "Bearer d"}],
            global_vars,
        )
        assert global_vars.get("Authorization") == "Bearer d"

    @staticmethod
    def test_declared_non_empty_value_kept():
        """用户已填非空值（调试面板值）不被 DSL 默认值覆盖。"""
        global_vars = {"Authorization": "Bearer debug-filled"}
        _merge_declared_defaults(
            [{"variable_key": "Authorization", "default_value": "Bearer dsl-default"}],
            global_vars,
        )
        assert global_vars.get("Authorization") == "Bearer debug-filled"

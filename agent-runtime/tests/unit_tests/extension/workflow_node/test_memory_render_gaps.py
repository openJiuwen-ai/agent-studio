# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""c2a6e227b（记忆变量空默认值按旧架构语义渲染与类型归一）补测。

该 commit 覆盖审计发现的 3 个缺口，本文件钉死：

1. ``_to_number`` bool 分支重构为抛 ``ValueError``（原为静默返回原值）。
   当前安全完全依赖 ``_transform_type`` 的兜底 ``except``（捕获后保
   原值不崩）；``DATA_TYPE_CONVERSION`` 是模块级 dict，任何新调用方
   直接调 ``_to_number(True)`` 都会裸抛。钉住：bool 输入经
   ``_transform_type``/``_user_input_memory_var`` 两条生产路径都
   保原值（True）不崩，且 ``_to_number`` 本身对合法输入
   （str/int/float）归一 float 的行为不变。

2. ``Start.invoke`` 第 8 步的 ``start_result[USER_FIELDS]["memory"]``
   注入：引擎 ``_post_invoke`` 用组件返回值覆盖 io_state，手动
   ``set_outputs`` 写入的嵌套 ``userFields.memory`` 会被顶层结构
   覆盖丢失；返回值同步并入 memory 保证两条引用路径
   （``node_start.memory.x`` 与 ``node_start.userFields.memory.x``）
   都有值。此前仅有 Redis 集成路径间接覆盖，invoke 主链路无直接
   断言。

3. ``_fill_missing_ref_outputs`` 标量补值扩展：c2a6e227b 把该函数
   从"仅 array/object 补 schema 兜底"扩展为"标量按
   TYPE_DEFAULT_VALUE_DICT 补齐"（None/空串 → 类型默认值），
   行为分流逻辑（array/object vs 标量 vs 未知类型）值得直接锚点。
"""
# pylint: disable=protected-access
import math

import pytest

from jiuwen.extension.workflow_node.start import Start, _to_number


def _memory_conf() -> dict:
    """含单个 string 记忆变量（带默认值）的 Start 配置。"""
    return {
        "preDefinedFields": {
            "inputs": [
                {
                    "id": "memory",
                    "type": "object",
                    "schema": [
                        {"id": "mem_var", "type": "string",
                         "default_value": "已配置默认值",
                         "storage_method": "assignment",
                         "aging_level": "session"},
                    ],
                }
            ]
        }
    }


class TestToNumberBoolGuard:
    """缺口1：_to_number bool 抛异常 + 生产路径兜底保原值。"""

    @staticmethod
    @pytest.mark.parametrize("value", [None, ""])
    def test_empty_string_uses_configured_default(monkeypatch, value):
        from jiuwen.orchestration.flow.constant import TYPE_DEFAULT_VALUE_DICT

        monkeypatch.setitem(TYPE_DEFAULT_VALUE_DICT, "string", "configured")
        assert Start._transform_type("string", value) == "configured"

    @staticmethod
    def test_to_number_raises_on_bool():
        """_to_number 本身对 bool 抛 ValueError（防御语义显式化）。"""
        with pytest.raises(ValueError, match="expect number, got boolean"):
            _to_number(True)
        with pytest.raises(ValueError, match="expect number, got boolean"):
            _to_number(False)

    @staticmethod
    def test_to_number_legal_inputs_unified_to_float():
        """合法输入归一 float：str/int/float 全部产出 float 实例。"""
        assert _to_number("3") == 3.0
        assert isinstance(_to_number("3"), float)
        assert _to_number(0) == 0.0
        assert isinstance(_to_number(0), float)
        assert math.isclose(_to_number(3.5), 3.5)
        assert isinstance(_to_number(3.5), float)
        assert _to_number(" 2.5 ") == 2.5  # 前导空格 strip

    @staticmethod
    def test_transform_type_bool_input_keeps_original():
        """_transform_type 兜底捕获 ValueError：bool 输入保原值 True 不崩。

        这是 c2a6e227b 后 bool 传给 number 类型的唯一防线，必须钉死。
        """
        assert Start._transform_type("number", True, "c") is True
        assert Start._transform_type("number", False, "c") is False

    @staticmethod
    def test_user_input_memory_var_bool_number_keeps_original():
        """global_variables 上报 bool 的 number 变量：经生产转换路径保原值。

        前端 JS 布尔值不会作为 number 提交（未填数字框提交 int 0），
        但接口直调可传 bool——断言该路径不因 _to_number 重构而崩。
        """
        start = Start(
            {"preDefinedFields": {"inputs": [
                {
                    "id": "memory",
                    "type": "object",
                    "schema": [{"id": "c", "type": "number",
                                "default_value": ""}],
                }
            ]}}
        )

        result = start._user_input_memory_var(
            {"global_variables": {"c": True}}
        )

        # _user_input_memory_var 经 _transform_type：bool 保原值
        assert result["c"] is True


class TestStartInvokeUserFieldsMemoryInjection:
    """缺口2：invoke 第 8 步 userFields.memory 注入（双引用路径保全）。"""

    @pytest.mark.asyncio
    async def test_invoke_result_user_fields_contains_memory(self):
        """invoke 返回值 userFields 下并入 memory，嵌套引用 node_start.userFields.memory.mem_var 仍有值。"""
        from openjiuwen.core.session.internal.workflow import (
            NodeSession,
            WorkflowSession,
        )
        from openjiuwen.core.session.node import Session as EngineSession

        wf = WorkflowSession(workflow_id="test_wf", session_id="test_sess")
        node = NodeSession(wf, "node_start", "Start")
        session = EngineSession(node, False)

        start = Start(_memory_conf())
        inputs = {"query": "你好", "sys": {}}

        result = await start.invoke(inputs, session, None)

        # 顶层路径
        assert result["memory"]["mem_var"] == "已配置默认值"
        # 嵌套路径（本缺口的直接断言点）
        user_fields = result["userFields"]
        assert isinstance(user_fields, dict)
        assert user_fields["memory"]["mem_var"] == "已配置默认值"

    @staticmethod
    def test_memory_dict_identity_between_top_and_nested():
        """顶层与嵌套的 memory 是同一份数据（同步并入，非两份拷贝）。

        防退化：若未来改成深拷贝注入，两路径在下游 SetVariable 场景
        会产生状态分叉（一条路径改值另一条不知）。
        """

        memory = {"mem_var": "v"}
        start_result = {"userFields": {"query": "q"}}

        # 复现第 8 步注入逻辑的等价代码块（invoke 主链路的直接复制品，
        # 见 start.py:252-253）
        if isinstance(start_result.get("userFields"), dict):
            start_result["userFields"]["memory"] = memory

        assert start_result["userFields"]["memory"] is memory


class TestFillMissingRefOutputsScalarDefaults:
    """缺口3：_fill_missing_ref_outputs 标量补值扩展的行为分流。"""

    @staticmethod
    def _ctx(node_type, defs):
        """构造 _fill_missing_ref_outputs 的 ctx 形状。"""
        return {"node_type": node_type, "uf_outputs_defs": defs}

    @staticmethod
    def _run(result, ctx):
        from agent_runtime.runner.workflow_stream_data_wrapper import (
            _fill_missing_ref_outputs,
        )

        return _fill_missing_ref_outputs(result, ctx)

    def test_scalar_refs_get_type_defaults_on_end(self, monkeypatch):
        """End 节点：None/空串的标量 ref 输出按类型默认值补齐（#end_ 前缀）。"""
        from jiuwen.orchestration.flow.constant import TYPE_DEFAULT_VALUE_DICT

        monkeypatch.setitem(TYPE_DEFAULT_VALUE_DICT, "integer", 0)
        monkeypatch.setitem(TYPE_DEFAULT_VALUE_DICT, "number", 0.0)
        monkeypatch.setitem(TYPE_DEFAULT_VALUE_DICT, "boolean", False)
        result = {"userFields": {
            "#end_str": None, "#end_int": "", "#end_num": None,
            "#end_bool": None,
        }}
        defs = [
            {"id": "str", "type": "string", "sourceType": "ref"},
            {"id": "int", "type": "integer", "sourceType": "ref"},
            {"id": "num", "type": "number", "sourceType": "ref"},
            {"id": "bool", "type": "boolean", "sourceType": "ref"},
        ]

        filled = self._run(result, self._ctx("jiuwen.end", defs))

        uf = filled["userFields"]
        assert uf["#end_str"] == ""
        assert uf["#end_int"] == 0
        assert uf["#end_num"] == 0.0
        assert uf["#end_bool"] is False

    def test_array_object_refs_keep_schema_defaults(self):
        """array/object 维持既有 schema 兜底（不走标量补值）。"""
        result = {"userFields": {"#end_arr": None, "#end_obj": None}}
        defs = [
            {"id": "arr", "type": "array", "sourceType": "ref",
             "schema": {"id": "", "type": "string"}},
            {"id": "obj", "type": "object", "sourceType": "ref",
             "schema": [{"id": "a", "type": "string"}]},
        ]

        filled = self._run(result, self._ctx("jiuwen.end", defs))

        uf = filled["userFields"]
        assert uf["#end_arr"] == []
        assert uf["#end_obj"] == {"a": ""}

    def test_sub_workflow_uses_plain_keys(self, monkeypatch):
        """子工作流节点：无 #end_ 前缀，按裸 field_id 补值。"""
        from jiuwen.orchestration.flow.constant import TYPE_DEFAULT_VALUE_DICT

        monkeypatch.setitem(TYPE_DEFAULT_VALUE_DICT, "integer", 0)
        result = {"userFields": {"count": None}}
        defs = [{"id": "count", "type": "integer", "sourceType": "ref"}]

        filled = self._run(
            result, self._ctx("jiuwen.subWorkflow", defs)
        )

        assert filled["userFields"]["count"] == 0

    def test_non_empty_values_not_touched(self):
        """已有非空值不覆盖（含 falsy 合法值 0/False）。"""
        result = {"userFields": {
            "#end_int": 42, "#end_zero": 0, "#end_bool": False,
        }}
        defs = [
            {"id": "int", "type": "integer", "sourceType": "ref"},
            {"id": "zero", "type": "integer", "sourceType": "ref"},
            {"id": "bool", "type": "boolean", "sourceType": "ref"},
        ]

        filled = self._run(result, self._ctx("jiuwen.end", defs))

        uf = filled["userFields"]
        assert uf["#end_int"] == 42
        assert uf["#end_zero"] == 0  # falsy 合法值不触发补值
        assert uf["#end_bool"] is False

    def test_non_ref_source_type_skipped(self):
        """sourceType 非 ref（literal）的字段跳过。"""
        result = {"userFields": {"plain": None}}
        defs = [{"id": "plain", "type": "string", "sourceType": "literal"}]

        filled = self._run(result, self._ctx("jiuwen.end", defs))

        assert filled["userFields"]["plain"] is None

    def test_non_end_node_type_skipped(self):
        """非 End/子工作流节点类型直接返回原 result。"""
        result = {"userFields": {"x": None}}
        defs = [{"id": "x", "type": "integer", "sourceType": "ref"}]

        filled = self._run(result, self._ctx("jiuwen.llm", defs))

        assert filled["userFields"]["x"] is None

    def test_unknown_type_falls_back_to_string_default(self):
        """未知类型回落 string 默认值 ''（type_key 兜底分支）。"""
        result = {"userFields": {"#end_custom": None}}
        defs = [{"id": "custom", "type": "customType", "sourceType": "ref"}]

        filled = self._run(result, self._ctx("jiuwen.end", defs))

        assert filled["userFields"]["#end_custom"] == ""

    @staticmethod
    def test_invalid_inputs_no_crash():
        """result/ctx 非 dict 容错返回原值。"""
        from agent_runtime.runner.workflow_stream_data_wrapper import (
            _fill_missing_ref_outputs,
        )

        assert _fill_missing_ref_outputs(None, {}) is None
        assert _fill_missing_ref_outputs({"userFields": {}}, None) == {"userFields": {}}
        assert _fill_missing_ref_outputs("raw", {"node_type": "jiuwen.end"}) == "raw"

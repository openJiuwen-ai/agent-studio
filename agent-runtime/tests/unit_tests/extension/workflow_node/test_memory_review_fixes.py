# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""c2a6e227b review 修复的回归测试（三项产码修复）。

1. io_state 路径双层→单层（end.py mix 批量引用）：
   set_outputs(node, {node: data}) 经 update_dict 合并后 io_state 是
   单层 {node: data}（与 start.py/loop_set_variable.py 读取前缀一致）。
   此前误写为双层 io_state.node.node.*，mix 场景 ${node.field} 批量
   引用恒 None → 兜底空串，静默丢数据。

2. TYPE_DEFAULT_VALUE_DICT 共享引用泄漏（start.py _transform_type）：
   容器默认值（array []/object {}）返回裸引用，任一调用方就地修改
   即污染模块级单例，跨工作流、跨请求传播不愈。修复后 deepcopy。

3. string 声明收结构值原样透传（start.py _user_input_memory_var）：
   此前 str(dict) 产出 Python repr（"{'a': 1}"，单引号非 JSON）静默
   污染 memory 并向下游传播；修复后 dict/list 值跳过强转并告警。
"""
# pylint: disable=protected-access
import asyncio

import pytest

from jiuwen.extension.workflow_node.start import Start, _to_number
from jiuwen.orchestration.flow import constant


@pytest.fixture
def configured_array_default(monkeypatch):
    monkeypatch.setitem(constant.TYPE_DEFAULT_VALUE_DICT, "array", [])


class TestIoStateSingleLayerPath:
    """修复1：io_state 路径单层（引擎真实存储形态锚定）。"""

    @staticmethod
    def _session():
        from openjiuwen.core.session.internal.workflow import (
            NodeSession,
            WorkflowSession,
        )
        from openjiuwen.core.session.node import Session as EngineSession

        wf = WorkflowSession(workflow_id="wf1", session_id="s1")
        node = NodeSession(wf, "node_start", "Start")
        return EngineSession(node, False)

    @staticmethod
    def test_set_outputs_lands_single_layer():
        """set_outputs 写入后 io_state 是 {node: data}（单层节点 id）。

        这是 end.py mix 批量引用路径的前置事实锚定：双层读取恒 None。
        """
        from openjiuwen.core.session.internal.workflow import NodeSession
        from agent_runtime.common.session_state_access import get_state_info

        session = TestIoStateSingleLayerPath._session()
        inner = session._inner
        ns = NodeSession(inner.parent(), "node_start")
        ns.state().set_outputs(
            {"userFields": {"query": "hi"}, "systemFields": {"query": "hi"}}
        )
        ns.state().commit()

        # 单层：命中（引擎 get_by_schema 输出 schema 语义下的真实路径）
        assert get_state_info(session, "io_state.node_start.userFields.query") == "hi"
        # 双层：恒 None（修复前的错误读取形态）
        assert get_state_info(
            session, "io_state.node_start.node_start.userFields.query"
        ) is None

    @pytest.mark.asyncio
    async def test_start_invoke_memory_single_layer_paths(self):
        """真实 Start.invoke 后，memory 三条读取路径的形态锚定。

        end.py MEMORY 回退路径（io_state.node_start.userFields.memory.x）
        与 ${node.field} 批量引用（io_state.{origin}）都按单层命中。
        """
        from openjiuwen.core.session.internal.workflow import NodeSession
        from agent_runtime.common.session_state_access import get_state_info

        conf = {"preDefinedFields": {"inputs": [{
            "id": "memory", "type": "object",
            "schema": [
                {"id": "a", "type": "string", "default_value": "默认A",
                 "storage_method": "assignment", "aging_level": "session"},
            ],
        }]}}

        session = self._session()
        start = Start(conf)
        await start.invoke({"query": "hi", "sys": {}}, session, None)

        # global_state 主路径
        assert get_state_info(session, "global_state.MEMORY_VARIABLE.a") == "默认A"
        # 单层 io_state 回退路径（end.py 修复后的读取形态）
        assert get_state_info(
            session, "io_state.node_start.userFields.memory.a"
        ) == "默认A"
        # 双层（修复前错误形态）：恒 None
        assert get_state_info(
            session, "io_state.node_start.node_start.userFields.memory.a"
        ) is None


class TestTransformTypeContainerIsolation:
    """修复2：容器默认值与全局单例隔离（防跨请求污染）。"""

    @staticmethod
    def test_array_default_not_shared_with_singleton(configured_array_default):
        """空 array 默认值是拷贝，就地 append 不污染全局单例。"""
        v1 = Start._transform_type("array", "", "x")

        assert v1 == []
        assert v1 is not constant.TYPE_DEFAULT_VALUE_DICT["array"]

        v1.append("polluted")
        assert constant.TYPE_DEFAULT_VALUE_DICT["array"] == []  # 全局未污染

        # 下一次取值是干净的
        v2 = Start._transform_type("array", "", "y")
        assert v2 == []


class TestForceConvertContainerIsolation:
    """review 严重问题回归：force_convert 等真实消费点不再泄漏全局单例引用。

    修复前：utils.py 的 _convert_array/_convert_object 直接
    TYPE_DEFAULT_VALUE_DICT.get() 返回单例引用，第一次结果原地修改
    即污染全局（实测变 ['X']），第二次调用拿到脏值——跨工作流、
    跨请求数据串扰。修复后全部消费点经 get_type_default_value
    （容器 deepcopy）。
    """

    @staticmethod
    def _array_def():
        return [{"id": "arr", "type": "array", "schema": {"id": "", "type": "string"}}]

    @staticmethod
    def _object_def():
        return [{"id": "obj", "type": "object",
                 "schema": [{"id": "a", "type": "string"}]}]

    @staticmethod
    def test_array_default_inplace_append_does_not_pollute(configured_array_default):
        """首次返回值原地 append 后，全局默认值保持空且第二次返回干净副本。"""
        from jiuwen.orchestration.flow.utils import force_convert

        r1, _ = force_convert({"arr": None}, TestForceConvertContainerIsolation._array_def())
        r1["arr"].append("X")

        assert constant.TYPE_DEFAULT_VALUE_DICT["array"] == []

        r2, _ = force_convert({"arr": None}, TestForceConvertContainerIsolation._array_def())
        assert r2["arr"] == []

    @staticmethod
    def test_object_default_inplace_write_does_not_pollute():
        """首次返回值原地写入后，全局默认值保持空且第二次返回干净副本。"""
        from jiuwen.orchestration.flow.utils import force_convert

        r1, _ = force_convert({"obj": None}, TestForceConvertContainerIsolation._object_def())
        r1["obj"]["injected"] = "X"

        assert constant.TYPE_DEFAULT_VALUE_DICT["object"] == {}

        r2, _ = force_convert({"obj": None}, TestForceConvertContainerIsolation._object_def())
        assert r2["obj"] == {}

    @staticmethod
    def test_empty_string_array_optional_path_isolated(configured_array_default):
        """可选 array 参数空串路径（utils 空串分支）同样不泄漏引用。"""
        from jiuwen.orchestration.flow.utils import force_convert

        # 非必填 + 空串 → 走 TYPE_DEFAULT_VALUE_DICT.get(ARRAY) 分支
        r1, _ = force_convert({"arr": ""},
                              [{"id": "arr", "type": "array",
                                "schema": {"id": "", "type": "string"},
                                "required": False}])
        r1["arr"].append("X")

        assert constant.TYPE_DEFAULT_VALUE_DICT["array"] == []

    @staticmethod
    def test_flow_input_component_default_isolated(configured_array_default):
        """FlowInput 组件消费点：非必填空值默认不污染全局。"""
        from jiuwen.extension.workflow_node.flow_input import FlowInputUtils

        config = {
            "userFields": {"inputs": [
                {"id": "arr", "type": "array", "required": False,
                 "schema": {"id": "", "type": "string"}},
            ]},
        }
        # fill_inputs（FlowInputUtils 静态方法）：values 为空 → 非必填走类型默认值
        filled = FlowInputUtils.fill_inputs({}, {}, config)

        assert isinstance(filled.get("arr"), list)
        # 原地修改不污染全局
        filled["arr"].append("X")
        assert constant.TYPE_DEFAULT_VALUE_DICT["array"] == []

    @staticmethod
    def test_consecutive_calls_return_independent_copies(configured_array_default):
        """连续两次调用返回互相独立的副本（非同一对象）。"""
        from jiuwen.orchestration.flow.utils import force_convert

        r1, _ = force_convert({"arr": None}, TestForceConvertContainerIsolation._array_def())
        r2, _ = force_convert({"arr": None}, TestForceConvertContainerIsolation._array_def())

        assert r1["arr"] is not r2["arr"]
        assert r1["arr"] == r2["arr"] == []

    @staticmethod
    def test_scalar_defaults_still_shared_immutably():
        """标量默认值不可变，入口直返（无拷贝开销）。"""
        from jiuwen.orchestration.flow.constant import get_type_default_value

        assert get_type_default_value("string") == ""
        assert get_type_default_value("integer") == constant.TYPE_DEFAULT_VALUE_DICT["integer"]
        assert get_type_default_value("error") is None

    @staticmethod
    def test_object_default_not_shared_with_singleton():
        """空 object 默认值是拷贝，就地写入不污染全局单例。"""
        v1 = Start._transform_type("object", "", "x")

        assert v1 is not constant.TYPE_DEFAULT_VALUE_DICT["object"]

        v1["polluted"] = True
        assert constant.TYPE_DEFAULT_VALUE_DICT["object"] == {}

        v2 = Start._transform_type("object", "", "y")
        assert v2 == {}

    @staticmethod
    def test_packaged_scalar_defaults():
        """随包配置保留非字符串标量的空值。"""
        assert Start._transform_type("integer", "", "x") is None
        assert Start._transform_type("number", "", "x") is None
        assert Start._transform_type("boolean", "", "x") is None
        assert Start._transform_type("string", "", "x") == ""


class TestUserInputMemoryVarStructuralPassThrough:
    """修复3：string 声明收结构值原样透传（不做 str 强转）。"""

    @staticmethod
    def _start_with_string_var():
        return Start({"preDefinedFields": {"inputs": [{
            "id": "memory", "type": "object",
            "schema": [{"id": "s1", "type": "string", "default_value": ""}],
        }]}})

    @staticmethod
    def test_string_declared_dict_value_passes_through():
        """string 声明 + dict 上报：原样透传，不产出 Python repr。"""
        start = TestUserInputMemoryVarStructuralPassThrough._start_with_string_var()

        result = start._user_input_memory_var({"global_variables": {"s1": {"a": 1}}})

        # 修复前：str({'a': 1}) → "{'a': 1}"（单引号非 JSON）
        assert result["s1"] == {"a": 1}

    @staticmethod
    def test_string_declared_list_value_passes_through():
        """string 声明 + list 上报：原样透传。"""
        start = TestUserInputMemoryVarStructuralPassThrough._start_with_string_var()

        result = start._user_input_memory_var({"global_variables": {"s1": [1, 2]}})

        assert result["s1"] == [1, 2]

    @staticmethod
    def test_null_string_var_still_normalized_to_empty():
        """显式 null 的 string 变量仍归一为 ''（修复保留该语义）。"""
        start = TestUserInputMemoryVarStructuralPassThrough._start_with_string_var()

        result = start._user_input_memory_var({"global_variables": {"s1": None}})

        assert result["s1"] == ""

    @staticmethod
    def test_scalar_string_coercion_unchanged():
        """标量值（int/float/bool→string）的强转行为保持。"""
        start = TestUserInputMemoryVarStructuralPassThrough._start_with_string_var()

        result = start._user_input_memory_var(
            {"global_variables": {"s1": 123}}
        )

        assert result["s1"] == "123"

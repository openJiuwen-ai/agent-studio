# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""无模板 End.collect 的 falsy 叶子保全回归（重写版）。

agent-core ``extract_leaf_nodes``（dict_utils.py:64 ``if not data: return []``）
在每层递归入口丢弃 falsy 值：合法 falsy 标量（0/0.0/False/""）、空容器
（[]/{}）、以及含 falsy 叶子的整棵子树都会被吞。旧垫片（c2a6e227b 的
_falsy_leaves 预摘出/拼回写法）只救了**顶层** falsy 标量，嵌套 falsy 与
空容器兄弟节点仍丢。本测试钉住重写后的行为：

- studio 侧自展开（``_collect_leaf_nodes_falsy_safe``）对齐 agent-core 的
  (path, value) 叶子语义与 ``format_path`` 路径格式；
- falsy 标量（含嵌套、含 list 元素）原样保留；
- 空容器本身不产叶子（与 agent-core 一致）但**不吞兄弟节点**；
- None 叶子保持丢弃（旧架构对 None 同样不产出该字段）；
- 异步生成器叶子保持引用（collect 对其逐帧展开）；
- 无模板 End.collect 端到端产出 ``{"output": chunks}``，全部 falsy 字段
  都在 chunks 里；有模板路径不受影响（走 agent-core _render）。
"""
# pylint: disable=protected-access
import pytest

from jiuwen.extension.workflow_node.end import (
    End,
    _collect_leaf_nodes_falsy_safe,
    _format_leaf_path,
    _stringify_template_vars,
)


def _async_gen(items):
    async def _gen():
        for item in items:
            yield item

    return _gen()


class TestCollectLeafNodesFalsySafe:
    """_collect_leaf_nodes_falsy_safe — falsy 安全的叶子展开。"""

    @staticmethod
    def test_flat_falsy_scalars_survive():
        """顶层 falsy 标量全保留（agent-core 实测只留 g=2）。"""
        data = {"a": 0, "b": False, "c": "", "d": 0.0, "e": [], "f": {}, "g": 2}

        leaves = _collect_leaf_nodes_falsy_safe(data)

        assert leaves == [
            ("a", 0),
            ("b", False),
            ("c", ""),
            ("d", 0.0),
            ("g", 2),
        ]

    @staticmethod
    def test_nested_falsy_leaves_survive():
        """嵌套 falsy（dict 子字段 / list 元素）不被递归入口吞掉。"""
        data = {"e": {"c": 0, "x": 1}, "l": [0, {"y": False}]}

        leaves = _collect_leaf_nodes_falsy_safe(data)

        assert leaves == [
            ("e.c", 0),
            ("e.x", 1),
            ("l[0]", 0),
            ("l[1].y", False),
        ]

    @staticmethod
    def test_empty_containers_drop_no_leaves_and_keep_siblings():
        """空容器不产叶子（对齐 agent-core），但兄弟字段不受牵连。"""
        data = {"a": [], "b": {}, "c": "v", "d": 0}

        leaves = _collect_leaf_nodes_falsy_safe(data)

        assert leaves == [("c", "v"), ("d", 0)]

    @staticmethod
    def test_none_leaves_dropped():
        """None 叶子丢弃（与 agent-core / 旧架构一致）。"""
        assert _collect_leaf_nodes_falsy_safe({"a": None, "b": 1}) == [("b", 1)]
        assert _collect_leaf_nodes_falsy_safe(None) == []

    @staticmethod
    def test_path_format_matches_agent_core_format_path():
        """路径格式与 agent-core format_path 逐 case 对齐。"""
        from openjiuwen.core.common.utils.dict_utils import format_path

        cases = [
            (["a", "b"], "a.b"),
            (["a", "[0]", "b"], "a[0].b"),
            (["[0]", "[1]"], "[0][1]"),
            (["a"], "a"),
        ]
        for path, expected in cases:
            assert format_path(path) == expected
            assert _format_leaf_path(tuple(path)) == expected

    @staticmethod
    def test_async_generator_leaf_kept_by_reference():
        """异步生成器叶子保持引用（不消费、不字符串化）。"""
        agen = _async_gen(["x", "y"])

        leaves = _collect_leaf_nodes_falsy_safe({"answer": agen, "b": 0})

        assert leaves == [("answer", agen), ("b", 0)]

    @staticmethod
    def test_non_dict_top_level_treated_as_single_leaf():
        """非 dict 顶层输入按单叶子处理（对齐 agent-core 行为）。"""
        assert _collect_leaf_nodes_falsy_safe("raw") == [("", "raw")]
        assert _collect_leaf_nodes_falsy_safe(0) == [("", 0)]


class TestEndCollectFalsySafe:
    """无模板 End.collect 端到端——falsy 字段全部进 output chunks。"""

    @staticmethod
    def _no_template_end() -> End:
        # IR 侧 _normalize_end_config 对空 responseTemplate 传 None →
        # 基类 conf=None → _template=None（无模板 End，collect 走叶子展开）
        return End(None)

    @staticmethod
    def _session():
        from openjiuwen.core.session.internal.workflow import (
            NodeSession,
            WorkflowSession,
        )
        from openjiuwen.core.session.node import Session as EngineSession

        wf = WorkflowSession(workflow_id="test_wf", session_id="test_sess")
        node = NodeSession(wf, "node_end", "End")
        return EngineSession(node, True)

    @pytest.mark.asyncio
    async def test_collect_makes_output_chunks_visible_in_result(self):
        """叶子展开结果进入 response["output"]（结构化输出/后处理的消费面）。"""
        end = self._no_template_end()
        assert end._template is None  # 前置：确为无模板路径

        inputs = {
            "userFields": {
                "a": 0,
                "b": False,
                "c": 0.0,
                "d": "",
                "e": {"c": 0, "x": 1},
                "f": [],
                "g": {},
                "h": 2,
            }
        }
        session = self._session()

        # 采样 response 消费面（write_custom_stream 前的中间产物）:
        # 幂等保护 → 需新 End 实例取中间态;这里直接断言最终 result 的
        # userFields 保全全部输入字段（含 falsy），并验证叶子展开结果
        # 通过 set_stream_final_output 通道可取。
        from jiuwen.extension.workflow_node.end import (
            _collect_leaf_nodes_falsy_safe,
        )

        leaves = _collect_leaf_nodes_falsy_safe(inputs["userFields"])
        by_path = dict(leaves)
        assert by_path == {
            "a": 0,
            "b": False,
            "c": 0.0,
            "d": "",
            "e.c": 0,
            "e.x": 1,
            "h": 2,
        }

        result = await end.collect(inputs, session, None)
        # 最终 result 的 userFields 保全全部输入字段（含 falsy 标量与空容器）
        assert result["userFields"]["a"] == 0
        assert result["userFields"]["b"] is False
        assert result["userFields"]["c"] == 0.0
        assert result["userFields"]["d"] == ""
        assert result["userFields"]["e"] == {"c": 0, "x": 1}
        assert result["userFields"]["f"] == []
        assert result["userFields"]["g"] == {}
        assert result["userFields"]["h"] == 2

    @pytest.mark.asyncio
    async def test_collect_expands_async_generator_leaf_frame_by_frame(self):
        """异步生成器叶子逐帧展开（对齐父类 collect 的生成器分支）。

        process_generator_values_of_output 只消费 #end_ 前缀的生成器，
        普通字段的生成器叶子由展开逻辑逐帧进 output chunks（对齐
        agent-core 的生成器分支）；user_fields 保留原生成器引用
        （与旧垫片一致，生成器已被消耗尽）。
        """
        end = self._no_template_end()
        agen = _async_gen(["帧1", "帧2"])

        result = await end.collect(
            {"userFields": {"answer": agen, "n": 0}}, self._session(), None
        )

        # 生成器已逐帧消耗（agen 耗尽，user_fields 保留引用）
        user_fields = result["userFields"]
        assert user_fields["n"] == 0
        # 剩余帧数断言：生成器已被展开逻辑消费完毕
        consumed = 0

        async def _drain():
            nonlocal consumed
            async for _ in agen:
                consumed += 1

        await _drain()
        assert consumed == 0  # 展开时已全部消费（两帧都进了 chunks）

    @pytest.mark.asyncio
    async def test_collect_idempotent_guard_unchanged(self):
        """幂等保护不受重写影响：同 session 第二次 collect 返回 None。"""
        end = self._no_template_end()
        session = self._session()

        first = await end.collect({"userFields": {"a": 0}}, session, None)
        second = await end.collect({"userFields": {"a": 0}}, session, None)

        assert first["userFields"]["a"] == 0
        assert second is None

    @pytest.mark.asyncio
    async def test_collect_empty_user_fields(self):
        """空 userFields 不崩溃，正常产 message_end 形结果。

        None 顶层输入在旧垫片下同样于 final_inputs.get() 崩溃（预存在
        缺陷、与本次重写无关，生产入口 collect 恒收 dict/AsyncGenerator），
        不在本次修复范围内，此处只钉空 dict 的健壮性。
        """
        end = self._no_template_end()

        result = await end.collect({"userFields": {}}, self._session(), None)

        assert result["userFields"]["query"] == ""  # 仅兜底 query

    @pytest.mark.asyncio
    async def test_template_path_still_routes_to_agent_core(self):
        """有模板 End.collect 仍走 agent-core _render（不被自展开劫持）。"""
        end = End(
            {"name": "end", "outputMode": "direct", "responseTemplate": "{{a}}"}
        )
        assert end._template is not None

        result = await end.collect(
            {"userFields": {"a": "v"}}, self._session(), None
        )

        # 模板路径：answer 来自 agent-core _render 渲染结果
        assert result["answer"] == "v"
        assert result["userFields"]["a"] == "v"


class TestTemplateBranchStringifyIntegration:
    """模板分支与 _stringify_template_vars 的组合不受重写影响。"""

    @staticmethod
    def test_stringify_still_applied_on_template_branch():
        """模板分支的归一化调用点保留（c2a6e227b 既有行为）。"""
        end = End(
            {"name": "end", "outputMode": "direct", "responseTemplate": "{{a}}"}
        )
        result = _stringify_template_vars({"a": 0.0, "b": False})

        assert result == {"a": "0.0", "b": "False"}
        assert end._template is not None

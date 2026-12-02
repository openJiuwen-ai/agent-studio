# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""TemplateUtils.render_template 修复补丁回归测试。

覆盖两类回归：
1. 含字面量 ``}}`` 的结构化输出模板渲染后不丢字符；
2. QA 节点 ``message_end`` 事件的 ``answer`` 可被 ``json.loads``。
"""
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.workflow.components.flow.end_comp import TemplateUtils

from agent_runtime.patch import template_utils
from jiuwen.extension.workflow_node.flow_qa import FlowQA, QAState


@pytest.fixture
def _patched_template_utils():
    """应用修复补丁，测试结束后恢复原始 render_template。

    测试进程内可能已由 workflow_runner 应用过模板掩码 patch；这里保存当前
    函数，测试期间替换为修复版，结束后恢复，避免污染其他用例。
    """
    original_render = TemplateUtils.__dict__.get("render_template")
    had_patched_flag = "_render_template_patched" in TemplateUtils.__dict__
    original_patched_flag = TemplateUtils.__dict__.get(
        "_render_template_patched", False
    )
    template_utils.apply()
    yield
    TemplateUtils.render_template = original_render
    if had_patched_flag:
        TemplateUtils._render_template_patched = original_patched_flag
    else:
        try:
            delattr(TemplateUtils, "_render_template_patched")
        except AttributeError:
            pass


class TestRenderTemplateLiteralBraces:
    """含字面量 ``}}`` 的模板渲染不丢字符。"""

    @staticmethod
    def test_literal_double_braces_are_preserved(_patched_template_utils):
        template = '{"a":"123","b":"abc","c":{}}'
        assert TemplateUtils.render_template(template, {}) == template

    @staticmethod
    def test_placeholder_and_literal_braces_render_valid_json(
        _patched_template_utils,
    ):
        template = '{"a":"{{a}}","b":"{{b}}","c":{}}'
        result = TemplateUtils.render_template(template, {"a": "123", "b": "abc"})
        assert result == '{"a":"123","b":"abc","c":{}}'
        assert json.loads(result) == {"a": "123", "b": "abc", "c": {}}


class TestFlowQAStructMessage:
    """QA 节点结构化输出 message_end.answer 可被 json.loads。"""

    @pytest.mark.asyncio
    async def test_message_end_answer_is_valid_json(self, _patched_template_utils):
        session = MagicMock()
        session.get_component_id.return_value = "node_qa"
        session.get_workflow_id.return_value = "wf"
        session.get_session_id.return_value = "sess"
        session.write_custom_stream = AsyncMock()

        qa = FlowQA(
            {
                "name": "qa",
                "needReply": False,
                "isStructMessage": True,
                "struct_output_template": (
                    '{"a":"{{_NODE_OUTPUT}}","b":"abc","c":{}}'
                ),
                "enable_history": False,
            }
        )

        await qa._write_interaction_stream(
            session, "123", "node_qa", False, QAState(inputs={})
        )

        assert session.write_custom_stream.await_count == 2
        end_streams = [
            call.args[0]
            for call in session.write_custom_stream.call_args_list
            if call.args[0].get("type") == "message_end"
        ]
        assert len(end_streams) == 1
        end_stream = end_streams[0]
        assert end_stream["data"]["answer"] == '{"a":"123","b":"abc","c":{}}'
        assert json.loads(end_stream["data"]["answer"]) == {
            "a": "123",
            "b": "abc",
            "c": {},
        }
        assert end_stream["data"]["origin_answer"] == "123"
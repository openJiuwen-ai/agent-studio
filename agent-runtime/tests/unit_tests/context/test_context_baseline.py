# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
# pylint: disable=protected-access
"""上下文处理行为基线测试（Issue #1475 超长上下文压缩）。

目的：在实施压缩功能前表征当前行为，作为改造后回归对比的锚点。
实施压缩后，本文件中的用例已按新语义演进（窗口行为不变、压缩行为新增）：
- 窗口截断与信息丢弃行为属于 L0 滑动窗口，压缩实施后必须保持；
- "无压缩处理器注册"类断言演进为"压缩未启用时无压缩行为"；
- from_config_dict 对 compression 键的解析演进为"正确解析"。
"""

import pytest

from jiuwen.context.base import ContextConfig
from jiuwen.context.engine import ContextEngine


def _make_react_engine(history_size: int):
    """复刻 react_agent_runner._create_agent 的上下文引擎配置。"""
    from openjiuwen.core.context_engine.context_engine import ContextEngine as OjContextEngine
    from openjiuwen.core.context_engine.schema.config import ContextEngineConfig

    return OjContextEngine(
        config=ContextEngineConfig(default_window_round_num=history_size + 1)
    )


async def _add_plain_rounds(context, rounds: int, sentinel_prefix: str):
    """逐轮添加 user + assistant 终答（无工具调用）。"""
    from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

    for idx in range(rounds):
        await context.add_messages(
            [
                UserMessage(
                    role="user",
                    content=f"[{sentinel_prefix}-R{idx}] user question {idx}",
                ),
                AssistantMessage(
                    role="assistant",
                    content=f"[{sentinel_prefix}-R{idx}] assistant answer {idx}",
                ),
            ]
        )


def _window_text(window) -> str:
    """窗口内全部消息文本拼接。"""
    parts: list = []
    for message in window.get_messages():
        parts.append(str(message.content))
    return "\n".join(parts)


def _history_contains(history: list, fragment: str) -> bool:
    """会话历史中是否有消息包含指定片段。"""
    for item in history:
        if fragment in str(item.get("content")):
            return True
    return False


class TestReactWindowBaseline:
    """ReAct 管道现状：仅滑动窗口，超窗轮次整段丢弃（信息全损）。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_window_drops_rounds_beyond_history_size():
        engine = _make_react_engine(history_size=2)
        context = await engine.create_context(
            context_id="baseline_window", history_messages=[]
        )
        await _add_plain_rounds(context, rounds=6, sentinel_prefix="S")

        window = await context.get_context_window()
        window_text = _window_text(window)

        # 窗口仅保留最近 2~3 轮（未完成轮也计一轮的边界语义）
        assert "[S-R0]" not in window_text, "早于窗口的轮次应被整段丢弃"
        assert "[S-R1]" not in window_text, "早于窗口的轮次应被整段丢弃"
        assert "[S-R5]" in window_text, "最近一轮必须保留"
        assert len(window.get_messages()) <= 3 * 2, "窗口消息数受轮数窗口约束"

    @staticmethod
    @pytest.mark.asyncio
    async def test_history_keeps_growing_beyond_window():
        """引擎内历史全量保留，仅组装窗口时截断——上下文体积持续膨胀。"""
        engine = _make_react_engine(history_size=2)
        context = await engine.create_context(
            context_id="baseline_growth", history_messages=[]
        )
        await _add_plain_rounds(context, rounds=10, sentinel_prefix="G")
        assert len(context.get_messages()) == 20, "无压缩时引擎内历史应全量累积"


class TestReactAgentNoCompression:
    """ReActAgentRunner 现状：不注册任何上下文压缩处理器。"""

    @staticmethod
    def test_create_agent_registers_no_context_processors():
        from unittest.mock import MagicMock, patch

        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        ir_json = {"agentId": "agent-1", "configs": {"modelConfig": {"historySize": 1}}}
        config = MagicMock()
        with patch(
            "agent_runtime.runner.react_agent_runner.ReActAgentConfig",
            return_value=config,
        ), patch(
            "agent_runtime.runner.react_agent_runner.ReActAgent",
            return_value=MagicMock(),
        ):
            getattr(runner, "_create_agent")(ir_json)

        # 基线断言：当前 runner 从不调用 configure_context_processors
        config.configure_context_processors.assert_not_called()


class TestControllerPipelineBaseline:
    """Controller 管道现状：压缩未启用时无任何压缩行为。"""

    @staticmethod
    def test_default_engine_registers_no_async_processor():
        engine = ContextEngine(context_config=ContextConfig(), model=None)
        assert engine._executor._async_executor._pending_processors == [], (
            "压缩未启用时引擎不应注册任何异步处理器（实施后语义：默认关闭）"
        )

    @staticmethod
    @pytest.mark.asyncio
    async def test_history_grows_unbounded_without_compression():
        engine = ContextEngine(context_config=ContextConfig(), model=None)
        large_content = "review finding: " + "x" * 2000  # 单条 ~500 估算 token
        for idx in range(12):
            engine.add_messages(
                [
                    {"role": "user", "content": f"round {idx} question"},
                    {"role": "tool", "name": "search", "content": large_content,
                     "tool_call_id": f"call_{idx}"},
                    {"role": "assistant", "content": f"round {idx} answer"},
                ]
            )
        # 12 轮 × 超过单条压缩触发阈值（4096）——基线：历史原样保留
        assert len(engine.get_messages()) == 36
        history = engine.get_latest_k_chat_history_dict(20)
        assert _history_contains(history, large_content[:32]), (
            "基线状态：超过触发阈值的历史未被任何机制压缩"
        )


class TestContextConfigForwardCompat:
    """ContextConfig compression 解析（实施后语义：正确解析并校验）。"""

    @staticmethod
    def test_from_config_dict_parses_compression():
        conf = ContextConfig.from_config_dict(
            {
                "openMemory": False,
                "conversationVariables": [],
                "compression": {"enable": True, "tokensThreshold": 100},
            }
        )
        assert conf.enable_memory is False
        assert conf.mem_variables == []
        assert conf.compression.enable is True
        assert conf.compression.tokens_threshold == 100
        assert conf.compression.messages_threshold == 200  # 缺省回退

    @staticmethod
    def test_from_config_dict_defaults_on_empty():
        conf = ContextConfig.from_config_dict({})
        assert conf.enable_memory is False
        assert conf.mem_variables == []
        assert conf.compression.enable is False
        assert conf.compression.tokens_threshold == 10000

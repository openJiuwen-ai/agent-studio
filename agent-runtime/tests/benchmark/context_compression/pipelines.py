# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""被测管道复刻（Issue #1475 上下文压缩基准）。

直接驱动生产代码使用的真实 ContextEngine 管道（压缩发生层），不 mock 管道本身：

1. ReactPipeline   —— 复刻 react_agent_runner._create_agent 的上下文配置
                      （openjiuwen ContextEngine + default_window_round_num 滑动窗口，
                      当前生产行为：无任何压缩处理器）；
2. ControllerPipeline —— 复刻 jiuwen Controller 链路（本地 ContextEngine，
                      add_user/assistant/function_message + get_latest_k_chat_history_dict，
                      当前生产行为：仅按 chat_history_max_turn 轮数截断）。
"""

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

_RUNTIME_ROOT = str(Path(__file__).resolve().parents[3])
if _RUNTIME_ROOT not in sys.path:
    # 基准脚本既支持 `python -m` 也支持直接执行，直接执行时需把 runtime 根目录
    # 加入模块搜索路径才能导入 tests/jiuwen 包（对齐 model_service conftest 既有写法）
    sys.path.insert(0, _RUNTIME_ROOT)  # pylint: disable=no-use-sys-path-insert

from tests.benchmark.context_compression.fake_models import (  # noqa: E402
    FakeJiuwenModel,
    FakeOpenjiuwenModel,
)
from tests.benchmark.context_compression.metrics import (  # noqa: E402
    Timer,
    base_message_texts,
    dict_message_texts,
    estimate_tokens_messages,
    retention_ratio,
    rss_mb,
)

# 基准用压缩预设（post 模式）：阈值足够低以保证所有场景均触发压缩
BENCHMARK_COMPRESSION_PRESET = {
    "enable": True,
    "tokensThreshold": 5000,
    "messagesThreshold": 40,
    "messagesToKeep": 12,
    "keepLastRound": True,
    "compressionTargetTokens": 1800,
    "toolResultTokensThreshold": 8000,
}


class ReactPipeline:
    """openjiuwen ContextEngine 管道（ReAct 模式复刻）。

    compression 为 None 时复刻基线行为（仅滑动窗口）；提供 dict 时按
    react_agent_runner._configure_compression 的分层策略注册压缩处理器
    （摘要模型注入 FakeOpenjiuwenModel，离线确定性）。
    """

    name = "react"
    uses_openjiuwen = True

    def __init__(
        self,
        history_size: int,
        system_prompt_tokens: int = 100,
        compression: dict = None,
    ):
        from openjiuwen.core.context_engine.context_engine import ContextEngine
        from openjiuwen.core.context_engine.schema.config import ContextEngineConfig
        from openjiuwen.core.foundation.llm import SystemMessage

        from tests.benchmark.context_compression.scenarios import filler_text

        # 与 react_agent_runner._create_agent 完全一致：
        # 窗口轮数 = history_size + 1（ContextEngine 把未完成的当前 user 轮也计为一轮）
        self.history_size = history_size
        self.compression = compression
        self.engine = ContextEngine(
            config=ContextEngineConfig(default_window_round_num=history_size + 1)
        )
        self._system_messages = [
            SystemMessage(
                role="system",
                content=filler_text(system_prompt_tokens, 999),
            )
        ]
        self._processors = None
        if compression:
            self._processors = self._build_processors(compression)
        self._context: Optional[Any] = None

    @staticmethod
    def _build_processors(compression: dict):
        from openjiuwen.core.context_engine.processor.compressor import (
            dialogue_compressor as dc_module,
        )
        from openjiuwen.core.context_engine.processor.compressor.dialogue_compressor import (
            DialogueCompressorConfig,
        )
        from openjiuwen.core.context_engine.processor.offloader.tool_result_budget_processor import (
            ToolResultBudgetProcessorConfig,
        )

        # 注入假摘要模型（离线确定性；与生产构造路径一致：Model(client, request)）
        dc_module.Model = FakeOpenjiuwenModel

        # 与生产 build_react_processors 相同的推导约束：
        # trim_size 必须不大于 large_message_threshold（MessageOffloader 校验）
        tool_budget = compression.get("toolResultTokensThreshold", 8000)
        large_message_threshold = max(1000, tool_budget // 2)
        trim_size = max(200, large_message_threshold // 4)
        return [
            (
                "ToolResultBudgetProcessor",
                ToolResultBudgetProcessorConfig(
                    tokens_threshold=tool_budget,
                    large_message_threshold=large_message_threshold,
                    trim_size=trim_size,
                ),
            ),
            (
                "DialogueCompressor",
                DialogueCompressorConfig(
                    tokens_threshold=compression.get("tokensThreshold", 10000),
                    messages_threshold=compression.get("messagesThreshold", 200),
                    messages_to_keep=compression.get("messagesToKeep", 30),
                    keep_last_round=compression.get("keepLastRound", True),
                    compression_target_tokens=compression.get(
                        "compressionTargetTokens", 1800
                    ),
                ),
            ),
        ]

    async def setup(self) -> None:
        kwargs = {}
        if self._processors is not None:
            kwargs["processors"] = self._processors
        self._context = await self.engine.create_context(
            context_id="benchmark_react", history_messages=[], **kwargs
        )

    async def run_round(self, messages: List[Any], sentinels_so_far: List[str]) -> Dict[str, Any]:
        if self._context is None:
            raise RuntimeError("ReactPipeline.run_round called before setup()")
        with Timer() as t_add:
            await self._context.add_messages(messages)
        with Timer() as t_win:
            window = await self._context.get_context_window(
                system_messages=self._system_messages
            )
        stat = window.statistic
        window_texts = base_message_texts(window.get_messages())
        total_rounds = len(sentinels_so_far)
        return {
            "context_total_messages": len(self._context.get_messages()),
            "window_messages": len(window.get_messages()),
            "window_total_tokens": stat.total_tokens,
            "window_user_tokens": stat.user_message_tokens,
            "window_assistant_tokens": stat.assistant_message_tokens,
            "window_tool_tokens": stat.tool_message_tokens + stat.tool_tokens,
            "add_messages_latency_ms": t_add.ms,
            "get_window_latency_ms": t_win.ms,
            "sentinel_retention": retention_ratio(window_texts, sentinels_so_far),
            "dropped_rounds": max(0, total_rounds - self.history_size),
            "rss_mb": rss_mb(),
        }

    async def settle(self) -> None:
        """ReAct 链路压缩在 add_messages 钩子内同步完成，无需等待。"""
        return

    async def teardown(self) -> None:
        await self.engine.clear_context()


class ControllerPipeline:
    """本地 jiuwen ContextEngine 管道（Controller 模式复刻）。

    compression 为 None 时复刻基线行为（仅轮数截断）；提供 dict 时启用
    本地 HistoryCompressor（摘要模型注入 FakeJiuwenModel）。
    """

    name = "controller"
    uses_openjiuwen = False

    def __init__(self, chat_history_max_turn: int, compression: dict = None):
        from jiuwen.context.base import CompressionConfig, ContextConfig
        from jiuwen.context.engine import ContextEngine

        # 与 Controller 链路生产配置一致：chat_history_max_turn 默认 20
        self.history_size = chat_history_max_turn
        self.compression = compression
        compression_config = None
        model = None
        if compression:
            compression_config = CompressionConfig(
                enable=True,
                tokens_threshold=compression.get("tokensThreshold", 10000),
                messages_threshold=compression.get("messagesThreshold", 200),
                messages_to_keep=compression.get("messagesToKeep", 30),
                keep_last_round=compression.get("keepLastRound", True),
                compression_target_tokens=compression.get(
                    "compressionTargetTokens", 1800
                ),
            )
            model = FakeJiuwenModel()
        self.engine = ContextEngine(
            context_config=(
                ContextConfig(compression=compression_config)
                if compression_config
                else ContextConfig()
            ),
            model=model,
        )

    async def setup(self) -> None:
        return

    async def run_round(self, round_dicts: List[Dict[str, Any]], sentinels_so_far: List[str]) -> Dict[str, Any]:
        with Timer() as t_add:
            self.engine.add_messages(round_dicts)
        with Timer() as t_win:
            history = self.engine.get_latest_k_chat_history_dict(self.history_size)
        window_texts = dict_message_texts(history)
        total_rounds = len(sentinels_so_far)
        return {
            "context_total_messages": len(self.engine.get_messages()),
            "window_messages": len(history),
            "window_total_tokens": estimate_tokens_messages(history),
            "add_messages_latency_ms": t_add.ms,
            "get_window_latency_ms": t_win.ms,
            "sentinel_retention": retention_ratio(window_texts, sentinels_so_far),
            "dropped_rounds": max(0, total_rounds - self.history_size),
            "rss_mb": rss_mb(),
        }

    async def settle(self) -> None:
        """给后台压缩任务留出执行窗口（仅压缩模式需要）。"""
        if self.compression:
            import asyncio

            await asyncio.sleep(0.7)

    async def teardown(self) -> None:
        return

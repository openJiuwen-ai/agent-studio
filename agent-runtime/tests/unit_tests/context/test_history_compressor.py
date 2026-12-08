# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
# pylint: disable=protected-access
"""HistoryCompressor（Controller 链路超长上下文压缩，Issue #1475）单元测试。"""

import asyncio
from types import SimpleNamespace
from typing import List

import pytest

from jiuwen.context.accessor.handler import ContextHandler
from jiuwen.context.base import (
    CompressionConfig,
    ContextConfig,
    ContextWindow,
)
from jiuwen.context.history import (
    CONTEXT_SUMMARY_MARKER,
    CONTEXT_SUMMARY_PREAMBLE,
    ConversationHistory,
    ConversationMessage,
    context_summary_body,
)
from jiuwen.context.memory import MemoryContext
from jiuwen.context.processor.factory import ProcessorFactory
from jiuwen.context.processor.history_compressor import (
    HistoryCompressor,
    HistoryCompressorConfig,
)


class _FakeModel:
    """可控的摘要模型桩。"""

    def __init__(self, content: str = "摘要内容" * 5):
        self._content = content
        self.calls: List = []

    async def ainvoke(self, inputs, **kwargs):
        self.calls.append(inputs)
        return SimpleNamespace(content=self._content)


class _FailingModel:
    async def ainvoke(self, inputs, **kwargs):
        raise RuntimeError("model unavailable")


def _make_messages(rounds: int, content_tokens: int = 300) -> List[ConversationMessage]:
    """rounds 轮对话，每轮 user + tool 结果 + assistant 终答。"""
    messages: List[ConversationMessage] = []
    filler = "x" * (content_tokens * 4)
    for idx in range(rounds):
        messages.append(
            ConversationMessage(role="user", content=f"round {idx} question {filler}")
        )
        messages.append(
            ConversationMessage(
                role="tool",
                name="search",
                content=f"tool result {idx} {filler}",
                tool_call_id=f"call_{idx}",
            )
        )
        messages.append(
            ConversationMessage(role="assistant", content=f"round {idx} answer {filler}")
        )
    return messages


def _make_compressor(model, **overrides) -> HistoryCompressor:
    config = HistoryCompressorConfig(
        tokens_threshold=overrides.pop("tokens_threshold", 10000),
        messages_threshold=overrides.pop("messages_threshold", 12),
        messages_to_keep=overrides.pop("messages_to_keep", 6),
        **overrides,
    )
    return HistoryCompressor(config, model)


def _contents_of(messages) -> List:
    """提取消息内容列表（显式循环，避免推导式）。"""
    contents: List = []
    for message in messages:
        contents.append(message.content)
    return contents


class TestCondition:
    """触发条件（condition 为父类约定的 async 方法）。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_no_model_never_triggers():
        compressor = _make_compressor(None)
        window = ContextWindow(chat_history=_make_messages(5))
        assert await compressor.condition(window) is False

    @staticmethod
    @pytest.mark.asyncio
    async def test_below_threshold_not_triggered():
        compressor = _make_compressor(_FakeModel(), tokens_threshold=10**9)
        window = ContextWindow(chat_history=_make_messages(3))
        assert await compressor.condition(window) is False

    @staticmethod
    @pytest.mark.asyncio
    async def test_tokens_threshold_triggered():
        compressor = _make_compressor(_FakeModel(), tokens_threshold=100)
        window = ContextWindow(chat_history=_make_messages(3, content_tokens=50))
        assert await compressor.condition(window) is True

    @staticmethod
    @pytest.mark.asyncio
    async def test_messages_threshold_triggered():
        compressor = _make_compressor(
            _FakeModel(), tokens_threshold=10**9, messages_threshold=5
        )
        window = ContextWindow(chat_history=_make_messages(3))  # 9 条消息
        assert await compressor.condition(window) is True

    @staticmethod
    @pytest.mark.asyncio
    async def test_backoff_blocks_condition():
        compressor = _make_compressor(_FakeModel())
        compressor._retry_not_before = 10**12  # 遥远的未来
        window = ContextWindow(chat_history=_make_messages(50))
        assert await compressor.condition(window) is False


class TestSplitHistory:
    """切分与保护规则。"""

    @staticmethod
    def test_protects_last_round_and_tail():
        compressor = _make_compressor(_FakeModel(), messages_to_keep=3)
        messages = _make_messages(10)  # 30 条
        _, _, split, existing = compressor._split_history(messages)
        # 尾部保护 messages_to_keep，且最后一个 user 起始的轮次整体保护
        last_user = -1
        for idx, message in enumerate(messages):
            if message.role == "user":
                last_user = idx
        assert split <= last_user
        assert existing is None

    @staticmethod
    def test_existing_summary_extracted_after_anchor():
        compressor = _make_compressor(_FakeModel(), messages_to_keep=3)
        messages = _make_messages(10)
        anchor = messages[0]
        summary_msg = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}上一轮摘要"
        )
        # 生产形态：压缩后的历史头部为 [锚点, 滚动摘要]
        head = [anchor, summary_msg] + messages[1:]
        anchor_end, region_start, _, existing = compressor._split_history(head)
        assert anchor_end == 1
        assert region_start == 2, "头部摘要块剥离后进入滚动替换"
        assert existing == "上一轮摘要", "上一版摘要正文（去前言）参与增量更新"

    @staticmethod
    def test_anchor_detected_for_first_user_message():
        compressor = _make_compressor(_FakeModel(), messages_to_keep=3)
        messages = _make_messages(10)
        anchor_end, region_start, _, existing = compressor._split_history(messages)
        assert anchor_end == 1, "首条用户消息应作为锚点层"
        assert region_start == 1
        assert existing is None

    @staticmethod
    def test_head_summary_without_anchor_kept_as_pseudo_anchor():
        """锚点缺失的历史头部为滚动摘要块：按伪锚点原样置顶（评审意见）。

        锚点判定先于摘要块判定——首条 user 消息无条件按锚点处理，头部摘要块
        因此保留原文、不再被当成上一轮滚动摘要剥离替换。
        """
        compressor = _make_compressor(_FakeModel(), messages_to_keep=3)
        messages = _make_messages(10)
        summary_msg = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}上一轮滚动摘要"
        )
        anchor_end, region_start, _, existing = compressor._split_history(
            [summary_msg] + messages
        )
        assert anchor_end == 1, "头部摘要块按伪锚点原样置顶保留"
        assert region_start == 1
        assert existing is None, "伪锚点不再经 existing_summary 通道参与滚动替换"

    @staticmethod
    def test_split_avoids_orphan_tool_head():
        # 每轮 [user, tool, assistant] x5 共 15 条；messages_to_keep=5 时
        # split=10 恰落在 round3 的 tool 消息上，应前移越过孤立 tool
        compressor = _make_compressor(_FakeModel(), messages_to_keep=5)
        messages = _make_messages(5)
        _, _, split, _ = compressor._split_history(messages)
        assert messages[10].role == "tool", "前置条件：split 原始落点应为 tool 消息"
        assert split == 11, "切分点应前移越过孤立 tool 消息"
        assert messages[split].role != "tool"


class TestSummaryBlockDetection:
    """摘要块严格判定与锚点先行（评审意见回归）。"""

    @staticmethod
    def test_is_context_summary_requires_full_preamble():
        """摘要块判定必须命中完整前言头部：裸子串/裸标记开头都不算。"""
        # 标记出现在内容中段（用户引用/粘贴片段）→ 不是摘要块
        marker_mid = ConversationMessage(
            role="user",
            content=f"上文里的 {CONTEXT_SUMMARY_MARKER} 是什么？继续任务",
        )
        assert ConversationHistory.is_context_summary(marker_mid) is False
        # 以裸标记开头但无 processor 元数据行 → 不是摘要块
        bare_prefix = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_MARKER} 旧格式摘要"
        )
        assert ConversationHistory.is_context_summary(bare_prefix) is False
        # 完整前言头部 → 是摘要块
        full = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}摘要正文"
        )
        assert ConversationHistory.is_context_summary(full) is True
        # 非 user 角色 → 不是摘要块
        assistant = ConversationMessage(
            role="assistant", content=CONTEXT_SUMMARY_PREAMBLE
        )
        assert ConversationHistory.is_context_summary(assistant) is False
        assert ConversationHistory.is_context_summary(None) is False

    @staticmethod
    def test_context_summary_body_strips_preamble():
        """摘要正文提取：剥离完整前言，元数据不残留进滚动摘要输入。"""
        body = context_summary_body(f"{CONTEXT_SUMMARY_PREAMBLE}已查北京。")
        assert body == "已查北京。"
        assert "processor:" not in body
        assert "authority:" not in body
        assert context_summary_body(None) == ""
        assert context_summary_body("") == ""

    @staticmethod
    def test_split_history_anchor_first_when_first_user_matches_preamble():
        """评审核心场景：用户把上一会话摘要块原文粘贴为首条消息继续任务，
        首条 user 消息必须无条件按锚点保留，不被当成上一轮滚动摘要吞掉。
        """
        compressor = _make_compressor(_FakeModel(), messages_to_keep=3)
        messages = _make_messages(10)
        pasted = ConversationMessage(
            role="user",
            content=f"{CONTEXT_SUMMARY_PREAMBLE}上一会话摘要。请继续任务。",
        )
        anchor_end, region_start, _, existing = compressor._split_history(
            [pasted] + messages
        )
        assert anchor_end == 1, "首条 user 消息无条件按锚点保留"
        assert region_start == 1
        assert existing is None, "粘贴的摘要块不得被当成上一轮滚动摘要"

        # 标记位于内容中段的用户消息 → 同样按锚点处理
        mid_text = ConversationMessage(
            role="user",
            content=f"任务目标（含 {CONTEXT_SUMMARY_MARKER} 字样）：继续",
        )
        anchor_end, region_start, _, existing = compressor._split_history(
            [mid_text] + messages
        )
        assert anchor_end == 1 and region_start == 1 and existing is None

    @staticmethod
    @pytest.mark.asyncio
    async def test_first_user_message_with_marker_not_swallowed():
        """端到端：含标记文本的首条用户消息在压缩后原样保留、原文不进摘要输入。"""
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        compressor = _make_compressor(model, messages_to_keep=3, messages_threshold=12)
        anchor = ConversationMessage(
            role="user",
            content=f"总任务（引用 {CONTEXT_SUMMARY_MARKER} 字样）：查遍城市天气",
        )
        rest = _make_messages(6)
        window = ContextWindow(chat_history=[anchor] + rest)

        new_window = await compressor.arun(window)
        new_messages = new_window.chat_history

        assert new_messages[0] is anchor, "锚点（含标记文本的用户消息）原样保留"
        assert new_messages[0].content.startswith("总任务（引用"), "锚点原文不得被替换"
        assert anchor.content not in str(model.calls[0]), "锚点不应进入摘要输入"
        # 新滚动摘要（完整前言格式）紧随锚点之后
        assert ConversationHistory.is_context_summary(new_messages[1]) is True

    @staticmethod
    @pytest.mark.asyncio
    async def test_compressed_summary_carries_full_preamble():
        """压缩器产出的摘要消息必须以完整前言开头（严格判定的产出侧口径）。"""
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        compressor = _make_compressor(model, messages_to_keep=3, messages_threshold=12)
        messages = _make_messages(6)
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)

        summary = new_window.chat_history[1]
        assert summary.content.startswith(CONTEXT_SUMMARY_PREAMBLE)
        assert ConversationHistory.is_context_summary(summary) is True
        # 压缩器对模型输出做了 strip，正文与 strip 后的摘要一致
        assert context_summary_body(summary.content) == model._content.strip()


class TestArun:
    """压缩主流程。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_successful_compression_replaces_old_with_summary():
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        compressor = _make_compressor(model, messages_to_keep=6, messages_threshold=12)
        messages = _make_messages(6)  # 18 条
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)
        new_messages = new_window.chat_history

        # 锚点（首条用户消息=任务目标）原样保留，摘要紧随其后
        assert new_messages[0] is messages[0]
        assert new_messages[1].role == "user"
        assert CONTEXT_SUMMARY_MARKER in new_messages[1].content
        # 保护尾部保留（18 条中旧区被压缩，尾部 6 条保留）
        assert new_messages[-6:] == messages[-6:]
        # 模型被调用一次
        assert len(model.calls) == 1

    @staticmethod
    @pytest.mark.asyncio
    async def test_anchor_first_user_message_preserved_verbatim():
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        compressor = _make_compressor(model, messages_to_keep=3, messages_threshold=12)
        messages = _make_messages(6)
        anchor_content = messages[0].content
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)

        assert new_window.chat_history[0] is messages[0]
        assert new_window.chat_history[0].content == anchor_content
        assert anchor_content not in str(model.calls[0]), "锚点不应进入摘要输入"

    @staticmethod
    @pytest.mark.asyncio
    async def test_summary_inherits_compressed_intents():
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        compressor = _make_compressor(model, messages_to_keep=3, messages_threshold=12)
        messages = _make_messages(6)
        messages[0].intent = ["anchor_intent"]
        messages[1].intent = ["search"]
        messages[4].intent = ["summarize", "search"]
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)

        summary_msgs = []
        for message in new_window.chat_history:
            if CONTEXT_SUMMARY_MARKER in (message.content or ""):
                summary_msgs.append(message)
        assert len(summary_msgs) == 1
        assert summary_msgs[0].intent == ["search", "summarize"], "压缩层 intent 去重保序合并"

    @staticmethod
    @pytest.mark.asyncio
    async def test_custom_summary_prompt_with_braces_and_history_placeholder():
        model = _FakeModel(content="这是摘要：" + "要点 " * 50)
        prompt = '{"task":"summarize"} 请压缩：{history} 目标 {target_tokens}'
        compressor = _make_compressor(
            model,
            messages_to_keep=3,
            messages_threshold=12,
            summary_prompt=prompt,
        )
        messages = _make_messages(6)
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)

        assert CONTEXT_SUMMARY_MARKER in new_window.chat_history[1].content
        sent = str(model.calls[0])
        assert '{"task":"summarize"}' in sent, "自定义提示词花括号不应引发 KeyError"
        assert "round 1 question" in sent, "{history} 应注入待压缩对话"
        assert "1800" in sent, "{target_tokens} 应注入目标长度"

    @staticmethod
    @pytest.mark.asyncio
    async def test_llm_failure_returns_original_and_schedules_retry():
        compressor = _make_compressor(_FailingModel(), messages_to_keep=3)
        messages = _make_messages(6)
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)
        assert new_window is window, "失败时应原样返回"
        assert await compressor.condition(window) is False, "退避期内不应再次触发"

    @staticmethod
    @pytest.mark.asyncio
    async def test_invalid_summary_returns_original():
        # 摘要比原文还长 → 视为失效
        huge_summary = "无意义重复" * 10000
        compressor = _make_compressor(_FakeModel(content=huge_summary), messages_to_keep=3)
        messages = _make_messages(6)
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)
        assert new_window is window

    @staticmethod
    @pytest.mark.asyncio
    async def test_enable_history_false_messages_preserved():
        model = _FakeModel(content="摘要：" + "要点 " * 20)
        compressor = _make_compressor(model, messages_to_keep=3, messages_threshold=12)
        messages = _make_messages(5)
        hidden = ConversationMessage(
            role="user", content="intent query", enable_history=False
        )
        messages.insert(1, hidden)
        window = ContextWindow(chat_history=messages)

        new_window = await compressor.arun(window)
        contents = _contents_of(new_window.chat_history)
        assert "intent query" in contents, "enable_history=False 消息应原样保留"
        # 且不进入摘要文本（模型输入不含它）
        dialog_text = str(model.calls[0])
        assert "intent query" not in dialog_text


class TestHandlerUpdate:
    """压缩结果回写。"""

    @staticmethod
    def test_update_replaces_history_atomically():
        history = ConversationHistory()
        handler = ContextHandler(history, MemoryContext())
        new_messages = [
            ConversationMessage(role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}s"),
            ConversationMessage(role="user", content="q"),
            ConversationMessage(role="assistant", content="a"),
        ]
        handler.update_compressed_history(ContextWindow(chat_history=new_messages))
        assert history.msgs == new_messages

    @staticmethod
    def test_update_merges_concurrent_appends():
        history = ConversationHistory()
        handler = ContextHandler(history, MemoryContext())
        messages = _make_messages(2)
        history.msgs = list(messages)
        # 压缩窗口基于快照（尾部 3 条 + 摘要）
        snapshot = [
            ConversationMessage(role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}s")
        ] + messages[-3:]
        # 压缩期间新追加一条消息
        appended = ConversationMessage(role="user", content="new round question")
        history.msgs.append(appended)
        handler.update_compressed_history(ContextWindow(chat_history=snapshot))
        contents = _contents_of(history.msgs)
        assert "new round question" in contents, "并发追加的消息不能丢失"


class TestEngineWiring:
    """ContextEngine 压缩接线。"""

    @staticmethod
    def test_compression_disabled_by_default():
        from jiuwen.context.engine import ContextEngine

        engine = ContextEngine(context_config=ContextConfig(), model=None)
        assert engine._compression_started is False
        assert engine._executor._async_executor._pending_processors == []

    @staticmethod
    def test_compression_enabled_registers_processor():
        from jiuwen.context.engine import ContextEngine

        context_config = ContextConfig(
            compression=CompressionConfig(enable=True, tokens_threshold=5000)
        )
        engine = ContextEngine(context_config=context_config, model=_FakeModel())
        assert engine._compression_started is True
        pending = engine._executor._async_executor._pending_processors
        assert len(pending) == 1
        assert isinstance(pending[0], HistoryCompressor)
        assert pending[0]._config.tokens_threshold == 5000
        engine.end_compression()

    @staticmethod
    def test_compression_without_model_not_started():
        from jiuwen.context.engine import ContextEngine

        context_config = ContextConfig(compression=CompressionConfig(enable=True))
        engine = ContextEngine(context_config=context_config, model=None)
        assert engine._compression_started is False

    @staticmethod
    def test_factory_registration():
        assert "history_compressor" in ProcessorFactory().registered_processors
        assert (
            ProcessorFactory().registered_processors["history_compressor"]
            is HistoryCompressor
        )


class TestAsyncExecutorLifecycle:
    """异步执行器生命周期：end_run 之后不得被 resume 兜底重新拉起，也不叠加处理器实例。"""

    @staticmethod
    def build_executor():
        from jiuwen.context.executor.async_executor import AsyncContextExecutor

        return AsyncContextExecutor(
            handler=ContextHandler(ConversationHistory(), MemoryContext()), model=None
        )

    @staticmethod
    def build_processor() -> HistoryCompressor:
        config = HistoryCompressorConfig(
            messages_threshold=1000, tokens_threshold=10**9
        )
        return HistoryCompressor(config, _FakeModel())

    @staticmethod
    def test_end_run_clears_pending_and_blocks_ensure_running():
        executor = TestAsyncExecutorLifecycle.build_executor()
        executor.add_processor(TestAsyncExecutorLifecycle.build_processor())
        assert len(executor._pending_processors) == 1

        executor.end_run()

        assert executor._pending_processors == []
        assert executor._stopped is True
        # 无事件循环时 start_run 本就会失败；此处验证的是已停止状态下兜底重试直接短路
        executor.ensure_running()
        assert executor._main_coroutine is None
        assert executor._pending_processors == []

    @staticmethod
    def test_callbacks_do_not_refill_after_stop():
        executor = TestAsyncExecutorLifecycle.build_executor()
        processor = TestAsyncExecutorLifecycle.build_processor()
        executor.end_run()

        # 在途任务在停止后才完成/异常：不得把处理器回填
        executor._process_finished(processor)
        executor._process_abnormal(processor)

        assert executor._pending_processors == []

    @staticmethod
    def test_restart_after_stop_registers_single_processor():
        executor = TestAsyncExecutorLifecycle.build_executor()
        executor.add_processor(TestAsyncExecutorLifecycle.build_processor())
        executor.end_run()

        executor.add_processor(TestAsyncExecutorLifecycle.build_processor())
        executor.start_run()

        assert len(executor._pending_processors) == 1, "旧实例不得残留导致重复压缩"
        assert executor._stopped is False

    @staticmethod
    @pytest.mark.asyncio
    async def test_ensure_running_does_not_revive_ended_loop():
        executor = TestAsyncExecutorLifecycle.build_executor()
        executor.add_processor(TestAsyncExecutorLifecycle.build_processor())
        executor.start_run()
        assert executor._main_coroutine is not None

        executor.end_run()
        await asyncio.sleep(0)
        executor.resume()
        executor.ensure_running()

        assert executor._main_coroutine is None
        assert executor._pending_processors == []

    @staticmethod
    @pytest.mark.asyncio
    async def test_start_awaits_async_condition():
        """执行器必须 await 异步 condition：条件为假（空历史）时不触发压缩，处理器回填待处理列表。

        回归背景：此前 _start 对 condition 未 await，协程对象恒为真值，条件判断形同虚设。
        """
        from jiuwen.context.base import ContextConstant

        executor = TestAsyncExecutorLifecycle.build_executor()
        compressor = TestAsyncExecutorLifecycle.build_processor()
        executor.add_processor(compressor)
        executor.start_run()
        await asyncio.sleep(ContextConstant.DEFAULT_ASYNC_TASK_LOOP_PERIOD + 0.2)

        assert compressor._model.calls == [], "条件为假时不应触发摘要调用"
        assert executor._pending_processors == [compressor], "未触发的处理器应回填待处理列表"
        executor.end_run()
        await asyncio.sleep(0)


class TestSummaryStickiness:
    """窗口取数的摘要粘附。"""

    @staticmethod
    def test_get_messages_by_turn_prepends_summary():
        history = ConversationHistory()
        messages = _make_messages(5)
        summary = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}滚动摘要"
        )
        history.msgs = [summary] + messages
        # 取最近 2 轮：摘要应粘附头部
        result = history.get_messages_by_turn(2)
        assert result[0] is summary
        assert result[-1] is messages[-1]

    @staticmethod
    def test_get_messages_by_turn_without_summary_unchanged():
        history = ConversationHistory()
        messages = _make_messages(5)
        history.msgs = list(messages)
        result = history.get_messages_by_turn(2)
        assert result[0] is messages[-6], "无摘要时行为与基线一致"

    @staticmethod
    def test_get_messages_by_turn_pins_anchor_and_summary():
        history = ConversationHistory()
        messages = _make_messages(5)
        anchor = messages[0]
        summary = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}滚动摘要"
        )
        history.msgs = [anchor, summary] + messages[1:]
        result = history.get_messages_by_turn(2)
        assert result[0] is anchor, "锚点（任务目标）应粘附窗口头部"
        assert result[1] is summary, "滚动摘要应紧随锚点粘附"
        assert result[-1] is messages[-1]

    @staticmethod
    def test_pinned_prefix_user_text_with_marker_is_not_summary():
        """含标记文本的首条 user 消息按锚点粘附，其后的真实滚动摘要不漏粘。

        评审场景：旧口径裸子串判定会把该消息当成头部摘要、只粘附它自身，
        导致真实滚动摘要被窗口截断丢弃。
        """
        history = ConversationHistory()
        messages = _make_messages(5)
        anchor = ConversationMessage(
            role="user", content=f"任务目标里带 {CONTEXT_SUMMARY_MARKER} 字样"
        )
        summary = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}滚动摘要"
        )
        history.msgs = [anchor, summary] + messages[1:]
        result = history.get_messages_by_turn(2)
        assert result[0] is anchor, "含标记文本的首条 user 消息按锚点粘附"
        assert result[1] is summary, "真实滚动摘要仍需粘附"
        assert result[-1] is messages[-1]

    @staticmethod
    def test_pinned_prefix_double_head_summaries():
        """锚点缺失的历史头部为两块滚动摘要（伪锚点 + 最新版）：都粘附窗口头部。"""
        history = ConversationHistory()
        messages = _make_messages(5)
        old_summary = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}第一版滚动摘要"
        )
        new_summary = ConversationMessage(
            role="user", content=f"{CONTEXT_SUMMARY_PREAMBLE}第二版滚动摘要"
        )
        history.msgs = [old_summary, new_summary] + messages
        result = history.get_messages_by_turn(2)
        assert result[0] is old_summary
        assert result[1] is new_summary
        assert result[-1] is messages[-1]


class TestCompressionConfigParsing:
    """IR compression 配置解析（自定义提示词）。"""

    @staticmethod
    def test_parses_summary_prompt():
        config = ContextConfig.from_config_dict(
            {
                "compression": {
                    "enable": True,
                    "summaryPrompt": "压缩：{history}",
                }
            }
        )
        assert config.compression.summary_prompt == "压缩：{history}"

    @staticmethod
    def test_defaults_when_summary_prompt_missing():
        config = ContextConfig.from_config_dict({"compression": {"enable": True}})
        assert config.compression.summary_prompt == ""

    @staticmethod
    def test_invalid_summary_prompt_type_raises():
        with pytest.raises(Exception):
            ContextConfig.from_config_dict(
                {"compression": {"enable": True, "summaryPrompt": 123}}
            )

    @staticmethod
    def test_json_null_fields_fall_back_to_defaults():
        """JSON null 按缺省处理（与 ReAct 链路 from_ir 的容错口径一致），不得抛错。"""
        config = ContextConfig.from_config_dict(
            {
                "compression": {
                    "enable": None,
                    "summaryPrompt": None,
                    "keepLastRound": None,
                    "tokensThreshold": None,
                }
            }
        )
        assert config.compression.enable is False
        assert config.compression.summary_prompt == ""
        assert config.compression.keep_last_round is True
        assert config.compression.tokens_threshold == 10000

    @staticmethod
    @pytest.mark.parametrize(
        "field", ["tokensThreshold", "messagesThreshold", "messagesToKeep", "compressionTargetTokens"]
    )
    @pytest.mark.parametrize("value", [0, -5])
    def test_non_positive_threshold_raises(field, value):
        """pydantic 不在赋值时校验 gt=0，非正阈值必须显式拒绝（否则压缩每轮必触发）。"""
        with pytest.raises(Exception):
            ContextConfig.from_config_dict({"compression": {"enable": True, field: value}})

    @staticmethod
    def test_invalid_enable_type_still_raises():
        """null 容错不得放宽类型校验：非布尔 enable 仍是配置错误。"""
        with pytest.raises(Exception):
            ContextConfig.from_config_dict({"compression": {"enable": "yes"}})

    @staticmethod
    def test_disabled_skips_field_validation():
        """关闭压缩时不校验其余字段（与 ReAct 链路 from_ir 口径一致），非法阈值不中断执行。"""
        config = ContextConfig.from_config_dict(
            {
                "compression": {
                    "enable": False,
                    "tokensThreshold": 0,
                    "messagesThreshold": 1,
                    "messagesToKeep": 5,
                    "summaryPrompt": 123,
                }
            }
        )
        assert config.compression.enable is False
        assert config.compression.tokens_threshold == 10000, "关闭态保持缺省值，非法值不写入"

    @staticmethod
    def test_enabled_still_validates_threshold_order():
        """开启压缩时跨字段约束仍生效。"""
        with pytest.raises(Exception):
            ContextConfig.from_config_dict(
                {"compression": {"enable": True, "messagesThreshold": 5, "messagesToKeep": 5}}
            )

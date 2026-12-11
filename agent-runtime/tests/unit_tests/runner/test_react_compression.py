# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
# pylint: disable=protected-access
"""超长上下文压缩（Issue #1475）配置解析与 ReAct 链路接线测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_runtime.runner.context.compression import (
    CompressionSettings,
    build_context_engine_config_overrides,
    build_react_processors,
)


def _ir_with_compression(compression: dict) -> dict:
    return {
        "agentId": "agent-1",
        "configs": {
            "modelConfig": {"historySize": 20},
            "context": {"openMemory": False, "compression": compression},
        },
    }


def _processor_names(processors) -> list:
    """提取处理器注册名列表（显式循环，避免推导式）。"""
    names: list = []
    for name, _ in processors:
        names.append(name)
    return names


def _model_factory(fake):
    """返回替换 flat_history_compressor.Model 的工厂（具名函数，避免 lambda）。"""

    def _factory(client, request):
        return fake

    return _factory


def _invoked_text(parts) -> str:
    """拼接一次模型调用中全部消息的文本。"""
    texts: list = []
    for part in parts:
        texts.append(str(getattr(part, "content", "")))
    return "\n".join(texts)


def _roles(parts) -> list:
    """提取一次模型调用中全部消息的角色。"""
    roles: list = []
    for part in parts:
        roles.append(getattr(part, "role", ""))
    return roles


class _ContextStub:
    """压缩器上下文桩：get_messages 返回既有消息，set_messages 记录压缩结果。"""

    def __init__(self, messages=None):
        self.messages = list(messages or [])
        self.new_msgs = None

    def get_messages(self):
        return self.messages

    def set_messages(self, msgs):
        self.new_msgs = msgs


class TestCompressionSettingsFromIr:
    """IR configs.context.compression 解析。"""

    @staticmethod
    def test_enabled_config_parsed():
        settings = CompressionSettings.from_ir(
            _ir_with_compression(
                {
                    "enable": True,
                    "tokensThreshold": 5000,
                    "messagesThreshold": 100,
                    "messagesToKeep": 10,
                    "keepLastRound": False,
                    "compressionTargetTokens": 900,
                    "toolResultTokensThreshold": 4000,
                    "enableRecall": True,
                }
            )
        )
        assert settings is not None
        assert settings.tokens_threshold == 5000
        assert settings.messages_threshold == 100
        assert settings.messages_to_keep == 10
        assert settings.keep_last_round is False
        assert settings.compression_target_tokens == 900
        assert settings.tool_result_tokens_threshold == 4000
        assert settings.enable_recall is True

    @staticmethod
    def test_defaults_applied_when_fields_missing():
        settings = CompressionSettings.from_ir(
            _ir_with_compression({"enable": True})
        )
        assert settings is not None
        assert settings.tokens_threshold == 10000
        assert settings.messages_threshold == 200
        assert settings.messages_to_keep == 30
        assert settings.keep_last_round is True
        assert settings.compression_target_tokens == 1800
        assert settings.tool_result_tokens_threshold == 8000
        assert settings.enable_recall is False
        assert settings.summary_prompt == ""

    @staticmethod
    def test_summary_prompt_parsed():
        settings = CompressionSettings.from_ir(
            _ir_with_compression(
                {
                    "enable": True,
                    "summaryPrompt": "压缩：{history}",
                }
            )
        )
        assert settings is not None
        assert settings.summary_prompt == "压缩：{history}"

    @staticmethod
    @pytest.mark.parametrize(
        "ir_json",
        [
            {},
            {"configs": {}},
            {"configs": {"context": {}}},
            {"configs": {"context": {"compression": {}}}},
            {"configs": {"context": {"compression": {"enable": False}}}},
            {"configs": {"context": {"compression": None}}},
            {"configs": None},
            {"configs": {"context": "invalid"}},
        ],
    )
    def test_disabled_or_missing_returns_none(ir_json):
        assert CompressionSettings.from_ir(ir_json) is None

    @staticmethod
    def test_invalid_fields_fallback_to_default():
        settings = CompressionSettings.from_ir(
            _ir_with_compression(
                {"enable": True, "tokensThreshold": "not-a-number", "keepLastRound": "yes"}
            )
        )
        assert settings is not None
        assert settings.tokens_threshold == 10000
        assert settings.keep_last_round is True

    @staticmethod
    def test_cross_field_violation_disables_compression():
        settings = CompressionSettings.from_ir(
            _ir_with_compression(
                {"enable": True, "messagesThreshold": 10, "messagesToKeep": 20}
            )
        )
        assert settings is None, "messagesToKeep >= messagesThreshold 时应禁用压缩"


class TestBuildReactProcessors:
    """分层压缩处理器构建。"""

    @staticmethod
    def test_builds_layered_processors_in_order():
        settings = CompressionSettings()
        processors = build_react_processors(settings, None, None)

        assert _processor_names(processors) == [
            "ToolResultBudgetProcessor",
            "FlatHistoryCompressor",
        ]
        tool_budget = processors[0][1]
        flat = processors[1][1]
        assert tool_budget.tokens_threshold == settings.tool_result_tokens_threshold
        assert tool_budget.large_message_threshold >= 500
        assert flat.tokens_threshold == settings.tokens_threshold
        assert flat.messages_threshold == settings.messages_threshold
        assert flat.messages_to_keep == settings.messages_to_keep
        assert flat.keep_last_round is True
        assert flat.compression_target_tokens == settings.compression_target_tokens
        assert flat.summary_prompt == ""

    @staticmethod
    def test_summary_prompt_passed_to_flat_compressor():
        settings = CompressionSettings(summary_prompt="压缩：{history}")
        processors = build_react_processors(settings, None, None)
        flat = processors[1][1]
        assert flat.summary_prompt == "压缩：{history}"

    @staticmethod
    def test_model_configs_passed_through():
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        model_config = ModelRequestConfig(model="test-model")
        model_client_config = ModelClientConfig(
            client_provider="openai", api_key="k", api_base="http://test"
        )
        processors = build_react_processors(
            CompressionSettings(), model_config, model_client_config
        )
        flat = processors[1][1]
        assert flat.model.model_name == "test-model"
        assert flat.model_client.api_base == "http://test"

    @staticmethod
    def test_processors_instantiable_with_derived_configs():
        """构建出的处理器配置必须能通过处理器构造校验（真实实例化）。"""
        from agent_runtime.runner.context.flat_history_compressor import (
            FlatHistoryCompressor,
        )
        from openjiuwen.core.context_engine.processor.offloader.tool_result_budget_processor import (
            ToolResultBudgetProcessor,
        )
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        model_config = ModelRequestConfig(model="test-model")
        model_client_config = ModelClientConfig(
            client_provider="openai", api_key="k", api_base="http://test"
        )
        for settings in (
            CompressionSettings(),  # 默认参数
            CompressionSettings(tool_result_tokens_threshold=8000),
            CompressionSettings(tool_result_tokens_threshold=12000),
        ):
            processors = build_react_processors(
                settings, model_config, model_client_config
            )
            tool_budget = ToolResultBudgetProcessor(processors[0][1])
            flat = FlatHistoryCompressor(processors[1][1])
            assert tool_budget.config.trim_size <= tool_budget.config.large_message_threshold
            assert flat.processor_type() == "FlatHistoryCompressor"


class TestContextEngineConfigOverrides:
    """ContextEngineConfig 覆盖项。"""

    @staticmethod
    def test_overrides_enable_tiktoken_and_recall_switch():
        overrides = build_context_engine_config_overrides(CompressionSettings())
        assert overrides["enable_tiktoken_counter"] is True
        assert overrides["compression_recall_config"].enabled is False

        overrides = build_context_engine_config_overrides(
            CompressionSettings(enable_recall=True)
        )
        assert overrides["compression_recall_config"].enabled is True


class TestReactAgentCompressionWiring:
    """ReActAgentRunner._create_agent 压缩接线。"""

    @staticmethod
    def test_compression_enabled_registers_processors():
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        ir_json = _ir_with_compression({"enable": True})
        config = MagicMock()
        llm_comp_config = SimpleNamespace(
            model_config=ModelRequestConfig(model="test-model"),
            model_client_config=ModelClientConfig(
                client_provider="openai", api_key="k", api_base="http://test"
            ),
        )
        with patch(
            "agent_runtime.runner.react_agent_runner.ReActAgentConfig",
            return_value=config,
        ), patch(
            "agent_runtime.runner.react_agent_runner.ReActAgent",
            return_value=MagicMock(),
        ):
            getattr(runner, "_create_agent")(
                ir_json, llm_comp_config=llm_comp_config
            )

        config.configure_context_processors.assert_called_once()
        processors = config.configure_context_processors.call_args[0][0]
        assert _processor_names(processors) == [
            "ToolResultBudgetProcessor",
            "FlatHistoryCompressor",
        ]
        # ContextEngineConfig 覆盖项已生效
        assert config.context_engine_config.enable_tiktoken_counter is True

    @staticmethod
    def test_compression_enabled_without_llm_config_skips_registration():
        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        config = MagicMock()
        with patch(
            "agent_runtime.runner.react_agent_runner.ReActAgentConfig",
            return_value=config,
        ), patch(
            "agent_runtime.runner.react_agent_runner.ReActAgent",
            return_value=MagicMock(),
        ):
            getattr(runner, "_create_agent")(
                _ir_with_compression({"enable": True}), llm_comp_config=None
            )

        config.configure_context_processors.assert_not_called()

    @staticmethod
    def test_compression_disabled_keeps_baseline_behavior():
        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        config = MagicMock()
        llm_comp_config = SimpleNamespace(
            model_config=MagicMock(), model_client_config=MagicMock()
        )
        with patch(
            "agent_runtime.runner.react_agent_runner.ReActAgentConfig",
            return_value=config,
        ), patch(
            "agent_runtime.runner.react_agent_runner.ReActAgent",
            return_value=MagicMock(),
        ):
            getattr(runner, "_create_agent")(
                {
                    "agentId": "agent-1",
                    "configs": {"modelConfig": {"historySize": 1}},
                },
                llm_comp_config=llm_comp_config,
            )

        config.configure_context_processors.assert_not_called()


class TestSeedHistoryProcessorsWiring:
    """种子历史必须携带压缩处理器（Issue #1475 缺陷回归）。

    缺陷背景：ContextEngine 按 session_id+context_id 缓存上下文，池命中时
    忽略 processors 参数。_seed_conversation_history 每轮对话先执行且此前
    不带 processors，导致 ReActAgent._init_context 后续带 processors 的
    create_context 命中缓存、压缩处理器永远不挂载（多轮对话零触发）。
    """

    @staticmethod
    def _build_processors():
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        return build_react_processors(
            CompressionSettings(),
            ModelRequestConfig(model="test-model"),
            ModelClientConfig(
                client_provider="openai", api_key="k", api_base="http://test"
            ),
        )

    @pytest.mark.asyncio
    async def test_context_pool_swallows_processors_on_cache_hit(self):
        """框架行为实证：池命中后 processors 参数被忽略（缺陷机理）。"""
        from openjiuwen.core.context_engine.context_engine import ContextEngine
        from openjiuwen.core.context_engine.schema.config import ContextEngineConfig

        engine = ContextEngine(config=ContextEngineConfig(default_window_round_num=21))
        processors = self._build_processors()

        # 种子调用不带 processors → 入池
        ctx1 = await engine.create_context(
            context_id="seed_pool_case", history_messages=[], processors=None
        )
        # 后续带 processors 的调用 → 命中池 → 返回同一实例且无处理器
        ctx2 = await engine.create_context(
            context_id="seed_pool_case", processors=processors
        )
        assert ctx2 is ctx1, "池命中应返回同一上下文实例"
        assert len(ctx2._processors) == 0, "池命中时 processors 被忽略（缺陷实证）"

    @pytest.mark.asyncio
    async def test_seed_history_passes_processors_to_context(self):
        """_seed_conversation_history 必须把 processors 传给 create_context。"""
        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        engine = MagicMock()
        engine.create_context = AsyncMock(return_value=MagicMock())
        engine.save_contexts = AsyncMock()
        processors = self._build_processors()
        agent = SimpleNamespace(
            context_engine=engine,
            _config=SimpleNamespace(context_processors=processors),
        )
        session = object()

        with patch(
            "agent_runtime.runner.react_agent_runner.convert_conversation_history",
            return_value=[],
        ):
            await getattr(runner, "_seed_conversation_history")(
                agent, session, [MagicMock()], enable_history=True
            )

        engine.create_context.assert_awaited_once_with(
            session=session,
            history_messages=[],
            processors=processors,
        )
        engine.save_contexts.assert_awaited_once_with(session)

    @staticmethod
    @pytest.mark.asyncio
    async def test_seed_history_without_processors_keeps_none():
        """压缩未开启时（context_processors=None）种子行为与基线一致。"""
        from agent_runtime.runner.react_agent_runner import ReActAgentRunner

        runner = ReActAgentRunner(api_key="test")
        engine = MagicMock()
        engine.create_context = AsyncMock(return_value=MagicMock())
        engine.save_contexts = AsyncMock()
        agent = SimpleNamespace(
            context_engine=engine,
            _config=SimpleNamespace(context_processors=None),
        )
        session = object()

        with patch(
            "agent_runtime.runner.react_agent_runner.convert_conversation_history",
            return_value=[],
        ):
            await getattr(runner, "_seed_conversation_history")(
                agent, session, [MagicMock()], enable_history=True
            )

        engine.create_context.assert_awaited_once_with(
            session=session,
            history_messages=[],
            processors=None,
        )


class TestFlatHistoryCompressor:
    """平铺历史压缩处理器（缺陷 6 修复）测试。

    生产历史结构（manager Redis 会话）：工具结果以 assistant 角色原始 JSON
    存储，无 ToolMessage/tool_calls。框架 DialogueCompressor 在该结构下
    每轮恒为 2 条消息（block_message_count=2，不可压缩）——本组用例验证
    FlatHistoryCompressor 能正确识别并压缩该结构。
    """

    @staticmethod
    def flat_history(rounds: int, tool_jsons: int = 2) -> list:
        """构造生产形态的平铺历史：user + assistant 们（含工具结果 JSON）。"""
        from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

        messages = []
        for i in range(rounds):
            messages.append(UserMessage(content=f"用户问题{i}：查询城市{i}的天气"))
            messages.append(AssistantMessage(content=f"好的，马上查询城市{i}！"))
            for j in range(tool_jsons):
                messages.append(
                    AssistantMessage(
                        content='{"errCode": 0, "city": "city%d", "temp": "%d度", '
                        '"wind": "东北风%d级", "humidity": "%d%%"}' % (i, j + 10, j + 1, j + 40)
                    )
                )
            messages.append(AssistantMessage(content=f"查询完成！城市{i}当前气温（j+10）度，适合出行。"))
        return messages

    @staticmethod
    def make_compressor(model=None, **overrides):
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        from agent_runtime.runner.context import flat_history_compressor as fhc

        config = fhc.FlatHistoryCompressorConfig(
            tokens_threshold=overrides.pop("tokens_threshold", 100),
            messages_threshold=overrides.pop("messages_threshold", 200),
            messages_to_keep=overrides.pop("messages_to_keep", 6),
            model=ModelRequestConfig(model="test-model"),
            model_client=ModelClientConfig(
                client_provider="openai", api_key="k", api_base="http://test"
            ),
            **overrides,
        )
        return fhc.FlatHistoryCompressor(config)

    class FakeModel:
        """可控的摘要模型桩：记录每次调用的消息并返回固定内容。"""

        def __init__(self, content="摘要：已查询多城市天气，气温 10-20 度。"):
            self._content = content
            self.calls = []

        async def invoke(self, messages, **kwargs):
            self.calls.append(messages)
            return SimpleNamespace(content=self._content, usage_metadata=None)

    @staticmethod
    def test_split_rounds_groups_tool_jsons_into_round():
        messages = TestFlatHistoryCompressor.flat_history(rounds=3, tool_jsons=2)
        from agent_runtime.runner.context.flat_history_compressor import (
            FlatHistoryCompressor,
        )

        rounds = FlatHistoryCompressor._split_rounds(messages)
        assert len(rounds) == 3
        assert rounds[0][0] == 0 and rounds[0][1] == 5  # user + 4 assistants
        assert rounds[1][0] == 5 and rounds[1][1] == 10

    @staticmethod
    @pytest.mark.asyncio
    async def test_compresses_flat_history_with_tool_jsons():
        """复现生产结构：3 轮（15 条消息）超出阈值 → 压缩为摘要 + 保护尾部。"""
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)

        try:
            messages = TestFlatHistoryCompressor.flat_history(rounds=3, tool_jsons=2)
            compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=6)
            context = _ContextStub()
            event, remaining = await compressor.on_add_messages(context, list(messages))
        finally:
            fhc.Model = original_model_cls

        assert event is not None, "平铺历史应被压缩"
        assert remaining == []
        new_msgs = context.new_msgs
        # 头部为锚点（首条用户消息），摘要块紧随其后
        assert new_msgs[0].content == messages[0].content
        assert "CONVERSATION_HISTORY_BLOCK" in new_msgs[1].content
        assert new_msgs[1].role == "user"
        # 15 条压缩为 锚点 + 1 摘要 + 保护尾部（最近 6 条中的 user 起始轮）
        assert len(new_msgs) < len(messages)
        assert fake.calls, "摘要模型应被调用"

    @staticmethod
    @pytest.mark.asyncio
    async def test_anchor_first_user_message_preserved():
        """锚点层：首条用户消息（任务目标）原样保留、永不进入摘要。"""
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=6)
            messages = TestFlatHistoryCompressor.flat_history(rounds=3, tool_jsons=2)
            context = _ContextStub()
            event, _ = await compressor.on_add_messages(context, list(messages))
        finally:
            fhc.Model = original_model_cls

        assert event is not None
        new_msgs = context.new_msgs
        assert new_msgs[0] is messages[0], "锚点应原样保留在头部"
        assert "CONVERSATION_HISTORY_BLOCK" in new_msgs[1].content
        invoked_text = _invoked_text(fake.calls[0])
        assert "用户问题0" not in invoked_text, "锚点内容不应进入摘要输入"

    @staticmethod
    @pytest.mark.asyncio
    async def test_rolling_compression_with_anchor_and_summary_head():
        """[锚点, 摘要] 头部结构下，下一轮仍能继续压缩摘要后的内容。"""
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=6)
            anchor = fhc.UserMessage(content="总任务：帮我查遍所有城市天气并汇总")
            summary_block = fhc.UserMessage(
                content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}历史摘要：已查北京。"
            )
            history = (
                [anchor, summary_block]
                + TestFlatHistoryCompressor.flat_history(rounds=4, tool_jsons=1)
            )
            context = _ContextStub()
            event, _ = await compressor.on_add_messages(context, list(history))
        finally:
            fhc.Model = original_model_cls

        assert event is not None, "锚点+摘要头部结构下仍应触发压缩"
        new_msgs = context.new_msgs
        assert new_msgs[0] is anchor, "锚点保留"
        assert fhc.SUMMARY_BLOCK_MARKER in new_msgs[1].content, "滚动摘要位于锚点之后"
        invoked_text = _invoked_text(fake.calls[0])
        assert "已查北京" in invoked_text, "上一版摘要应参与增量更新"
        assert len(new_msgs) < len(history)

    @staticmethod
    @pytest.mark.asyncio
    async def test_custom_summary_prompt_with_history_placeholder():
        """自定义提示词：花括号不报错，{history}/{target_tokens} 正确注入。"""
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            compressor = TestFlatHistoryCompressor.make_compressor(
                messages_to_keep=6,
                summary_prompt='{"json": true} 压缩：{history} 目标 {target_tokens}',
            )
            messages = TestFlatHistoryCompressor.flat_history(rounds=3, tool_jsons=1)
            context = _ContextStub()
            event, _ = await compressor.on_add_messages(context, list(messages))
        finally:
            fhc.Model = original_model_cls

        assert event is not None
        invoked_text = _invoked_text(fake.calls[0])
        assert '{"json": true}' in invoked_text
        assert "马上查询城市0" in invoked_text, "{history} 应注入待压缩对话"
        assert "1800" in invoked_text, "{target_tokens} 应注入目标长度"
        # 自定义提示词内嵌 {history} 时仍必须携带 user 消息触发生成
        # （DashScope 等模型服务不接受仅 system 的请求，会返回 400）
        roles = _roles(fake.calls[0])
        assert "user" in roles, "请求必须包含 user 消息"
        assert roles[-1] == "user", "最后一条应为 user 触发消息"

    @staticmethod
    @pytest.mark.asyncio
    async def test_head_summary_without_anchor_kept_as_pseudo_anchor():
        """锚点缺失的历史头部为滚动摘要块：按伪锚点原样置顶、不参与滚动替换。

        锚点判定先于摘要块判定（评审意见）——首条 user 消息无条件按锚点处理，
        头部摘要块因此保留原文，其信息不丢失；后续压缩滚动替换其后新版本摘要。
        """
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=6)
            summary_block = fhc.UserMessage(
                content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}历史摘要：查过北京 10 度。"
            )
            # 4 轮 × 4 条 = 16 条 + 摘要块，保护 6 条后仍有完整轮次可压缩
            history = [summary_block] + TestFlatHistoryCompressor.flat_history(
                rounds=4, tool_jsons=1
            )
            context = _ContextStub(history)
            event, _ = await compressor.on_add_messages(context, [])
        finally:
            fhc.Model = original_model_cls

        assert event is not None
        # 头部摘要块原样保留（伪锚点），新滚动摘要紧随其后
        assert context.new_msgs[0] is summary_block, "头部摘要块应原样置顶保留"
        assert fhc.SUMMARY_BLOCK_MARKER in context.new_msgs[1].content
        assert 0 not in event.messages_to_modify, "伪锚点下标不得进入压缩集合"
        assert len(context.new_msgs) < len(history)
        # 伪锚点正文不再经 existing_summary 通道进入摘要输入（原文已保留在头部）
        invoked_text = _invoked_text(fake.calls[0])
        assert "查过北京 10 度" not in invoked_text

    @staticmethod
    @pytest.mark.asyncio
    async def test_noop_when_below_keep_window():
        compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=30)
        messages = TestFlatHistoryCompressor.flat_history(rounds=2, tool_jsons=1)
        context = _ContextStub()
        event, remaining = await compressor.on_add_messages(context, list(messages))
        assert event is None
        assert remaining == messages, "保护窗口内不压缩，原样返回"

    @staticmethod
    @pytest.mark.asyncio
    async def test_trigger_respects_threshold_and_keep_guard():
        compressor = TestFlatHistoryCompressor.make_compressor(
            tokens_threshold=10**9, messages_to_keep=50
        )
        messages = TestFlatHistoryCompressor.flat_history(rounds=3, tool_jsons=2)
        context = _ContextStub(messages)
        triggered = await compressor.trigger_add_messages(context, [])
        assert triggered is False, "消息数小于保留窗口时不触发"

        compressor = TestFlatHistoryCompressor.make_compressor(
            tokens_threshold=100, messages_to_keep=4
        )
        triggered = await compressor.trigger_add_messages(context, [])
        assert triggered is True, "超 token 阈值触发"

    @staticmethod
    def test_summary_model_binds_request_scoped_auth_when_marked():
        """IR 策略模型（request_scoped_auth 标记）的摘要模型须套请求级认证代理。

        适配背景：主模型经 react_agent_runner._create_llm 由
        bind_request_scoped_auth 包装（FEAT-093），摘要模型复用同一份 client
        配置却由压缩器裸建——不包装则 IR 策略 Agent 的摘要调用缺 X-Auth-Token。
        """
        from agent_runtime.common.request_scoped_model import (
            REQUEST_SCOPED_AUTH_FIELD,
            RequestScopedAuthModel,
        )
        from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            ir_client_config = ModelClientConfig(
                client_provider="openai", api_key="k", api_base="http://test"
            )
            setattr(ir_client_config, REQUEST_SCOPED_AUTH_FIELD, True)
            wrapped = fhc.FlatHistoryCompressor(
                fhc.FlatHistoryCompressorConfig(
                    model=ModelRequestConfig(model="test-model"),
                    model_client=ir_client_config,
                )
            )
            plain = fhc.FlatHistoryCompressor(
                fhc.FlatHistoryCompressorConfig(
                    model=ModelRequestConfig(model="test-model"),
                    model_client=ModelClientConfig(
                        client_provider="openai", api_key="k", api_base="http://test"
                    ),
                )
            )
        finally:
            fhc.Model = original_model_cls

        assert isinstance(wrapped._model, RequestScopedAuthModel)
        assert wrapped._model._model is fake
        assert plain._model is fake, "非 IR 策略不加代理，原样返回"

    @staticmethod
    def test_multipart_user_content_does_not_break_round_split():
        """多模态 list 内容的 user 消息按普通提问切轮，标记检测不得对 list 做字符串操作。"""
        from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

        from agent_runtime.runner.context import flat_history_compressor as fhc

        multipart = UserMessage(
            content=[{"type": "text", "text": "看看这个文件"}, "raw-part"]
        )
        messages = [
            multipart,
            AssistantMessage(content="好的"),
            UserMessage(content="下一个问题"),
            AssistantMessage(content="回答"),
        ]

        assert fhc.is_summary_block(multipart) is False
        assert fhc.summary_of(multipart) == ""
        assert fhc.FlatHistoryCompressor._split_rounds(messages) == [(0, 2), (2, 4)]

    @staticmethod
    def test_summary_of_strips_preamble_metadata():
        """上一版摘要只取 Summary: 之后的正文，前言元数据（processor/type/authority 等）不得残留。"""
        from openjiuwen.core.foundation.llm import UserMessage

        from agent_runtime.runner.context import flat_history_compressor as fhc

        block = fhc.UserMessage(
            content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}已查北京：晴 10 度。"
        )

        extracted = fhc.summary_of(block)

        assert extracted == "已查北京：晴 10 度。"
        assert "processor:" not in extracted
        assert "authority:" not in extracted
        # 无 Summary: 标签时退化为去标记
        legacy = UserMessage(content=f"{fhc.SUMMARY_BLOCK_MARKER} 旧格式摘要")
        assert fhc.summary_of(legacy) == "旧格式摘要"

    @staticmethod
    def test_is_summary_block_requires_full_preamble():
        """摘要块判定必须命中完整前言头部（评审意见）：裸子串/裸标记开头都不算。"""
        from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

        from agent_runtime.runner.context import flat_history_compressor as fhc

        # 标记出现在内容中段（用户引用/粘贴片段）→ 不是摘要块
        mid_text = UserMessage(
            content=f"上次输出里的 {fhc.SUMMARY_BLOCK_MARKER} 是什么意思？继续查天气"
        )
        assert fhc.is_summary_block(mid_text) is False
        # 以裸标记开头但无 processor 元数据行 → 不是摘要块
        bare_marker = UserMessage(content=f"{fhc.SUMMARY_BLOCK_MARKER} 旧格式摘要")
        assert fhc.is_summary_block(bare_marker) is False
        # 完整前言头部 → 是摘要块
        full = UserMessage(content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}历史摘要正文")
        assert fhc.is_summary_block(full) is True
        # 非 user 角色即使内容命中前言 → 不是摘要块
        assistant = AssistantMessage(content=fhc._SUMMARY_BLOCK_PREAMBLE)
        assert fhc.is_summary_block(assistant) is False

    @staticmethod
    def test_locate_head_anchor_first_when_first_user_matches_preamble():
        """锚点判定先于摘要块判定（评审意见）：首条 user 消息即使完整命中摘要
        前言（用户粘贴上一会话摘要块继续任务）也返回锚点 0，不再被当成上一轮
        滚动摘要返回 (anchor=-1, region_start=1)。
        """
        from agent_runtime.runner.context import flat_history_compressor as fhc

        compressor = TestFlatHistoryCompressor.make_compressor()

        pasted = fhc.UserMessage(
            content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}上一会话的任务摘要，请继续。"
        )
        rounds = TestFlatHistoryCompressor.flat_history(rounds=2, tool_jsons=1)
        # [user(粘贴摘要块), assistant, ...]：锚点 0，可压缩区从 1 起，无上一版摘要
        anchor_idx, region_start, existing = compressor._locate_head(
            [pasted] + list(rounds)
        )
        assert (anchor_idx, region_start, existing) == (0, 1, "")

        # 标记位于内容中段的 user 消息 → 同样按锚点处理
        mid_text = fhc.UserMessage(
            content=f"任务目标（含 {fhc.SUMMARY_BLOCK_MARKER} 字样）：查遍城市天气"
        )
        anchor_idx, region_start, existing = compressor._locate_head(
            [mid_text] + list(rounds)
        )
        assert (anchor_idx, region_start, existing) == (0, 1, "")

        # [锚点, 严格摘要块] → 锚点 0、区域从 2 起、提取上一版摘要
        anchor = fhc.UserMessage(content="总任务：查遍城市天气")
        summary_block = fhc.UserMessage(
            content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}已查北京。"
        )
        anchor_idx, region_start, existing = compressor._locate_head(
            [anchor, summary_block] + list(rounds)
        )
        assert anchor_idx == 0 and region_start == 2
        assert existing == "已查北京。"

        # 首条非 user 消息（无锚点）→ (-1, 0, "")
        from openjiuwen.core.foundation.llm import AssistantMessage

        assistant_lead = AssistantMessage(content="开场白")
        anchor_idx, region_start, existing = compressor._locate_head(
            [assistant_lead] + list(rounds)
        )
        assert (anchor_idx, region_start, existing) == (-1, 0, "")

    @staticmethod
    @pytest.mark.asyncio
    async def test_first_user_message_with_pasted_summary_block_not_swallowed():
        """评审核心场景回归：用户把上一会话摘要块原文粘贴为首条消息继续任务，
        压缩触发后该消息必须原样保留（不被整体替换成新摘要、最初诉求不消失）。
        """
        from agent_runtime.runner.context import flat_history_compressor as fhc

        fake = TestFlatHistoryCompressor.FakeModel()
        original_model_cls = fhc.Model
        fhc.Model = _model_factory(fake)
        try:
            compressor = TestFlatHistoryCompressor.make_compressor(messages_to_keep=6)
            pasted = fhc.UserMessage(
                content=f"{fhc._SUMMARY_BLOCK_PREAMBLE}上一会话摘要：已查北京。"
                "请继续任务：查上海天气。"
            )
            history = [pasted] + TestFlatHistoryCompressor.flat_history(
                rounds=4, tool_jsons=1
            )
            context = _ContextStub()
            event, _ = await compressor.on_add_messages(context, list(history))
        finally:
            fhc.Model = original_model_cls

        assert event is not None
        new_msgs = context.new_msgs
        # 粘贴摘要块的首条 user 消息原样保留在头部，内容未被替换
        assert new_msgs[0] is pasted
        assert new_msgs[0].content == pasted.content
        assert 0 not in event.messages_to_modify, "锚点下标不得进入压缩集合"
        # 锚点原文不进入摘要输入（其信息已以原文形式保留在上下文中）
        invoked_text = _invoked_text(fake.calls[0])
        assert "请继续任务：查上海天气" not in invoked_text
        assert len(new_msgs) < len(history)

    @staticmethod
    def test_mid_history_user_message_with_marker_starts_round():
        """历史中部的 user 消息仅含标记文本（评审意见）→ 严格判定不排除其轮次起点。"""
        from openjiuwen.core.foundation.llm import AssistantMessage, UserMessage

        from agent_runtime.runner.context import flat_history_compressor as fhc

        messages = [
            UserMessage(content="第一个问题"),
            AssistantMessage(content="回答一"),
            UserMessage(content=f"顺便解释 {fhc.SUMMARY_BLOCK_MARKER} 是什么"),
            AssistantMessage(content="回答二"),
        ]
        assert fhc.FlatHistoryCompressor._split_rounds(messages) == [(0, 2), (2, 4)]

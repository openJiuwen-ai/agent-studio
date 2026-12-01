# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""超长上下文压缩配置（Issue #1475）。

解析 IR `configs.context.compression` 配置段，并构建 openjiuwen ContextEngine
可注册的分层压缩处理器：

- L1 规则层：ToolResultBudgetProcessor（工具结果 token 预算裁剪，零 LLM 开销）
- L2 摘要层：DialogueCompressor（token 超阈值触发 LLM 智能摘要）
- L0 滑动窗口由 configure_context_engine 维持，不在本模块职责内

摘要模型复用 Agent 主模型（model/model_client 来自 LLMCompConfig），避免额外
配置一套压缩专用模型。
"""

from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, field_validator

from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.context_engine.schema.config import CompressionRecallConfig
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig

COMPRESSION_CONFIG_KEY = "compression"

DEFAULT_ENABLE = False
DEFAULT_TOKENS_THRESHOLD = 10000
DEFAULT_MESSAGES_THRESHOLD = 200
DEFAULT_MESSAGES_TO_KEEP = 30
DEFAULT_KEEP_LAST_ROUND = True
DEFAULT_COMPRESSION_TARGET_TOKENS = 1800
DEFAULT_TOOL_RESULT_TOKENS_THRESHOLD = 8000
DEFAULT_ENABLE_RECALL = False
DEFAULT_SUMMARY_PROMPT = ""


class CompressionSettings(BaseModel):
    """IR `configs.context.compression` 的运行时模型。"""

    enable: bool = Field(default=DEFAULT_ENABLE)
    tokens_threshold: int = Field(default=DEFAULT_TOKENS_THRESHOLD, gt=0)
    messages_threshold: int = Field(default=DEFAULT_MESSAGES_THRESHOLD, gt=0)
    messages_to_keep: int = Field(default=DEFAULT_MESSAGES_TO_KEEP, gt=0)
    keep_last_round: bool = Field(default=DEFAULT_KEEP_LAST_ROUND)
    compression_target_tokens: int = Field(
        default=DEFAULT_COMPRESSION_TARGET_TOKENS, gt=0
    )
    tool_result_tokens_threshold: int = Field(
        default=DEFAULT_TOOL_RESULT_TOKENS_THRESHOLD, gt=0
    )
    enable_recall: bool = Field(default=DEFAULT_ENABLE_RECALL)
    summary_prompt: str = Field(default=DEFAULT_SUMMARY_PROMPT)

    @field_validator("messages_to_keep")
    @classmethod
    def _validate_messages_to_keep(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("messagesToKeep must be positive")
        return value

    def validate_cross_fields(self) -> None:
        """跨字段一致性校验（IR 语义约束）。"""
        if self.messages_threshold <= self.messages_to_keep:
            raise ValueError(
                "messagesThreshold must be greater than messagesToKeep, "
                f"got {self.messages_threshold} <= {self.messages_to_keep}"
            )

    @classmethod
    def from_ir(cls, ir_json: Dict[str, Any]) -> Optional["CompressionSettings"]:
        """从 IR 解析压缩配置。

        - configs.context.compression 缺失或 enable=false 时返回 None（功能关闭，
          行为与历史版本完全一致）；
        - 字段非法时回退默认值并记录 warning（配置容错，不阻塞执行）；
        - 顶层结构非法（configs/context 不是 dict）时返回 None。
        """
        context_conf = (ir_json.get("configs") or {}).get("context")
        if not isinstance(context_conf, dict):
            return None
        raw = context_conf.get(COMPRESSION_CONFIG_KEY)
        if not isinstance(raw, dict):
            return None
        enable = raw.get("enable", DEFAULT_ENABLE)
        if not isinstance(enable, bool) or not enable:
            return None

        settings_kwargs: Dict[str, Any] = {}
        cls._read_int_fields(raw, settings_kwargs)
        cls._read_flags(raw, settings_kwargs)
        try:
            settings = cls(**settings_kwargs)
            settings.validate_cross_fields()
            return settings
        except Exception as exc:
            workflow_logger.warning(
                "invalid compression config %r, compression disabled: %s", raw, exc
            )
            return None

    @staticmethod
    def _read_int(raw: Dict[str, Any], ir_key: str) -> Optional[int]:
        """读取单个阈值字段：缺失返回 None；非法值记录 warning 并回退默认值（None）。"""
        raw_value = raw.get(ir_key)
        if raw_value is None:
            return None
        try:
            return int(raw_value)
        except (TypeError, ValueError):
            workflow_logger.warning(
                "invalid compression config field %s=%r, fallback to default",
                ir_key,
                raw_value,
            )
            return None

    @classmethod
    def _read_int_fields(cls, raw: Dict[str, Any], settings_kwargs: Dict[str, Any]) -> None:
        """读取阈值字段（IR camelCase → 内部 snake_case）；非法值回退默认值。"""
        tokens_threshold = cls._read_int(raw, "tokensThreshold")
        messages_threshold = cls._read_int(raw, "messagesThreshold")
        messages_to_keep = cls._read_int(raw, "messagesToKeep")
        compression_target_tokens = cls._read_int(raw, "compressionTargetTokens")
        tool_result_tokens_threshold = cls._read_int(raw, "toolResultTokensThreshold")
        if tokens_threshold is not None:
            settings_kwargs["tokens_threshold"] = tokens_threshold
        if messages_threshold is not None:
            settings_kwargs["messages_threshold"] = messages_threshold
        if messages_to_keep is not None:
            settings_kwargs["messages_to_keep"] = messages_to_keep
        if compression_target_tokens is not None:
            settings_kwargs["compression_target_tokens"] = compression_target_tokens
        if tool_result_tokens_threshold is not None:
            settings_kwargs["tool_result_tokens_threshold"] = tool_result_tokens_threshold

    @staticmethod
    def _read_flags(raw: Dict[str, Any], settings_kwargs: Dict[str, Any]) -> None:
        """读取布尔开关与自定义摘要提示词；非法值回退默认值。"""
        for ir_key, field_name in (("keepLastRound", "keep_last_round"),
                                   ("enableRecall", "enable_recall")):
            raw_value = raw.get(ir_key)
            if isinstance(raw_value, bool):
                settings_kwargs[field_name] = raw_value
        summary_prompt = raw.get("summaryPrompt")
        if isinstance(summary_prompt, str):
            settings_kwargs["summary_prompt"] = summary_prompt
        elif summary_prompt is not None:
            workflow_logger.warning(
                "invalid compression summaryPrompt %r, fallback to default",
                summary_prompt,
            )


def build_react_processors(
    settings: CompressionSettings,
    model_config: Optional[ModelRequestConfig],
    model_client_config: Optional[ModelClientConfig],
) -> List[Tuple[str, BaseModel]]:
    """构建 ReAct 链路分层压缩处理器注册列表。

    处理器顺序即执行顺序：先规则层裁剪工具结果，再摘要层压缩对话轮次。
    摘要层使用 FlatHistoryCompressor（适配生产平铺历史结构，见其模块
    docstring——框架 DialogueCompressor 在该结构下轮次恒为 2 条消息、
    永远不可压缩）。
    """
    from agent_runtime.runner.context.flat_history_compressor import (
        FlatHistoryCompressorConfig,
    )
    from openjiuwen.core.context_engine.processor.offloader.tool_result_budget_processor import (
        ToolResultBudgetProcessorConfig,
    )

    # L1 规则层：单条工具结果消息达到预算的 1/2 才可被裁剪（保持小结果完整）；
    # 裁剪后占位保留阈值 1/4 的前导字符作为预览。
    # 约束（MessageOffloader._validate_config）：trim_size 必须不大于
    # large_message_threshold。
    large_message_threshold = max(1000, settings.tool_result_tokens_threshold // 2)
    trim_size = max(200, large_message_threshold // 4)
    tool_budget_config = ToolResultBudgetProcessorConfig(
        tokens_threshold=settings.tool_result_tokens_threshold,
        large_message_threshold=large_message_threshold,
        trim_size=trim_size,
    )

    # L2 摘要层：摘要模型复用 Agent 主模型
    flat_config = FlatHistoryCompressorConfig(
        tokens_threshold=settings.tokens_threshold,
        messages_threshold=settings.messages_threshold,
        messages_to_keep=settings.messages_to_keep,
        keep_last_round=settings.keep_last_round,
        compression_target_tokens=settings.compression_target_tokens,
        summary_prompt=settings.summary_prompt,
        model=model_config,
        model_client=model_client_config,
    )

    return [
        ("ToolResultBudgetProcessor", tool_budget_config),
        ("FlatHistoryCompressor", flat_config),
    ]


def build_context_engine_config_overrides(
    settings: CompressionSettings,
) -> Dict[str, Any]:
    """构建 ContextEngineConfig 覆盖项。

    - enable_tiktoken_counter：精确 token 计数（TiktokenCounter 离线/缺包时
      框架自动回退字符估算，不阻塞）；
    - compression_recall_config：压缩归档回召开关（默认关闭，预留后续迭代）。
    """
    return {
        "enable_tiktoken_counter": True,
        "compression_recall_config": CompressionRecallConfig(
            enabled=settings.enable_recall
        ),
    }

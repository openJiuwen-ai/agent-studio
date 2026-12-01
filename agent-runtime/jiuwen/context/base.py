#!/usr/bin/env python
# coding=utf-8
#  Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
from enum import Enum
from typing import Union, Dict, List, Any

from jiuwen.common.exception import JiuWenBaseException
from jiuwen.common.exception.status_code import StatusCode
from jiuwen.context.history import ConversationMessage
from jiuwen.prompt.template.base import Template
from pydantic import BaseModel, Field

OPEN_MEMORY = "openMemory"
CONVERSATION_VARIABLES = "conversationVariables"
COMPRESSION = "compression"

VARIABLE_NAME_KEY = "name"
VARIABLE_DESC_KEY = "description"
VARIABLE_DEFAULT_KEY = "defaultValue"
VARIABLE_NAME_MAX_LENGTH = 100
VARIABLE_DESC_MAX_LENGTH = 500
VARIABLE_DEFAULT_MAX_LENGTH = 500

DEFAULT_OPEN_MEMORY_CONFIG = False


class ContextConstant:
    DEFAULT_ASYNC_PROCESS_TIMEOUT: float = 10.0
    DEFAULT_ASYNC_TASK_LOOP_PERIOD: float = 0.5

    """compressor config default value"""
    DEFAULT_ASYNC_COMPRESS_TRIGGER_TOKEN_NUM: int = 4096
    DEFAULT_COMPRESS_TOKENS_THRESHOLD: int = 10000
    DEFAULT_COMPRESS_MESSAGES_THRESHOLD: int = 200
    DEFAULT_COMPRESS_MESSAGES_TO_KEEP: int = 30
    DEFAULT_COMPRESS_TARGET_TOKENS: int = 1800
    DEFAULT_COMPRESS_TOOL_RESULT_TOKENS_THRESHOLD: int = 8000
    DEFAULT_COMPRESS_ASYNC_TIMEOUT: float = 120.0


class CompressionConfig(BaseModel):
    """超长上下文压缩配置（Issue #1475）。

    与 IR `configs.context.compression` 字段一一对应；
    enable=False（默认）时 Controller 链路行为与历史版本完全一致。
    """

    enable: bool = False
    tokens_threshold: int = Field(default=ContextConstant.DEFAULT_COMPRESS_TOKENS_THRESHOLD, gt=0)
    messages_threshold: int = Field(
        default=ContextConstant.DEFAULT_COMPRESS_MESSAGES_THRESHOLD, gt=0
    )
    messages_to_keep: int = Field(
        default=ContextConstant.DEFAULT_COMPRESS_MESSAGES_TO_KEEP, gt=0
    )
    keep_last_round: bool = True
    compression_target_tokens: int = Field(
        default=ContextConstant.DEFAULT_COMPRESS_TARGET_TOKENS, gt=0
    )
    async_timeout: float = Field(
        default=ContextConstant.DEFAULT_COMPRESS_ASYNC_TIMEOUT, gt=0
    )
    summary_prompt: str = ""

    @classmethod
    def from_config_dict(cls, compression_config: Dict[str, Any]) -> "CompressionConfig":
        """解析 IR compression 配置段（非法结构/字段抛 CONTEXT_ENGINE_CONFIG_ERROR）。"""
        if compression_config is None:
            return cls()
        if not isinstance(compression_config, dict):
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="The value of compression should be a dict."
                ),
            )
        # JSON null（如后端 DTO 默认值经非 NON_NULL 序列化落入 IR）按缺省处理，
        # 与 ReAct 链路 CompressionSettings.from_ir 的容错口径一致
        enable = compression_config.get("enable", False)
        if enable is None:
            enable = False
        if not isinstance(enable, bool):
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="The value of compression.enable should be boolean."
                ),
            )
        config = cls(enable=enable)
        int_fields = {
            "tokensThreshold": "tokens_threshold",
            "messagesThreshold": "messages_threshold",
            "messagesToKeep": "messages_to_keep",
            "compressionTargetTokens": "compression_target_tokens",
        }
        for ir_key, field_name in int_fields.items():
            raw_value = compression_config.get(ir_key)
            if raw_value is None:
                continue
            try:
                int_value = int(raw_value)
            except (TypeError, ValueError) as exc:
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg=f"The value of compression.{ir_key} should be an integer."
                    ),
                ) from exc
            # pydantic 默认不在属性赋值时校验（gt=0 不生效），显式拦截非正数：
            # 0/负阈值会让压缩每轮必触发，必须按配置错误拒绝
            if int_value <= 0:
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg=f"The value of compression.{ir_key} should be positive."
                    ),
                )
            setattr(config, field_name, int_value)
        keep_last_round = compression_config.get("keepLastRound")
        if isinstance(keep_last_round, bool):
            config.keep_last_round = keep_last_round
        summary_prompt = compression_config.get("summaryPrompt", "")
        if summary_prompt is None:
            summary_prompt = ""
        if not isinstance(summary_prompt, str):
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="The value of compression.summaryPrompt should be a string."
                ),
            )
        config.summary_prompt = summary_prompt
        if config.messages_threshold <= config.messages_to_keep:
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="compression.messagesThreshold should be greater "
                    "than compression.messagesToKeep."
                ),
            )
        return config


class ContextWindow(BaseModel):
    """context window definition"""

    user_input: Union[str, Dict] = Field(default="")
    prompt: Template = Field(default=Template(name="", content=""))
    chat_history: List[ConversationMessage] = Field(default=[])
    tools: Union[str, List] = Field(default=[])


class ContextHandleType(Enum):
    UPDATE_NOTHING = "update_nothing"
    UPDATE_COMPRESSED_HISTORY = "update_compressed_history"


class ContextConfig(BaseModel):
    """context config definition"""

    enable_memory: bool = False  # enable memory from context ir config
    mem_variables: List[Dict] = Field(default=[])
    compression: CompressionConfig = Field(default_factory=CompressionConfig)

    @staticmethod
    def _validate_variables(variables: List[Dict]):
        """validate conversation variables"""
        for variable in variables:
            if (
                not isinstance(variable, dict)
                or not isinstance(variable.get(VARIABLE_NAME_KEY), str)
                or not isinstance(variable.get(VARIABLE_DESC_KEY), str)
            ):
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg="The value of conversationVariables should be "
                        "an array containing dictionaries with 'name' and 'description' keys."
                    ),
                )
            # validate field: name
            name = variable[VARIABLE_NAME_KEY]
            description = variable[VARIABLE_DESC_KEY]
            if len(name) > VARIABLE_NAME_MAX_LENGTH or name.find("^") != -1:
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg="conversationVariables name field required: length < 100, no '^' allowed."
                    ),
                )
            # validate field: description
            if len(description) > VARIABLE_DESC_MAX_LENGTH:
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg="conversationVariables description field required: length < 500."
                    ),
                )

            # validate field: defaultValue
            if (
                not isinstance(variable.get(VARIABLE_DEFAULT_KEY), str)
                or len(variable.get(VARIABLE_DEFAULT_KEY, ""))
                > VARIABLE_DEFAULT_MAX_LENGTH
            ):
                raise JiuWenBaseException(
                    error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                    message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                        error_msg="conversationVariables defaultValue field required: type string and length < 500."
                    ),
                )

    @staticmethod
    def _validate_open_memory(open_memory: bool):
        """validate open memory field"""
        if not isinstance(open_memory, bool):
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="the value of openMemory should be of boolean type."
                ),
            )

    @classmethod
    def from_config_dict(cls, context_config: Dict[str, Any]):
        """construct contextConfig from a dict
        Args:
            context_config (Dict[str, Any]): a dict of ir config
        Returns:
            ContextConfig
        """
        if not isinstance(context_config, dict):
            raise JiuWenBaseException(
                error_code=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.code,
                message=StatusCode.CONTEXT_ENGINE_CONFIG_ERROR.errmsg.format(
                    error_msg="Invalid contex config which should be a dict."
                ),
            )
        if not context_config:
            return cls()
        open_memory = context_config.get(OPEN_MEMORY, DEFAULT_OPEN_MEMORY_CONFIG)
        conversation_variables = context_config.get(CONVERSATION_VARIABLES, [])
        cls._validate_variables(conversation_variables)
        cls._validate_open_memory(open_memory)
        compression = CompressionConfig.from_config_dict(
            context_config.get(COMPRESSION)
        )
        return cls(
            enable_memory=open_memory,
            mem_variables=conversation_variables,
            compression=compression,
        )

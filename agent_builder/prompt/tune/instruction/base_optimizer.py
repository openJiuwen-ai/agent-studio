# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
partition optimizer
"""

import threading
import time
from abc import ABC, abstractmethod
from typing import List, Dict, Optional, Any, Tuple, Callable

from agent_builder.common.exception.status_code import StatusCode
from agent_builder.common.logging.base import logger
from agent_builder.prompt.tune.base.constant import TuneConstant
from agent_builder.prompt.tune.base.utils import (
    LLMModelProcess,
    OnStopException,
    JointParams,
    load_prompt_pool_from_yaml,
)
from agent_builder.prompt.tune.joint_evaluator import JointEvaluatorWithRef
from agent_builder.adapter.exception_bridge import JiuWenBaseException
from pydantic import BaseModel, Field


class OptimizeOutput(BaseModel):
    prompt: Optional[str] = None
    placeholder: Optional[Any] = None
    score: Optional[float] = None
    error_cases: Optional[List] = Field(default=[])
    evaluations: Optional[List] = Field(default=[])
    examples: Optional[List] = Field(default=[])


class BasicOptimizer(ABC):
    def __init__(
        self,
        model: LLMModelProcess,
        stop_event: threading.Event,
        evaluator: JointEvaluatorWithRef = None,
        tools: Dict[str, Any] = None,
        user_compare_rule: str = "None",
    ):
        self._model = model
        self._prompt_pool = load_prompt_pool_from_yaml()
        self._stop_event = stop_event
        self._evaluator = evaluator
        self._tools = tools
        self._user_compare_rule = user_compare_rule
        # 任务级跨轮去重记忆：记录本任务内已生成/已评估过的完整提示词，
        # 防止后续轮次重复生成历史候选（含被拒候选与历史基线）造成重复评估
        self._seen_prompts: List[str] = []
        # 指令本体级去重记忆：完整提示词包含系统追加的示例段，示例变化会稀释
        # 相似度导致漏判，故单独记录指令本体用于跨轮判重
        self._seen_instructions: List[str] = []
        # 跨轮累计：去重重试耗尽、本轮无有效候选被跳过的次数。用于在最终任务
        # 结果上体现"无候选轮次"，避免所有轮静默跳过导致任务假完成不可观测
        self._skip_rounds: int = 0

    @property
    def seen_prompts(self) -> List[str]:
        """任务级跨轮去重记忆（供 JointOptimizer 管理持久化/恢复）。"""
        return self._seen_prompts

    @seen_prompts.setter
    def seen_prompts(self, value: List[str]) -> None:
        self._seen_prompts = value

    @property
    def seen_instructions(self) -> List[str]:
        """指令本体级去重记忆（供 JointOptimizer 管理持久化/恢复）。"""
        return self._seen_instructions

    @seen_instructions.setter
    def seen_instructions(self, value: List[str]) -> None:
        self._seen_instructions = value

    @property
    def skip_rounds(self) -> int:
        """跨轮累计跳过次数（供 JointOptimizer 管理持久化/恢复/任务结果透出）。"""
        return self._skip_rounds

    @skip_rounds.setter
    def skip_rounds(self, value: int) -> None:
        self._skip_rounds = value

    @abstractmethod
    def do_optimize(
        self, prompt: str, bad_cases: List, dataset: List, placeholder: Optional[List] = None
    ) -> OptimizeOutput:
        """do partition optimization"""
        pass

    def _get_textual_gradient(
        self, prompt: str, bad_cases: List, external_knowledge: str
    ) -> Tuple[str, str]:
        """get textual gradient"""
        error_example_string = "".join(
            self._prompt_pool["quest_reason_ans_error"].format(
                question=example.get("question", "")
                if TuneConstant.RAW_PROMPT_TAG not in example.get("question", "")
                else str(example.get(TuneConstant.VARIABLE_KEY, "")),
                answer=example.get("label", ""),
                predict=example.get("predict", ""),
            )
            for example in bad_cases
        )

        if self._tools:
            system_prompt_prefix = TuneConstant.DEFAULT_SYSTEM_PROMPT_PREFIX.replace(
                "{{APIS_DESCRIPTION}}", str(self._tools) if self._tools else "None"
            )
            prompt = system_prompt_prefix + prompt
        else:
            prompt = prompt

        meta_critique_prompt = self._prompt_pool["meta_critique_template"].format(
            instruction=prompt,
            examples=error_example_string,
            external_knowledge=external_knowledge,
        )
        return self._chat_completion(meta_critique_prompt), error_example_string

    def _chat_completion(self, user_prompt, system_prompt=None):
        """
        Generates a chat response from user and optional system prompts
        """
        messages = (
            [{"role": "system", "content": system_prompt}] if system_prompt else []
        )
        messages.append({"role": "user", "content": user_prompt})
        for i in range(TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES):
            if self._stop_event.is_set():
                raise OnStopException("Task stop")
            call_start = time.perf_counter()
            try:
                response = self._model.chat(messages)
                logger.info(
                    f"Optimizer LLM call: "
                    f"time_cost={time.perf_counter() - call_start:.2f}s, "
                    f"round={i + 1}/{TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES}."
                )
                if not response or response.get("content") is None:
                    raise JiuWenBaseException(
                        StatusCode.LLM_FALSE_RESULT_ERROR.code,
                        StatusCode.LLM_FALSE_RESULT_ERROR.errmsg.format(
                            error_msg="call llm service failed."
                        ),
                    )
                return response.get("content")

            except (KeyError, AttributeError, TypeError, JiuWenBaseException) as e:
                logger.info(
                    f"Inference failed at round {i}/{TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES} "
                    f"after {time.perf_counter() - call_start:.2f}s: {str(e)}"
                )
                if i == TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES - 1:
                    raise e
            except Exception as e:
                logger.info(
                    f"Inference failed at round {i}/{TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES} "
                    f"after {time.perf_counter() - call_start:.2f}s: {str(e)}"
                )
                if i == TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES - 1:
                    raise e
        return None


class OptimizeAlgoConfig(BaseModel):
    params: JointParams
    model: LLMModelProcess
    stop_event: threading.Event
    evaluator: JointEvaluatorWithRef = None
    tools: Optional[list[dict] | str] = None
    user_compare_rule: str = "None"
    prompt_combine_func: Callable

    class Config:
        arbitrary_types_allowed = True

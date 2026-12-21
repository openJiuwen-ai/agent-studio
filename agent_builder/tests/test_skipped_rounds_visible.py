# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""skipped_rounds 任务结果透出端到端单测（巡检 #2 假修复闭环）。

上轮 all_rounds_skipped 只写 progress_info 不读，Progress 模型/白名单无字段，
用户侧不可见。本轮修复：Progress 加 skipped_rounds 字段 + context_manager
白名单取值 + save_state 存累计。本用例端到端断言：context 含 skipped_rounds
时，任务结果（SingleTaskInfo.model_dump）的 progress.skipped_rounds 可见。
"""

from types import SimpleNamespace

from agent_builder.prompt.tune.base.context_manager import ContextManager


def _minimal_context(skipped_rounds):
    """构造最小可用 context dict，含 generate_task_info_from_context 必需字段。"""
    optimize_info = SimpleNamespace(
        num_iter=3,
        placeholder=[],
        eval_mode="text",
    )
    model_info = SimpleNamespace(model="m")
    assistant_info = SimpleNamespace(model="a")
    params = SimpleNamespace(
        full_prompt="full",
        filled_instruction="filled",
        placeholder=[],
        examples=[],
        cot_examples=[],
    )
    return {
        "name": "t",
        "desc": "d",
        "create_time": "2026-12-09 00:00:00",
        "optimize_info": optimize_info,
        "model_info": model_info,
        "assistant_info": assistant_info,
        "raw_templates": ["template"],
        "params": params,
        "status": "TASK_FINISHED",
        "progress_rate": 1.0,
        "run_time": 60,
        "scores": [0.8],
        "error_msg": "",
        "skipped_rounds": skipped_rounds,
    }


class TestSkippedRoundsVisibleInResult:
    """skipped_rounds 在任务结果（progress）端到端可见。"""

    @staticmethod
    def test_skipped_rounds_zero_default():
        """skipped_rounds=0：任务结果 progress.skipped_rounds == 0。"""
        result = ContextManager.generate_task_info_from_context(
            "job1", _minimal_context(0)
        )
        assert result["progress"]["skipped_rounds"] == 0

    @staticmethod
    def test_skipped_rounds_positive_visible():
        """skipped_rounds=2：任务结果 progress.skipped_rounds == 2（用户侧可见）。"""
        result = ContextManager.generate_task_info_from_context(
            "job1", _minimal_context(2)
        )
        assert result["progress"]["skipped_rounds"] == 2

    @staticmethod
    def test_skipped_rounds_missing_defaults_zero():
        """context 无 skipped_rounds：默认 0（不抛 KeyError）。"""
        ctx = _minimal_context(0)
        del ctx["skipped_rounds"]
        result = ContextManager.generate_task_info_from_context("job1", ctx)
        assert result["progress"]["skipped_rounds"] == 0

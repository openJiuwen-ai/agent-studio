# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""load_progress 回填 skipped_rounds 单测（巡检 #1 store 分支持久化闭环）。

上轮 test_skipped_rounds_visible 只测内存 dict 分支
（_generate_task_info_from_context），未覆盖 store 分支：任务结束缓存删后
用户查询走 _generate_task_info_from_store → load_context → load_progress，
此前 load_progress 不回填 skipped_rounds → context.get("skipped_rounds",0)
恒 0。本用例验证 load_progress 从 store 结果回填 skipped_rounds。
"""

from types import SimpleNamespace

from agent_builder.prompt.tune.storage.db_accesser import DbContextAccesser, JNT_MODE


def _minimal_optimize_info():
    return SimpleNamespace(
        num_iter=3,
        example_num=2,
        cot_example_num=2,
        placeholder=[],
        early_stop_score=1.0,
    )


def _progress_result(skipped_rounds, iteration_round=1):
    """构造 load_progress 的 result dict（store 查询回的 progress 行）。"""
    return {
        "base_instruction": "instr",
        "best_prompt": "full",
        "best_placeholder": "[]",
        "examples": "[]",
        "cot_examples": "[]",
        "filled_prompt": "filled",
        "success_rate": 0.8,
        "error_msg": "",
        "progress_rate": 0.5,
        "time_cost": 60,
        "status": "TASK_FINISHED",
        "iteration_round": iteration_round,
        "answer_format": "",
        "task_description": "",
        "opt_placeholder": "",
        "sampled_error_case": "[]",
        "skipped_rounds": skipped_rounds,
    }


class TestLoadProgressSkippedRounds:
    """load_progress 从 store 结果回填 skipped_rounds 到 context。"""


def _load(result, skipped_rounds):
    accesser = object.__new__(DbContextAccesser)
    context = {"optimize_info": _minimal_optimize_info()}
    # result 复用同一 dict，含 skipped_rounds
    DbContextAccesser.load_progress(accesser, context, result, mode=JNT_MODE)
    return context


class TestLoadProgressSkippedRounds:
    """load_progress 从 store 结果回填 skipped_rounds 到 context。"""

    @staticmethod
    def test_load_positive_skipped_rounds():
        """store 结果 skipped_rounds=2：回填 context["skipped_rounds"]==2。"""
        result = _progress_result(skipped_rounds=2)
        ctx = _load(result, 2)
        assert ctx["skipped_rounds"] == 2

    @staticmethod
    def test_load_zero_skipped_rounds():
        """store 结果 skipped_rounds=0：回填 context["skipped_rounds"]==0。"""
        result = _progress_result(skipped_rounds=0)
        ctx = _load(result, 0)
        assert ctx["skipped_rounds"] == 0

    @staticmethod
    def test_load_missing_skipped_rounds_defaults_zero():
        """store 结果无 skipped_rounds（旧库缺列）：默认 0，不抛 KeyError。"""
        result = _progress_result(skipped_rounds=0)
        del result["skipped_rounds"]
        ctx = _load(result, 0)
        assert ctx["skipped_rounds"] == 0

    @staticmethod
    def test_load_null_skipped_rounds_defaults_zero():
        """store 结果 skipped_rounds=NULL（旧库 ALTER ADD 后存量行为 NULL）：or 0 兼容为 0，不透传 None 给 Progress int 字段。"""
        result = _progress_result(skipped_rounds=0)
        result["skipped_rounds"] = None  # 库里 NULL 回填为 None
        ctx = _load(result, 0)
        assert ctx["skipped_rounds"] == 0

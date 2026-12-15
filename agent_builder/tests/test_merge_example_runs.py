# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""merge_example_runs 多 run 合并单测（巡检 #1 核心打分路径覆盖）。

merge_example_runs 是多次 execute_num 扇出后合并同一样本结果的核心打分路径：
得分取均值、预测/理由优先取失败 run、空列表回退默认。此前零测试覆盖。
"""

import pytest

from agent_builder.prompt.tune.joint_evaluator import JointEvaluatorWithRef


def _run(score, predict="p", reason="r"):
    """构造单次 run 的评估 dict。"""
    return {"score": score, "predict": predict, "reason": reason}


def _merge(run_results):
    return JointEvaluatorWithRef.merge_example_runs(run_results)


class TestMergeExampleRuns:
    """merge_example_runs：全成功/全失败/部分失败均值/空列表。"""

    @staticmethod
    def test_all_success_score_is_mean():
        """全成功 run：score 取均值。"""
        run_results = [(_run(1, "ok"), 1), (_run(1, "ok"), 1)]
        merged = _merge(run_results)
        assert merged["score"] == 1.0

    @staticmethod
    def test_all_fail_takes_fail_run_predict():
        """全失败 run：chosen 取字典序最小的失败 run（score<1，predict 字典序）。"""
        run_results = [(_run(0, "fail-pred", "fail-reason"), 0), (_run(0, "other", "other"), 0)]
        merged = _merge(run_results)
        assert merged["predict"] == "fail-pred"
        assert merged["reason"] == "fail-reason"
        assert merged["score"] == 0.0

    @staticmethod
    def test_partial_fail_score_is_mean():
        """部分失败 run：score 取均值，chosen 取字典序最小的失败 run。"""
        run_results = [(_run(1, "ok"), 1), (_run(0, "fail-pred", "fail-reason"), 0)]
        merged = _merge(run_results)
        # 均值 (1+0)/2 = 0.5
        assert merged["score"] == round(0.5, 4)
        # chosen 取字典序最小的失败 run（实现按 (score, predict) 排序后取首个 score<1）
        assert merged["predict"] == "fail-pred"

    @staticmethod
    def test_empty_run_results_returns_default():
        """空列表（所有 run 因取消/异常缺失）：返回默认 score=0，不抛 IndexError。"""
        merged = _merge([])
        assert merged == {"score": 0}

    @staticmethod
    def test_same_score_tiebreak_is_deterministic_by_predict():
        """同分失败 run 按 predict 字典序确定性选，不依赖完成顺序（可复现）。"""
        run_a = _run(0, "aaa-pred", "r1")
        run_b = _run(0, "zzz-pred", "r2")
        # 正序插入
        merged_forward = _merge([(run_a, 0), (run_b, 0)])
        # 反序插入（模拟 as_completed 线程调度差异）
        merged_reverse = _merge([(run_b, 0), (run_a, 0)])
        # 两种插入顺序都选字典序最小的 predict（aaa-pred），可复现
        assert merged_forward["predict"] == "aaa-pred"
        assert merged_reverse["predict"] == "aaa-pred"

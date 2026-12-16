# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""evaluate 空数据集单测（巡检 #6：num_thread=0 致 ThreadPoolExecutor ValueError）。

空数据集时 total_tasks=0 → num_thread=min(llm_parallel,0)=0 → ThreadPoolExecutor
(max_workers=0) 抛 ValueError。修复后 num_thread 下限 1，空数据集不进循环、
不抛 ValueError，返回空结果。
"""

import threading
from unittest.mock import MagicMock, patch

from agent_builder.prompt.tune.joint_evaluator import JointEvaluatorWithRef


def _make_evaluator(llm_parallel=1, execute_num=1):
    """构造最小 JointEvaluatorWithRef 实例（模型/评估器桩，不触达真实推理）。"""
    optimizer_info = MagicMock()
    optimizer_info.retry_times = 1
    optimizer_info.llm_parallel = llm_parallel
    optimizer_info.eval_mode = "text"
    optimizer_info.cases = []
    model_info = MagicMock()
    assistant_info = MagicMock()
    # 桩 LLMModelProcess 避免真实模型调用
    with patch("agent_builder.prompt.tune.joint_evaluator.LLMModelProcess"):
        evaluator = JointEvaluatorWithRef(
            model_info, assistant_info, optimizer_info, "access_answer"
        )
    evaluator.execute_num = execute_num
    return evaluator


class TestEvaluateEmptyDataset:
    """巡检 #6：空数据集不抛 ThreadPoolExecutor ValueError。"""

    @staticmethod
    def test_empty_dataset_does_not_raise_value_error():
        """空数据集 total_tasks=0 → num_thread=0 → 修复后下限 1，不抛 ValueError。"""
        evaluator = _make_evaluator(llm_parallel=1, execute_num=3)
        cancel_event = threading.Event()
        # 空数据集不应抛 ValueError，应返回空结果
        accuracy, res_eval, res_evaluation = evaluator.evaluate(
            "prompt", [], cancel_event
        )
        assert accuracy == 0
        assert res_eval == []
        assert res_evaluation == []


class TestEvaluateSameScoreShuffle:
    """巡检警告1：同分失败样本超 max_num 时组内随机，非按下标固定取前 N。"""

    @staticmethod
    def test_same_score_failure_samples_are_shuffled_within_group():
        """同分失败样本超 max_num 时组内随机抽取，非按下标固定取前 N。"""
        evaluator = _make_evaluator(llm_parallel=1, execute_num=1)
        cancel_event = threading.Event()
        # 15 个失败样本（全 score=0），max_num=10
        dataset = [{"question": f"q{i}", "label": "l"} for i in range(15)]

        def fake_process(idx, prompt, example, cancel):
            return {"order": idx, "score": 0, "predict": f"p{idx}"}, 0, "r"

        with patch.object(evaluator, "process_example", side_effect=fake_process):
            results = set()
            for _ in range(8):
                _, res_eval, _ = evaluator.evaluate("prompt", dataset, cancel_event)
                results.add(tuple(e["order"] for e in res_eval))

        # 组内随机 → 多次 evaluate 应出现不止一种组合（非固定前 10 个下标）
        assert len(results) > 1, (
            f"同分失败样本应组内随机抽取，8 次只有 {len(results)} 种组合，疑似按下标固定"
        )

    @staticmethod
    def test_same_score_failure_samples_shuffled_when_under_max_num():
        """同分失败样本 < max_num=10 时也组内随机（不只在超 max_num 时打乱）。"""
        evaluator = _make_evaluator(llm_parallel=1, execute_num=1)
        cancel_event = threading.Event()
        # 5 个失败样本（< max_num=10），全 score=0
        dataset = [{"question": f"q{i}", "label": "l"} for i in range(5)]

        def fake_process(idx, prompt, example, cancel):
            return {"order": idx, "score": 0, "predict": f"p{idx}"}, 0, "r"

        with patch.object(evaluator, "process_example", side_effect=fake_process):
            results = set()
            for _ in range(8):
                _, res_eval, _ = evaluator.evaluate("prompt", dataset, cancel_event)
                results.add(tuple(e["order"] for e in res_eval))

        # < max_num 时也应组内随机（不止一种组合）
        assert len(results) > 1, (
            f"< max_num 同分失败样本也应组内随机，8 次只有 {len(results)} 种组合"
        )


class TestEvaluateMultiRunMerge:
    """execute_num>1 端到端合并：每样本多次执行取均值。"""

    @staticmethod
    def test_multi_run_score_is_mean():
        """execute_num=3：每样本 3 次执行，样本得分取均值。"""
        evaluator = _make_evaluator(llm_parallel=3, execute_num=3)
        cancel_event = threading.Event()
        # 单样本，3 次执行：2 成功 1 失败 → 均值 2/3
        scores_cycle = iter([1, 1, 0])
        results_cycle = iter([1, 1, 0])

        def fake_process(idx, prompt, example, cancel):
            return {"order": idx, "score": next(scores_cycle)}, next(results_cycle), "r"

        with patch.object(evaluator, "process_example", side_effect=fake_process):
            accuracy, res_eval, res_evaluation = evaluator.evaluate(
                "prompt", [{"question": "q", "label": "l"}], cancel_event
            )
        # 3 次执行均值 (1+1+0)/3 ≈ 0.6667
        assert abs(accuracy - round(2 / 3, 4)) < 0.001
        # 单样本 3 次执行，合并后 res_evaluation 长度 1（合并后一个）
        assert len(res_evaluation) == 1

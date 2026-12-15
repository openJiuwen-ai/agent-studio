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

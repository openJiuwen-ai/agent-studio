# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""BeamSearch valid_children==0 重置候选集单测（巡检 #3）。

BeamSearchOptimizer.do_optimize 在所有父候选的子代都无效（重复/append-only/
parse_failed）时 valid_children==0，提前返回 None。此前未重置 self._candidates，
下轮复用陈旧多父候选重复评估/重复生成子代（卡死空耗）。本用例钉住：
1. valid_children==0 路径返回 None、_candidates 重置为 []、skip_rounds 累加一次；
2. 重置后下轮从新传入的 prompt 重初始化，不复用陈旧父候选。
"""

import threading
from types import SimpleNamespace
from unittest.mock import patch

from agent_builder.prompt.tune.instruction.base_optimizer import OptimizeOutput
from agent_builder.prompt.tune.instruction.instruction_optimizer import (
    BeamSearchOptimizer,
    GreedyOptimizer,
)


def _make_beam_optimizer():
    """构造最小 BeamSearchOptimizer：super().do_optimize 桩为返回 prompt=None，
    使所有父候选的子代被判无效跳过 → valid_children==0。"""
    opt = object.__new__(BeamSearchOptimizer)
    setattr(opt, "_params", SimpleNamespace(placeholder=[], external_knowledge=None))
    setattr(opt, "_tools", None)
    setattr(opt, "_seen_prompts", [])
    setattr(opt, "_seen_instructions", [])
    setattr(opt, "_skip_rounds", 0)
    setattr(opt, "_candidates", [])
    setattr(opt, "_stop_event", threading.Event())
    # evaluator.evaluate 桩为固定分，避免真实推理
    setattr(opt, "_evaluator", SimpleNamespace(evaluate=lambda *a, **k: (0.5, [], [])))
    setattr(opt, "_get_full_prompt", lambda prompt, placeholder: "full-prompt")
    setattr(opt, "_fill_prompt", lambda prompt, placeholder: "dedup-prompt")
    return opt


class TestBeamSearchNoValidChildResetsCandidates:
    """巡检 #3：valid_children==0 时重置 self._candidates，避免下轮复用陈旧父候选。"""

    @staticmethod
    def test_no_valid_child_resets_candidates_and_counts_skip():
        """所有子代无效→valid_children==0：返回 None、_candidates 重置为 []、
        skip_rounds 累加一次。"""
        opt = _make_beam_optimizer()
        # super().do_optimize(Greedy) 桩为返回 prompt=None：子代判无效被跳过
        none_output = OptimizeOutput(prompt=None, placeholder=None, score=None)
        with patch.object(GreedyOptimizer, "do_optimize", return_value=none_output):
            result = opt.do_optimize("best-instruction", [], [{"q": "x"}])

        # valid_children==0：返回 None 跳过本轮
        assert result.prompt is None
        assert result.score is None
        # skip_rounds 累加一次（统一累加，非每父候选累加）
        assert opt.skip_rounds == 1
        # 巡检 #3 修复：候选集重置为 []，下轮从当前最优 prompt 重初始化
        assert opt._candidates == [], (
            "valid_children==0 应重置 _candidates=[]，避免下轮复用陈旧多父候选"
        )

    @staticmethod
    def test_reset_lets_next_round_reinit_from_current_best():
        """重置后下轮从新传入的 prompt 重初始化，不复用陈旧父候选。

        无修复时：第1轮留下陈旧 _candidates=[('A',[])]，第2轮跳过初始化仍评估
        陈旧 'A'（不评估新传入的 'B'）；有修复时第2轮从 'B' 重初始化。
        """
        opt = _make_beam_optimizer()
        # _get_full_prompt 透传 prompt，便于观察 evaluate 收到哪个候选
        setattr(opt, "_get_full_prompt", lambda prompt, placeholder: prompt)
        seen = []

        def fake_evaluate(full_prompt, *a, **k):
            seen.append(full_prompt)
            return (0.5, [], [])

        opt._evaluator.evaluate = fake_evaluate
        none_output = OptimizeOutput(prompt=None, placeholder=None, score=None)
        with patch.object(GreedyOptimizer, "do_optimize", return_value=none_output):
            opt.do_optimize("A", [], [{"q": "x"}])  # 第1轮：初始化 A，全跳过，重置
            opt.do_optimize("B", [], [{"q": "x"}])  # 第2轮：从 B 重初始化（非陈旧 A）

        # 第2轮应评估新传入的 'B'，而非复用陈旧的 'A'
        assert seen[-1] == "B", (
            f"重置后第2轮应从 'B' 重初始化，但评估了陈旧父候选 {seen!r}"
        )

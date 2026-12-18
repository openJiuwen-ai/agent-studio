# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""instruction_optimizer 去重重试耗尽路径单测。

`do_optimize` 在每轮精炼中对候选做相似度/追加式改写判定，命中重复则
重试（最多 DEFAULT_LLM_CHAT_RETRY_TIMES 次）。重试耗尽仍无有效候选时
返回 OptimizeOutput(prompt=None) 跳过本轮评估，并累计 _skip_rounds 计数，
避免所有轮静默跳过导致任务假完成不可观测（巡检 #6）。

本用例钉住：
1. 重试耗尽 → do_optimize 返回 prompt=None（调用方据此跳过本轮）；
2. _skip_rounds 计数递增（跨轮累计，供最终任务结果体现无候选轮次）。
"""

from types import SimpleNamespace

from agent_builder.prompt.tune.instruction.base_optimizer import OptimizeOutput
from agent_builder.prompt.tune.instruction.instruction_optimizer import GreedyOptimizer


def _make_optimizer():
    """构造最小 GreedyOptimizer：桩掉外部依赖，使每轮候选均 parse_failed 走重试耗尽。"""
    opt = object.__new__(GreedyOptimizer)
    setattr(opt, "_params", SimpleNamespace(
        external_knowledge=None,
        placeholder=None,  # 走 _process_without_placeholder 分支
    ))
    setattr(opt, "_tools", None)
    setattr(opt, "_seen_prompts", [])
    setattr(opt, "_seen_instructions", [])
    setattr(opt, "_skip_rounds", 0)
    import threading
    setattr(opt, "_stop_event", threading.Event())
    setattr(opt, "_prompt_pool", {
        "critique_refine_template_normal": "INS={{PROMPT_META_TEMPLATE}}",
        "append_retry_guidance": "guidance-append",
        "dedup_retry_guidance": "guidance-dedup",
    })

    # textual_gradient/error_example 仅用于拼接，返回空串避开真实实现依赖
    setattr(opt, "_get_textual_gradient", lambda prompt, bad_cases, ext: ("", ""))
    # 基线完整提示词：返回固定串，确保进 seen_prompts 不报错
    setattr(opt, "_get_full_prompt", lambda prompt, placeholder: "baseline-full")
    # _process_without_placeholder 始终返回 None，模拟候选 parse 失败 → 重试耗尽
    setattr(
        opt,
        "_process_without_placeholder",
        lambda instruction, example_string, critique_text, tools, extra_guidance=None: None,
    )
    return opt


def test_retry_exhausted_returns_none_and_counts_skip():
    """重试耗尽：do_optimize 返回 prompt=None 且 _skip_rounds 递增。"""
    opt = _make_optimizer()

    # 首轮：所有候选 parse_failed → 重试耗尽 → 返回 None + skip_rounds=1
    result = opt.do_optimize("baseline-instruction", [], [])
    assert isinstance(result, OptimizeOutput)
    assert result.prompt is None, "重试耗尽应返回 prompt=None 供调用方跳过本轮"
    assert result.score is None
    assert opt.skip_rounds == 1, "重试耗尽应累计 _skip_rounds"

    # 再调一次：跨轮累计 _skip_rounds=2（同一 optimizer 实例跨轮复用）
    result2 = opt.do_optimize("baseline-instruction", [], [])
    assert result2.prompt is None
    assert opt.skip_rounds == 2, "同一 optimizer 实例应跨轮累计 _skip_rounds"


def test_whitespace_candidate_treated_as_parse_failed():
    """strip 后空白的候选视为提取失败，重试耗尽返回 None。"""
    # <PROMPT_OPTIMIZED> 内只有空白时 not prompt_update.strip() 为 True，判 parse_failed（巡检 #1 strip 校验）
    opt = _make_optimizer()
    # 桩返回空白字符串：not prompt_update.strip() 为 True，判 parse_failed
    setattr(
        opt,
        "_process_without_placeholder",
        lambda instruction, example_string, critique_text, tools, extra_guidance=None: "   ",
    )

    result = opt.do_optimize("baseline-instruction", [], [])

    assert result.prompt is None, "空白候选应判 parse_failed，重试耗尽返回 None"
    assert opt.skip_rounds == 1, "空白候选重试耗尽应累计 _skip_rounds"


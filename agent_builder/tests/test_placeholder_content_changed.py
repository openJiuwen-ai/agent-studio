# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""指令本体判重不误拒仅优化占位符的候选（巡检 #2）。

_process_with_placeholder 返回 (prompt_update, placeholder_update)，
do_optimize 先对指令本体 prompt_update 判重——若指令本体未变但 placeholder
实质改写，是有效候选，不应在指令本体判重这一关被误拒（否则占位符类优化
任务永远无法推进）。placeholder_content_changed 判定占位符 content 是否变化，
有变化时跳过指令本体判重，留给完整提示词判重决定。
"""

from types import SimpleNamespace

from agent_builder.prompt.tune.instruction.instruction_optimizer import GreedyOptimizer


class TestPlaceholderContentChanged:
    """placeholder_content_changed: 占位符 content 是否实质改写。"""


def _changed(new_placeholders, original_placeholders):
    return GreedyOptimizer.placeholder_content_changed(
        new_placeholders, original_placeholders
    )


class TestPlaceholderContentChanged:
    """placeholder_content_changed: 占位符 content 是否实质改写。"""

    @staticmethod
    def test_none_new_placeholders_no_change():
        """新占位符为 None（无占位符分支）视为未改写。"""
        assert _changed(None, [{"name": "tone", "content": "a"}]) is False

    @staticmethod
    def test_empty_new_placeholders_no_change():
        """新占位符为空列表视为未改写。"""
        assert _changed([], [{"name": "tone", "content": "a"}]) is False

    @staticmethod
    def test_same_content_no_change():
        """content 全相同视为未改写。"""
        original = [{"name": "tone", "content": "friendly"}, {"name": "lang", "content": "zh"}]
        new = [{"name": "tone", "content": "friendly"}, {"name": "lang", "content": "zh"}]
        assert _changed(new, original) is False

    @staticmethod
    def test_different_content_changed():
        """任一占位符 content 不同视为改写。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"name": "tone", "content": "formal"}]
        assert _changed(new, original) is True

    @staticmethod
    def test_new_placeholder_not_in_original_changed():
        """新占位符不在原列表中（name 为 None 或新 name）视为改写。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"name": "style", "content": "concise"}]
        assert _changed(new, original) is True

    @staticmethod
    def test_missing_name_treated_as_changed():
        """新占位符缺 name 字段视为改写（保守判断，不漏有效候选）。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"content": "formal"}]
        assert _changed(new, original) is True


def test_do_optimize_accepts_placeholder_only_rewrite():
    """端到端：placeholder content 实质改写的候选须被接受，_skip_rounds 不递增。"""
    # helper 返回 True 只是豁免条件，行 187 append-only 判定也须受
    # not placeholder_changed 约束，否则占位符类候选仍被误拒、整轮 skip。

    from agent_builder.prompt.tune.instruction.base_optimizer import OptimizeOutput

    opt = object.__new__(GreedyOptimizer)
    original_placeholder = [{"name": "tone", "content": "friendly"}]
    setattr(opt, "_params", SimpleNamespace(
        external_knowledge=None,
        placeholder=original_placeholder,  # 走 _process_with_placeholder 分支
    ))
    setattr(opt, "_tools", None)
    setattr(opt, "_seen_prompts", [])
    setattr(opt, "_seen_instructions", [])
    setattr(opt, "_skip_rounds", 0)
    import threading
    setattr(opt, "_stop_event", threading.Event())
    setattr(opt, "_prompt_pool", {
        "append_retry_guidance": "guidance-append",
        "dedup_retry_guidance": "guidance-dedup",
    })
    setattr(opt, "_get_textual_gradient", lambda prompt, bad_cases, ext: ("", ""))

    # 基线完整提示词 vs 候选完整提示词返回不同串，确保 is_duplicate_in 判不重复

    def fake_get_full_prompt(prompt, placeholder):
        # 基线用原 placeholder，候选用改写后 → 完整提示词不同
        content = placeholder[0].get("content", "") if placeholder else ""
        return f"full-{content}"
    setattr(opt, "_get_full_prompt", fake_get_full_prompt)
    # 判重用 _fill_prompt（不含 examples 段），同样基于 placeholder content 区分
    setattr(opt, "_fill_prompt", staticmethod(fake_get_full_prompt))

    # _process_with_placeholder 返回：指令本体不变 + placeholder content 改写
    rewritten_placeholder = [{"name": "tone", "content": "formal"}]
    setattr(
        opt,
        "_process_with_placeholder",
        lambda instruction, example_string, critique_text, tools, extra_guidance=None, placeholder=None: (
            "baseline-instruction",  # 指令本体未变
            rewritten_placeholder,     # placeholder content 实质改写
        ),
    )

    # 桩评估器，返回有效得分
    setattr(opt, "_evaluator", SimpleNamespace(
        evaluate=lambda prompt, dataset, stop_event: (0.9, [], []),
    ))

    result = opt.do_optimize("baseline-instruction", [], [])

    assert isinstance(result, OptimizeOutput)
    assert result.prompt is not None, "指令本体不变+placeholder 改写的候选应被接受，不应被指令本体判重/append-only 误拒"
    assert opt.skip_rounds == 0, "有效候选不应触发 _skip_rounds 递增"


def test_placeholder_changed_still_blocks_identical_candidate():
    """巡检 #14: placeholder_changed=True 时仍拦归一化相等的已评估候选。"""
    # 旧实现 placeholder_changed 直接 or 短路跳过完整提示词判重，致指令+placeholder
    # 完全相同的候选被当新候选重复评估。修复后 placeholder_changed 仅豁免相似度阈值，
    # 仍拦归一化相等（is_duplicate_equal_in）。
    from agent_builder.prompt.tune.instruction.base_optimizer import OptimizeOutput

    opt = object.__new__(GreedyOptimizer)
    original_placeholder = [{"name": "tone", "content": "friendly"}]
    setattr(opt, "_params", SimpleNamespace(
        external_knowledge=None, placeholder=original_placeholder,
    ))
    setattr(opt, "_tools", None)
    import threading
    setattr(opt, "_stop_event", threading.Event())
    setattr(opt, "_prompt_pool", {
        "append_retry_guidance": "guidance-append",
        "dedup_retry_guidance": "guidance-dedup",
    })
    setattr(opt, "_get_textual_gradient", lambda prompt, bad_cases, ext: ("", ""))

    # _fill_prompt 返回固定串（指令+placeholder 填充后），用于判重
    setattr(opt, "_fill_prompt", staticmethod(lambda p, ph: "identical-filled-prompt"))
    # _seen_prompts 已含该候选 → placeholder_changed=True 时仍应判重拒绝
    setattr(opt, "_seen_prompts", ["identical-filled-prompt"])
    setattr(opt, "_seen_instructions", ["baseline-instruction"])
    setattr(opt, "_skip_rounds", 0)
    # placeholder content 实质改写（触发 placeholder_changed=True）
    rewritten_placeholder = [{"name": "tone", "content": "formal"}]
    setattr(
        opt,
        "_process_with_placeholder",
        lambda instruction, example_string, critique_text, tools, extra_guidance=None, placeholder=None: (
            "baseline-instruction",
            rewritten_placeholder,
        ),
    )
    setattr(opt, "_evaluator", SimpleNamespace(
        evaluate=lambda prompt, dataset, stop_event: (0.9, [], []),
    ))

    result = opt.do_optimize("baseline-instruction", [], [])

    # placeholder_changed=True 但候选与 _seen_prompts 归一化相等 → 重试耗尽返回 None
    assert result.prompt is None, (
        "placeholder_changed=True 时仍应拦归一化相等的已评估候选，不应跳过判重当新候选"
    )

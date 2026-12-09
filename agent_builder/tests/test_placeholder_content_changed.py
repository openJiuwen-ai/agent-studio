# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""指令本体判重不误拒仅优化占位符的候选（巡检 #2）。

_process_with_placeholder 返回 (prompt_update, placeholder_update)，
do_optimize 先对指令本体 prompt_update 判重——若指令本体未变但 placeholder
实质改写，是有效候选，不应在指令本体判重这一关被误拒（否则占位符类优化
任务永远无法推进）。_placeholder_content_changed 判定占位符 content 是否变化，
有变化时跳过指令本体判重，留给完整提示词判重决定。
"""

from types import SimpleNamespace

from agent_builder.prompt.tune.instruction.instruction_optimizer import GreedyOptimizer


class TestPlaceholderContentChanged:
    """_placeholder_content_changed: 占位符 content 是否实质改写。"""

    @staticmethod
    def _changed(new_placeholders, original_placeholders):
        return GreedyOptimizer._placeholder_content_changed(
            new_placeholders, original_placeholders
        )

    def test_none_new_placeholders_no_change(self):
        """新占位符为 None（无占位符分支）视为未改写。"""
        assert self._changed(None, [{"name": "tone", "content": "a"}]) is False

    def test_empty_new_placeholders_no_change(self):
        """新占位符为空列表视为未改写。"""
        assert self._changed([], [{"name": "tone", "content": "a"}]) is False

    def test_same_content_no_change(self):
        """content 全相同视为未改写。"""
        original = [{"name": "tone", "content": "friendly"}, {"name": "lang", "content": "zh"}]
        new = [{"name": "tone", "content": "friendly"}, {"name": "lang", "content": "zh"}]
        assert self._changed(new, original) is False

    def test_different_content_changed(self):
        """任一占位符 content 不同视为改写。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"name": "tone", "content": "formal"}]
        assert self._changed(new, original) is True

    def test_new_placeholder_not_in_original_changed(self):
        """新占位符不在原列表中（name 为 None 或新 name）视为改写。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"name": "style", "content": "concise"}]
        assert self._changed(new, original) is True

    def test_missing_name_treated_as_changed(self):
        """新占位符缺 name 字段视为改写（保守判断，不漏有效候选）。"""
        original = [{"name": "tone", "content": "friendly"}]
        new = [{"content": "formal"}]
        assert self._changed(new, original) is True

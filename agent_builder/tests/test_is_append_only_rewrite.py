# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""is_append_only_rewrite 新增内容占比单测（巡检 #4 判定改进）。

is_append_only_rewrite 仅当候选比 base 新增内容占比超过 APPEND_ONLY_NEW_CONTENT_RATIO
（默认 0.5，即追加大段示例/格式说明）才判 append-only；补充约束/角色/边界等
小占比实质改写不判，避免误拒有效候选。
"""

from agent_builder.prompt.tune.base.similarity import is_append_only_rewrite


class TestIsAppendOnlyRewrite:
    """is_append_only_rewrite：新增占比边界。"""

    @staticmethod
    def test_large_append_judged_append_only():
        """大占比追加（长原指令 + 大段示例）：判 append-only。"""
        # 长原文（norm >= APPEND_ONLY_MIN_BASE_LEN=50），大段追加才判 append-only
        base = "你是一个专业的智能助手需要根据用户的提问提供准确详细的回答同时保持礼貌专业的语气并且用中文回答请务必注意"
        candidate = base + "示例回答请用户注意。" * 40
        assert is_append_only_rewrite(candidate, base) is True

    @staticmethod
    def test_short_base_large_append_not_append_only():
        """短原文（< APPEND_ONLY_MIN_BASE_LEN）大段追加不判 append-only（实质扩展）。"""
        # 短原文 20 字，新增 60+ 字（>= 3 倍），但短原文大段追加可能是
        # 补充角色/步骤/格式的实质性扩展，不判 append-only
        base = "你是一个助手"
        candidate = base + "。示例1：xxx。示例2：yyy。示例3：zzz。示例4：www。"
        assert is_append_only_rewrite(candidate, base) is False

    @staticmethod
    def test_small_supplement_not_append_only():
        """小占比补充约束（原指令 + 一句约束）：不判 append-only（实质改写）。"""
        base = "你是一个助手" + "请回答用户问题。" * 10  # 较长 base
        candidate = base + "必须用中文回答。"
        # 新增占比很小（一句约束），不判 append-only
        assert is_append_only_rewrite(candidate, base) is False

    @staticmethod
    def test_equal_not_append_only():
        """归一化相等：不判 append-only（相等由 is_duplicate 覆盖）。"""
        base = "你是一个助手"
        assert is_append_only_rewrite(base, base) is False

    @staticmethod
    def test_base_not_in_candidate_not_append_only():
        """base 不在 candidate 中（实质改写不保留原文）：不判 append-only。"""
        base = "你是一个助手请回答用户问题"
        candidate = "你是智能客服请解决用户疑问"  # 实质改写，base 不嵌入
        assert is_append_only_rewrite(candidate, base) is False

    @staticmethod
    def test_empty_not_append_only():
        """空串：不判 append-only。"""
        assert is_append_only_rewrite("", "base") is False
        assert is_append_only_rewrite("candidate", "") is False

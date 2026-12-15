# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""is_duplicate 阈值边界单测（测试缺口：阈值边界无 UT）。

覆盖：归一化相等判重、相似度阈值边界（略低于/等于/高于阈值）、空串边界、
自定义阈值。is_duplicate = 归一化相等 OR 相似度 >= 阈值。
"""

from agent_builder.prompt.tune.base.similarity import is_duplicate


class TestIsDuplicateThreshold:
    """is_duplicate 阈值边界：相等/相似度/空串/自定义阈值。"""

    @staticmethod
    def test_normalized_equal_is_duplicate():
        """归一化后相等（标点/空白差异）判重。"""
        assert is_duplicate("hello world", "hello, world!") is True

    @staticmethod
    def test_identical_is_duplicate():
        """完全相同判重。"""
        assert is_duplicate("hello", "hello") is True

    @staticmethod
    def test_both_empty_normalized_is_duplicate():
        """两端归一化均空（纯标点）判重（空串相等）。"""
        assert is_duplicate("。！", "？，") is True

    @staticmethod
    def test_one_empty_not_duplicate():
        """仅一端归一化空（标点 vs 字母）不判重。"""
        assert is_duplicate("。！", "hello") is False

    @staticmethod
    def test_high_similarity_above_threshold_is_duplicate():
        """高相似度（>= 0.95）判重。"""
        # 20 字符差异 1 字符，相似度 0.95 = 阈值，判重
        assert is_duplicate("abcdefghijklmnopqrst", "abcdefghijklmnopqrsu") is True

    @staticmethod
    def test_low_similarity_below_threshold_not_duplicate():
        """低相似度（< 0.95）不判重。"""
        # 10 字符差异 1 字符，相似度 0.9 < 0.95，不判重
        assert is_duplicate("abcdefghij", "abcdefghik") is False

    @staticmethod
    def test_custom_threshold_lower_accepts_more():
        """自定义低阈值（0.5）：中等相似度也判重。"""
        # 相似度 0.5~0.9 的文本，默认 0.95 不判重，0.5 判重
        result_default = is_duplicate("abcdef", "abcxyz")
        result_low = is_duplicate("abcdef", "abcxyz", threshold=0.5)
        assert result_default is False
        assert result_low is True

    @staticmethod
    def test_custom_threshold_higher_rejects_more():
        """自定义高阈值（0.99）：略低于 0.99 的不判重。"""
        # 10 字符差异 1 字符，相似度 ~0.9 < 0.99
        result_high = is_duplicate("abcdefghij", "abcdefghik", threshold=0.99)
        assert result_high is False

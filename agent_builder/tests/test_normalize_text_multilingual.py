# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""normalize_text 多语种归一化单测（巡检 #8）。

旧 _KEEP_PATTERN 仅保留中文+ASCII 字母数字，日文/韩文/西里尔/阿拉伯等
提示词归一化为空 → is_duplicate 在 not norm_a 时恒返回 False，
非中英文提示词判重恒失效。改为 [^\W_]（Unicode 词字符，排除下划线）后，
多语种字母数字均保留，判重对非中英文提示词也生效。
"""

from agent_builder.prompt.tune.base.similarity import (
    is_duplicate,
    normalize_text,
)


class TestNormalizeTextMultilingual:
    """normalize_text 保留多语种字母数字，非中英文提示词归一化非空。"""

    @staticmethod
    def test_chinese_normalized():
        """中文提示词归一化保留汉字，标点剔除。"""
        assert normalize_text("你好，世界！") == "你好世界"

    @staticmethod
    def test_english_normalized():
        """英文提示词归一化保留字母数字，标点空白剔除。"""
        assert normalize_text("Hello, World! 123") == "helloworld123"

    @staticmethod
    def test_japanese_not_empty():
        """日文（假名）归一化非空（旧 pattern 返回空，判重恒失效）。"""
        assert normalize_text("こんにちはカタカナ") == "こんにちはカタカナ"

    @staticmethod
    def test_korean_not_empty():
        """韩文（谚文）归一化非空（旧 pattern 返回空）。"""
        assert normalize_text("안녕하세요 프롬프트") == "안녕하세요프롬프트"

    @staticmethod
    def test_cyrillic_letters_preserved():
        """西里尔字母保留（旧 pattern 只保留其中的数字，字母被剔除）。"""
        assert normalize_text("Привет мир 123") == "приветмир123"

    @staticmethod
    def test_arabic_not_empty():
        """阿拉伯文归一化非空（旧 pattern 返回空）。"""
        assert normalize_text("مرحبا بالعالم") == "مرحبابالعالم"

    @staticmethod
    def test_underscore_and_punct_stripped():
        """下划线与标点剔除（词字符排除下划线）。"""
        assert normalize_text("hello_world-test") == "helloworldtest"

    @staticmethod
    def test_duplicate_japanese_prompts_detected():
        """两段相同日文提示词判重（旧 pattern 归一化空，判重恒 False）。"""
        assert is_duplicate("こんにちは世界", "こんにちは世界") is True

    @staticmethod
    def test_distinct_japanese_prompts_not_duplicate():
        """两段不同日文提示词不判重（归一化后不同）。"""
        assert is_duplicate("こんにちは世界", "さようなら世界") is False

# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
Prompt similarity utilities for candidate dedup during optimization.

仅依赖标准库，用于优化任务迭代中"新候选提示词 vs 基线提示词"的重复判定，
防止把与原提示词相同/几乎相同的候选送去评估。
"""

import difflib
import re

from agent_builder.prompt.tune.base.constant import TuneConstant

# 保留：各类语言的字母与数字（Unicode 词字符，排除下划线）；
# 剔除空白、标点（中英文）、markdown 符号等。覆盖中/英/日/韩/西里尔/
# 阿拉伯等多语种提示词，避免非中英文提示词归一化为空致判重恒失效
_KEEP_PATTERN = re.compile(r"[^\W_]", re.UNICODE)


def normalize_text(text: str) -> str:
    """归一化文本：只保留中文/字母/数字并转小写，消除排版与标点差异。"""
    if not text:
        return ""
    return "".join(_KEEP_PATTERN.findall(text)).lower()


def text_similarity(text_a: str, text_b: str) -> float:
    """计算两段文本归一化后的相似度（0~1）。"""
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    if not norm_a and not norm_b:
        return 1.0
    if not norm_a or not norm_b:
        return 0.0
    # 关闭 autojunk：长文本（≥200 字符）autojunk 启发式会把高频字（的/是/了/e/t/a）
    # 标记为 popular 当 junk 删除，但仍计入 ratio 分母，导致 ratio 系统性低估
    # 5%~15%，"几乎相同"候选 ratio≈0.90 < 阈值被漏判为非重复，防作弊对长提示词失效
    return difflib.SequenceMatcher(None, norm_a, norm_b, autojunk=False).ratio()


def is_duplicate(
    text_a: str,
    text_b: str,
    threshold: float = TuneConstant.PROMPT_DEDUP_SIMILARITY_THRESHOLD,
) -> bool:
    """判断两段文本是否视为重复：归一化后相等，或相似度不低于阈值。

    两端归一化均为空（纯标点/空白/emoji）视为相等（判重）；仅一端为空
    视为不重复（空文本与非空文本不同），返回 False。
    """
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    if not norm_a and not norm_b:
        # 两端归一化均空：按"归一化后相等即判重"，空串相等返回 True
        return True
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    return text_similarity(norm_a, norm_b) >= threshold


def is_duplicate_equal(text_a: str, text_b: str) -> bool:
    """仅判归一化相等（不走相似度阈值），用于占位符改写豁免相似度但仍拦相同候选。

    占位符改写候选豁免相似度阈值误判（指令本体相同、placeholder 小幅改写
    归一化相似度高但属有效候选），但**不豁免归一化相等**（指令+placeholder
    完全相同=已评估过的候选，不应再次评估）。两端归一化均空视为相等。
    """
    norm_a = normalize_text(text_a)
    norm_b = normalize_text(text_b)
    if not norm_a and not norm_b:
        return True
    if not norm_a or not norm_b:
        return False
    return norm_a == norm_b


def is_duplicate_equal_in(candidate: str, baseline_list) -> bool:
    """判断候选是否与集合中任意一个归一化相等（不走相似度阈值）。"""
    return any(is_duplicate_equal(candidate, item) for item in baseline_list)


def is_append_only_rewrite(candidate: str, base: str) -> bool:
    """判断候选是否为"原样保留原文、仅在其前后追加内容"的无效改写。

    仅检测"原文完整嵌入候选（前插/后附均算）"这一追加式改写形态；
    归一化相等已由 is_duplicate / is_duplicate_in 覆盖，此处不再重复判定，
    避免相等候选被双重判定。实质性改写（保留部分原文但修改了后文）不会
    命中子串检查，不会误伤。

    仅当新增内容膨胀比 >= APPEND_ONLY_NEW_CONTENT_RATIO（默认 3.0，即新增内容
    >= 3 倍原文长度，追加大段示例/格式说明）且原文长度 >= APPEND_ONLY_MIN_BASE_LEN
    （默认 50，短原文的大段追加也可能是实质性扩展，不判）才判 append-only；
    补充约束/角色/边界等小膨胀或短原文扩展不判，避免误拒有效候选。
    """
    norm_candidate = normalize_text(candidate)
    norm_base = normalize_text(base)
    if not norm_candidate or not norm_base:
        return False
    if len(norm_candidate) <= len(norm_base) or norm_base not in norm_candidate:
        return False
    # 原文短于最小长度不判：短原文（如 20 字）即使新增 3 倍内容也可能是
    # 补充角色/执行步骤/输出格式的实质性扩展，固定膨胀比会误拒有效候选；
    # 仅长原文（已含足够上下文）的大段追加才判"仅追加"的无效改写
    if len(norm_base) < TuneConstant.APPEND_ONLY_MIN_BASE_LEN:
        return False
    # 新增内容相对原文的膨胀比 = (候选长 - 原文长) / 原文长；仅当新增内容 >=
    # 3 倍原文长度（追加大段示例/格式说明，膨胀比 >= 3.0）才判 append-only；
    # 补充约束/角色/边界等小膨胀不判，避免短文本一句约束误判
    new_content_ratio = (len(norm_candidate) - len(norm_base)) / len(norm_base)
    return new_content_ratio >= TuneConstant.APPEND_ONLY_NEW_CONTENT_RATIO


def is_duplicate_in(
    candidate: str,
    baseline_list,
    threshold: float = TuneConstant.PROMPT_DEDUP_SIMILARITY_THRESHOLD,
) -> bool:
    """判断候选文本是否与给定文本集合中任意一个重复。"""
    return any(is_duplicate(candidate, item, threshold) for item in baseline_list)

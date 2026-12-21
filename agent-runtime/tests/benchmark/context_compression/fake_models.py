# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""基准测试用假摘要模型（Issue #1475）。

模拟"理想摘要器"：从待压缩对话中抽取全部哨兵事实（[SENTINEL-Rn]）与
最终结论标记（[FINAL-Rn]）生成摘要。用于离线验证压缩管道的机制收益
（token 收敛、信息保留率上限），不依赖真实 LLM。
"""

import json
import re
from typing import Any, List

_SENTINEL_LINE_RE = re.compile(r"\[SENTINEL-R\d+\][^\n]*")
_FINAL_MARKER_RE = re.compile(r"\[FINAL-R\d+\]")


def extract_sentinel_lines(text: str) -> List[str]:
    return _SENTINEL_LINE_RE.findall(text)


def extract_final_markers(text: str) -> List[str]:
    return _FINAL_MARKER_RE.findall(text)


def build_summary_from_dialog(dialog_text: str) -> str:
    sentinels = extract_sentinel_lines(dialog_text)
    finals = extract_final_markers(dialog_text)
    lines = ["[CONTEXT_SUMMARY_MOCK] 历史对话压缩摘要："]
    lines.extend(sentinels)
    if finals:
        lines.append("已完成轮次结论标记: " + " ".join(finals))
    return "\n".join(lines)


class FakeJiuwenModel:
    """Controller 链路（jiuwen BaseChatModel 协议）假摘要模型。

    模拟增量摘要：合并输入中的滚动摘要（existing_summary，含历史哨兵）
    与新增对话的哨兵，保证跨压缩周期信息不丢失（与真实 LLM 的提示词
    语义一致：<existing_summary> 基础上增量更新）。
    """

    def __init__(self):
        self.calls: List[str] = []

    async def ainvoke(self, inputs, **kwargs):
        texts: List[str] = []
        if isinstance(inputs, list):
            for msg in inputs:
                content = getattr(msg, "content", "") or ""
                texts.append(str(content))
        elif isinstance(inputs, str):
            texts.append(inputs)
        else:
            texts.append(str(inputs))
        self.calls.append(texts[-1] if texts else "")

        # 从全部输入（含滚动摘要）抽取哨兵，按序去重
        sentinels: List[str] = []
        seen = set()
        for text in texts:
            for line in extract_sentinel_lines(text):
                if line not in seen:
                    seen.add(line)
                    sentinels.append(line)
        finals: List[str] = []
        final_seen = set()
        for text in texts:
            for marker in extract_final_markers(text):
                if marker not in final_seen:
                    final_seen.add(marker)
                    finals.append(marker)

        lines = ["[CONTEXT_SUMMARY_MOCK] 历史对话压缩摘要："]
        lines.extend(sentinels)
        if finals:
            lines.append("已完成轮次结论标记: " + " ".join(finals))
        return _FakeResponse(content="\n".join(lines))


class _FakeResponse:
    def __init__(self, content: str):
        self.content = content
        self.usage_metadata = None


class FakeOpenjiuwenModel:
    """ReAct 链路（openjiuwen Model 协议）假摘要模型。

    DialogueCompressor 以
    ``await self._model.invoke(messages, output_parser=JsonOutputParser())``
    调用，返回对象需带 parser_content（dict）与 content（str）。
    """

    _BLOCK_ID_RE = re.compile(r"\[Block: (react_\d+)\]")

    def __init__(self, model_client_config=None, model_request_config=None):
        self.calls: List[Any] = []

    async def invoke(self, messages, *, tools=None, output_parser=None, **kwargs):
        self.calls.append(messages)
        context_payload = ""
        targets_payload = ""
        if isinstance(messages, list):
            for idx, msg in enumerate(messages):
                content = getattr(msg, "content", "") or ""
                if idx == 1:
                    context_payload = str(content)
                elif idx == 2:
                    targets_payload = str(content)
        block_ids = self._BLOCK_ID_RE.findall(targets_payload)
        # 哨兵去重（压缩周期迭代时上下文含上一轮摘要块的哨兵，避免跨周期重复累积）
        seen: set = set()
        sentinels: List[str] = []
        for line in extract_sentinel_lines(context_payload):
            if line not in seen:
                seen.add(line)
                sentinels.append(line)
        finals_seen: set = set()
        finals: List[str] = []
        for marker in extract_final_markers(context_payload):
            if marker not in finals_seen:
                finals_seen.add(marker)
                finals.append(marker)

        # 哨兵按块连续均分，保证每个哨兵恰好出现一次
        blocks: List[dict] = []
        if block_ids:
            chunk = max(1, len(sentinels) // len(block_ids))
            for i, block_id in enumerate(block_ids):
                part = sentinels[i * chunk:(i + 1) * chunk] if i < len(block_ids) - 1 else sentinels[i * chunk:]
                summary_lines = ["历史对话块压缩摘要："]
                summary_lines.extend(part)
                if i == len(block_ids) - 1 and finals:
                    summary_lines.append("已完成轮次结论标记: " + " ".join(finals))
                blocks.append(
                    {"block_id": block_id, "summary": "\n".join(summary_lines)}
                )
        payload = {"blocks": blocks}
        return _FakeParserResponse(payload=payload)


class _FakeParserResponse:
    def __init__(self, payload: dict):
        self.parser_content = payload
        self.content = json.dumps(payload, ensure_ascii=False)
        self.usage_metadata = None

# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""LLMModule 附件转换门禁：仅视觉模型把 files 转成图文混合 content。"""

from types import SimpleNamespace

import pytest

from jiuwen.controller.task_planner.planning_modules import llm_module as mod
from jiuwen.controller.task_planner.planning_modules.llm_module import LLMModule

_apply_multimodal_files = getattr(LLMModule, "_apply_multimodal_files")

_IMAGE_FILE = {
    "type": "image_url",
    "image_url": {"url": "https://obs.example.com/a.png"},
}


def _module_with(llm):
    module = object.__new__(LLMModule)
    module.llm = llm
    return module


def _prompt():
    return [{"role": "user", "content": "描述这张图", "files": [_IMAGE_FILE]}]


class TestMultimodalGate:
    @pytest.mark.asyncio
    async def test_non_vision_model_keeps_text_content(self):
        module = _module_with(SimpleNamespace(vl_enable=False))
        prompt = _prompt()

        await _apply_multimodal_files(module, prompt)

        assert prompt[0]["content"] == "描述这张图"
        assert prompt[0]["files"] == [_IMAGE_FILE]

    @pytest.mark.asyncio
    async def test_missing_flag_defaults_to_non_vision(self):
        module = _module_with(SimpleNamespace())
        prompt = _prompt()

        await _apply_multimodal_files(module, prompt)

        assert prompt[0]["content"] == "描述这张图"

    @pytest.mark.asyncio
    async def test_vision_model_converts_files(self, monkeypatch):
        converted = [
            {"type": "text", "text": "描述这张图"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,AAAA"},
            },
        ]

        async def fake_build(prompt_item):
            return converted

        monkeypatch.setattr(mod, "build_multimodal_content", fake_build)
        module = _module_with(SimpleNamespace(vl_enable=True))
        prompt = _prompt()

        await _apply_multimodal_files(module, prompt)

        assert prompt[0]["content"] == converted
        assert "files" not in prompt[0]

    @pytest.mark.asyncio
    async def test_vision_model_does_not_forward_video_files(self, monkeypatch):
        captured = []

        async def fake_build(prompt_item):
            captured.append(prompt_item)
            return [{"type": "text", "text": prompt_item.get("content") or ""}]

        monkeypatch.setattr(mod, "build_multimodal_content", fake_build)
        module = _module_with(SimpleNamespace(vl_enable=True))
        video_file = {
            "type": "video_url",
            "video_url": {"url": "https://obs.example.com/a.mp4"},
        }
        prompt = [
            {
                "role": "user",
                "content": "看视频",
                "files": [_IMAGE_FILE, video_file],
            }
        ]

        await _apply_multimodal_files(module, prompt)

        assert captured[0]["files"] == [_IMAGE_FILE]
        assert prompt[0]["content"] == [{"type": "text", "text": "看视频"}]
        assert "files" not in prompt[0]

    @pytest.mark.asyncio
    async def test_prompt_without_files_is_untouched(self, monkeypatch):
        async def fail_build(prompt_item):
            raise AssertionError("should not convert prompts without files")

        monkeypatch.setattr(mod, "build_multimodal_content", fail_build)
        module = _module_with(SimpleNamespace(vl_enable=True))
        prompt = [{"role": "user", "content": "hi"}]

        await _apply_multimodal_files(module, prompt)

        assert prompt[0]["content"] == "hi"

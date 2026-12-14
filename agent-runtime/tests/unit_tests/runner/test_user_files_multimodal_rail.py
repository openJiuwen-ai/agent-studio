# -*- coding: UTF-8 -*-
"""UserFilesMultimodalRail unit tests."""

from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import BaseMessage, UserMessage

from agent_runtime.runner.user_files_multimodal_rail import (
    UserFilesMultimodalRail,
)


class _StrictModelContext:
    """按仓库 add_messages 调用惯例校验：只接受 List[BaseMessage]。

    宽松 mock 会放过 wrong shape；这里非列表或元素类型不符直接抛 TypeError。
    """

    def __init__(self):
        self.messages = []

    async def add_messages(self, messages):
        if not isinstance(messages, list):
            raise TypeError(
                f"add_messages expects list[BaseMessage], got {type(messages)!r}"
            )
        for item in messages:
            if not isinstance(item, BaseMessage):
                raise TypeError(
                    f"add_messages expects list[BaseMessage], got {type(item)!r}"
                )
        self.messages.extend(messages)


def _make_ctx():
    return SimpleNamespace(extra={}, context=_StrictModelContext())


def _image_file(url="https://obs.example.com/img.png"):
    return {"type": "image_url", "image_url": {"url": url}}


class TestUserFilesMultimodalRail:
    @pytest.mark.asyncio
    async def test_injects_images_as_data_uri_once(self, monkeypatch):
        async def fake_resolve(url, timeout=30):
            return "data:image/png;base64,AAAA", False

        from jiuwen.common import vision_utils

        monkeypatch.setattr(
            vision_utils, "_resolve_image", fake_resolve
        )

        rail = UserFilesMultimodalRail([_image_file()], vl_enable=True)
        ctx = _make_ctx()

        await rail.before_model_call(ctx)
        await rail.before_model_call(ctx)

        assert len(ctx.context.messages) == 1
        message = ctx.context.messages[0]
        assert isinstance(message, UserMessage)
        assert message.content[0] == {"type": "text", "text": "用户本轮上传了以下附件："}
        assert message.content[1] == {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA"},
        }

    @pytest.mark.asyncio
    async def test_non_vision_model_skips_injection(self, monkeypatch):
        """文本模型收到结构化 image_url content 会被模型服务拒绝，必须跳过。"""

        async def fail_build(_prompt):
            raise AssertionError("non-vision model must not convert files")

        from agent_runtime.runner import user_files_multimodal_rail as rail_module

        monkeypatch.setattr(rail_module, "build_multimodal_content", fail_build)

        rail = UserFilesMultimodalRail([_image_file()], vl_enable=False)
        ctx = _make_ctx()

        await rail.before_model_call(ctx)

        assert ctx.context.messages == []

    @pytest.mark.asyncio
    async def test_no_files_skips_injection(self):
        rail = UserFilesMultimodalRail([], vl_enable=True)
        ctx = _make_ctx()

        await rail.before_model_call(ctx)

        assert ctx.context.messages == []

    @pytest.mark.asyncio
    async def test_unsupported_files_skip_injection(self):
        rail = UserFilesMultimodalRail(
            [{"type": "text", "text": "not media"}], vl_enable=True
        )
        ctx = _make_ctx()

        await rail.before_model_call(ctx)

        assert ctx.context.messages == []

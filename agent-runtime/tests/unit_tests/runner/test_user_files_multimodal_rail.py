# -*- coding: UTF-8 -*-
"""UserFilesMultimodalRail unit tests."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_runtime.runner import user_files_multimodal_rail as rail_module
from agent_runtime.runner.user_files_multimodal_rail import (
    UserFilesMultimodalRail,
)


def _make_ctx():
    ctx = MagicMock()
    ctx.extra = {}
    ctx.context = SimpleNamespace(add_messages=AsyncMock())
    return ctx


def _image_file(url="https://obs.example.com/img.png"):
    return {"type": "image_url", "image_url": {"url": url}}


class TestUserFilesMultimodalRail:
    @pytest.mark.asyncio
    async def test_injects_images_as_data_uri_once(self, monkeypatch):
        async def fake_resolve(url, timeout=30):
            return "data:image/png;base64,AAAA"

        from jiuwen.common import vision_utils

        monkeypatch.setattr(
            vision_utils, "resolve_image_url_to_data_uri", fake_resolve
        )

        rail = UserFilesMultimodalRail([_image_file()])
        ctx = _make_ctx()

        await rail.before_model_call(ctx)
        await rail.before_model_call(ctx)

        assert ctx.context.add_messages.await_count == 1
        message = ctx.context.add_messages.await_args.args[0]
        assert message.content[0] == {"type": "text", "text": "用户本轮上传了以下附件："}
        assert message.content[1] == {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,AAAA"},
        }

    @pytest.mark.asyncio
    async def test_no_files_skips_injection(self):
        rail = UserFilesMultimodalRail([])
        ctx = _make_ctx()

        await rail.before_model_call(ctx)

        ctx.context.add_messages.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unsupported_files_skip_injection(self):
        rail = UserFilesMultimodalRail(
            [{"type": "text", "text": "not media"}]
        )
        ctx = _make_ctx()

        await rail.before_model_call(ctx)

        ctx.context.add_messages.assert_not_awaited()

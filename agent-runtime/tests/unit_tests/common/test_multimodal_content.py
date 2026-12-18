# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for vision_utils.build_multimodal_content."""

import pytest

from jiuwen.common import vision_utils


@pytest.fixture(autouse=True)
def _isolate_network(monkeypatch):
    """视频 URL 需要做过网络校验：默认解析为公网地址。"""

    async def _public_ips(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(
        vision_utils, "_configured_allowed_origins", lambda: set()
    )
    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _public_ips)


@pytest.mark.asyncio
async def test_build_multimodal_content_converts_image_and_keeps_video(monkeypatch):
    async def fake_resolve(url, timeout=30):
        return f"data:image/png;base64,{url}", False

    monkeypatch.setattr(vision_utils, "_resolve_image", fake_resolve)
    image_file = {
        "type": "image_url",
        "image_url": {"url": "http://minio.example/a.png"},
    }
    video_file = {
        "type": "video_url",
        "video_url": {"url": "http://minio.example/a.mp4"},
    }
    prompt_item = {
        "content": "帮我看看这张图",
        "files": [image_file, video_file, "not-a-dict"],
    }

    content = await vision_utils.build_multimodal_content(prompt_item)

    assert content[0] == {"type": "text", "text": "帮我看看这张图"}
    assert content[1] == {
        "type": "image_url",
        "image_url": {
            "url": "data:image/png;base64,http://minio.example/a.png"
        },
    }
    assert content[2] == video_file
    assert len(content) == 3
    # 不原地修改上下文里的文件对象，避免 base64 写入会话历史
    assert image_file["image_url"]["url"] == "http://minio.example/a.png"


@pytest.mark.asyncio
async def test_build_multimodal_content_without_files():
    content = await vision_utils.build_multimodal_content({"content": "hi"})
    assert content == [{"type": "text", "text": "hi"}]


@pytest.mark.asyncio
async def test_build_multimodal_content_drops_blocked_image(monkeypatch):
    async def fake_resolve(url, timeout=30):
        return url, True

    monkeypatch.setattr(vision_utils, "_resolve_image", fake_resolve)
    blocked_file = {
        "type": "image_url",
        "image_url": {"url": "http://127.0.0.1:9000/internal.png"},
    }

    content = await vision_utils.build_multimodal_content(
        {"content": "看图", "files": [blocked_file]}
    )

    assert content == [{"type": "text", "text": "看图"}]


@pytest.mark.asyncio
async def test_build_multimodal_content_drops_blocked_video():
    video_file = {
        "type": "video_url",
        "video_url": {"url": "http://127.0.0.1:9000/video/a.mp4"},
    }

    content = await vision_utils.build_multimodal_content(
        {"content": "看视频", "files": [video_file]}
    )

    assert content == [{"type": "text", "text": "看视频"}]


@pytest.mark.asyncio
async def test_build_multimodal_content_keeps_data_uri_video():
    video_file = {
        "type": "video_url",
        "video_url": {"url": "data:video/mp4;base64,AAAA"},
    }

    content = await vision_utils.build_multimodal_content(
        {"content": "看视频", "files": [video_file]}
    )

    assert content[-1] == video_file


@pytest.mark.asyncio
async def test_build_multimodal_content_drops_invalid_image_fragments(
    monkeypatch,
):
    """缺少 image_url 字段或 url 无效的图片片段不得原样发给模型。"""

    async def fail_resolve(url, timeout=30):
        raise AssertionError("invalid image fragment must not be resolved")

    monkeypatch.setattr(vision_utils, "_resolve_image", fail_resolve)
    files = [
        {"type": "image_url"},
        {"type": "image_url", "image_url": {}},
        {"type": "image_url", "image_url": {"url": ""}},
        {"type": "image_url", "image_url": {"url": 123}},
        {"type": "image_url", "image_url": "not-a-dict"},
    ]

    content = await vision_utils.build_multimodal_content(
        {"content": "看图", "files": files}
    )

    assert content == [{"type": "text", "text": "看图"}]

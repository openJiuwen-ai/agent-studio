# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for jiuwen.common.vision_utils."""

import httpx
import pytest

from jiuwen.common import vision_utils


class _FakeResponse:
    headers = {"content-type": "image/png; charset=utf-8"}
    content = b"fake-image"

    def raise_for_status(self):
        return None


class _FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url):
        return _FakeResponse()


@pytest.mark.asyncio
async def test_data_uri_passthrough():
    url = "data:image/png;base64,AAAA"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_download_image_to_data_uri(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    result = await vision_utils.resolve_image_url_to_data_uri(
        "http://minio.example/file/a.png?sign=x"
    )
    assert result == "data:image/png;base64,ZmFrZS1pbWFnZQ=="


@pytest.mark.asyncio
async def test_download_failure_returns_original_url(monkeypatch):
    class _FailingClient(_FakeClient):
        async def get(self, url):
            raise RuntimeError("network down")

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)
    url = "http://minio.example/file/a.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url

# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Redirect SSRF checks for inner-tools file resolve."""

# pylint: disable=protected-access

from unittest.mock import MagicMock

import pytest

from agent_runtime.serve.apis import inner_tools
from jiuwen.common.utils.utils import illegal_url_strict


class _FakeResponse:
    def __init__(self, status, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def read(self):
        return self._body


class _FakeSession:
    def __init__(self, responses, seen):
        self._responses = list(responses)
        self._seen = seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url, **kwargs):
        self._seen.append((url, kwargs))
        if not self._responses:
            raise AssertionError(f"unexpected request: {url}")
        response = self._responses.pop(0)
        return response(url) if callable(response) else response


def _install(monkeypatch, responses, seen, strict=None):
    monkeypatch.setattr(inner_tools, "illegal_url", lambda url: False)
    if strict is not None:
        monkeypatch.setattr(inner_tools, "illegal_url_strict", strict)
    monkeypatch.setattr(
        inner_tools,
        "aiohttp",
        MagicMock(ClientSession=lambda: _FakeSession(responses, seen),
                  ClientTimeout=lambda **kwargs: kwargs),
    )
    settings = MagicMock()
    settings.object_storage.enable_ssl = True
    monkeypatch.setattr(inner_tools, "settings", settings)


@pytest.mark.asyncio
async def test_download_rejects_redirect_to_internal_address(monkeypatch):
    seen = []
    responses = [_FakeResponse(302, {"Location": "http://169.254.169.254/latest/meta-data"})]
    _install(monkeypatch, responses, seen, strict=lambda url: "169.254.169.254" in url)

    with pytest.raises(ValueError, match="非法文件URL或重定向地址"):
        await inner_tools._download_file("https://public.example/file.txt")
    assert len(seen) == 1
    assert seen[0][1]["allow_redirects"] is False


@pytest.mark.asyncio
async def test_download_rejects_redirect_to_non_http_scheme(monkeypatch):
    seen = []
    responses = [_FakeResponse(302, {"Location": "file:///etc/passwd"})]
    _install(monkeypatch, responses, seen, strict=lambda url: not url.startswith("http"))

    with pytest.raises(ValueError, match="非法文件URL或重定向地址"):
        await inner_tools._download_file("https://public.example/file.txt")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_download_follows_safe_relative_redirect(monkeypatch):
    seen = []
    responses = [
        _FakeResponse(302, {"Location": "/next.txt"}),
        _FakeResponse(200, {"Content-Type": "text/plain"}, b"ok"),
    ]
    _install(monkeypatch, responses, seen, strict=lambda url: False)

    assert await inner_tools._download_file("https://public.example/file.txt") == b"ok"
    assert [url for url, _ in seen] == [
        "https://public.example/file.txt",
        "https://public.example/next.txt",
    ]


@pytest.mark.asyncio
async def test_download_rejects_too_many_redirects(monkeypatch):
    seen = []
    responses = [_FakeResponse(302, {"Location": "/loop"}) for _ in range(10)]
    _install(monkeypatch, responses, seen, strict=lambda url: False)

    with pytest.raises(ValueError, match="重定向次数过多"):
        await inner_tools._download_file("https://public.example/start")
    assert len(seen) == 6


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "file:///etc/passwd",
    ],
)
def test_illegal_url_strict_rejects_internal_targets(url):
    assert illegal_url_strict(url) is True

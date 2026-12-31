# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SSRF redirect, DNS pinning and TLS defaults for ReactFileReaderAdapter."""

# pylint: disable=protected-access

from unittest.mock import MagicMock

import pytest

from agent_runtime.runner.react_file_reader_adapter import ReactFileReaderAdapter


class _FakeContent:
    def __init__(self, body: bytes):
        self._body = body

    async def iter_chunked(self, size):
        yield self._body


class _FakeResponse:
    def __init__(self, status, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self.content = _FakeContent(body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status} with url https://example.invalid/?token=secret")


class _FakeSession:
    def __init__(self, responses, seen, on_get=None, **kwargs):
        self._responses = list(responses)
        self._seen = seen
        self._on_get = on_get
        self._kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def get(self, url, **kwargs):
        if self._on_get is not None:
            self._on_get(url)
        self._seen.append((url, kwargs))
        response = self._responses.pop(0)
        return response(url) if callable(response) else response


def _install(monkeypatch, responses, seen, connector_ssl=None, on_get=None):
    def make_session(**kwargs):
        if connector_ssl is not None:
            connector_ssl.append(kwargs.get("connector"))
        return _FakeSession(responses, seen, on_get=on_get, **kwargs)

    fake_aiohttp = MagicMock()
    fake_aiohttp.ClientSession = make_session

    def make_connector(**kwargs):
        return {"ssl": kwargs.get("ssl")}

    def make_timeout(**kwargs):
        return kwargs

    fake_aiohttp.TCPConnector = make_connector
    fake_aiohttp.ClientTimeout = make_timeout
    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", make_session)
    monkeypatch.setattr(aiohttp, "TCPConnector", fake_aiohttp.TCPConnector)
    monkeypatch.setattr(aiohttp, "ClientTimeout", fake_aiohttp.ClientTimeout)


@pytest.mark.asyncio
async def test_invoke_rejects_internal_url_without_request(monkeypatch):
    seen = []
    _install(monkeypatch, [], seen)
    result = await ReactFileReaderAdapter().invoke(
        {"url": "http://127.0.0.1:18080/secret.txt?token=secret"}
    )
    assert result["content"] == ""
    assert "非法URL" in result["error"]
    assert "secret" not in result["error"]
    assert seen == []


@pytest.mark.asyncio
async def test_redirect_to_internal_address_is_rejected(monkeypatch):
    seen = []
    responses = [_FakeResponse(302, {"Location": "http://127.0.0.1/secret.txt"})]
    _install(monkeypatch, responses, seen)

    with pytest.raises(ValueError, match="非法URL或重定向地址"):
        await ReactFileReaderAdapter()._fetch_file_content("https://8.8.8.8/file.txt")
    assert len(seen) == 1
    assert seen[0][1]["allow_redirects"] is False


@pytest.mark.asyncio
async def test_safe_relative_redirect_is_followed(monkeypatch):
    seen = []
    responses = [
        _FakeResponse(302, {"Location": "/next.txt"}),
        _FakeResponse(200, body=b"hello"),
    ]
    connectors = []
    _install(monkeypatch, responses, seen, connector_ssl=connectors)

    content = await ReactFileReaderAdapter()._fetch_file_content("https://8.8.8.8/file.txt")
    assert content == "hello"
    assert [url for url, _ in seen] == [
        "https://8.8.8.8/file.txt",
        "https://8.8.8.8/next.txt",
    ]
    assert connectors[0] == {"ssl": True}


@pytest.mark.asyncio
async def test_tls_verification_requires_explicit_disable(monkeypatch):
    seen = []
    responses = [_FakeResponse(200, body=b"hello")]
    connectors = []
    _install(monkeypatch, responses, seen, connector_ssl=connectors)
    monkeypatch.setenv("FILE_READER_SSL_VERIFY", "false")

    assert await ReactFileReaderAdapter()._fetch_file_content("https://8.8.8.8/file.txt") == "hello"
    assert connectors[0] == {"ssl": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "ture", "enabled"])
async def test_invalid_tls_verify_value_fails_closed(monkeypatch, value):
    seen = []
    responses = [_FakeResponse(200, body=b"hello")]
    connectors = []
    _install(monkeypatch, responses, seen, connector_ssl=connectors)
    monkeypatch.setenv("FILE_READER_SSL_VERIFY", value)

    assert await ReactFileReaderAdapter()._fetch_file_content("https://8.8.8.8/file.txt") == "hello"
    assert connectors[0] == {"ssl": True}


@pytest.mark.asyncio
async def test_request_resolution_is_pinned_and_resolved_once(monkeypatch):
    import socket

    from jiuwen.common.utils import utils as utils_module

    calls = []
    inspected = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        calls.append(host)
        ip = "8.8.8.8" if len(calls) == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 0))]

    monkeypatch.setattr(utils_module, "_orig_getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(utils_module.socket, "getaddrinfo", fake_getaddrinfo)

    def on_get(_url):
        infos = socket.getaddrinfo("rebind.example", 443, type=socket.SOCK_STREAM)
        inspected.append(infos[0][4][0])

    seen = []
    _install(
        monkeypatch,
        [_FakeResponse(200, body=b"hello")],
        seen,
        on_get=on_get,
    )

    content = await ReactFileReaderAdapter()._fetch_file_content(
        "https://rebind.example/file.txt"
    )
    assert content == "hello"
    assert calls == ["rebind.example"]
    assert inspected == ["8.8.8.8"]


@pytest.mark.asyncio
async def test_non_redirect_3xx_without_location_is_rejected(monkeypatch):
    seen = []
    _install(monkeypatch, [_FakeResponse(304)], seen)

    with pytest.raises(ValueError, match="重定向缺少 Location"):
        await ReactFileReaderAdapter()._fetch_file_content("https://8.8.8.8/file.txt")
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_http_error_does_not_expose_url_credentials(monkeypatch):
    seen = []
    _install(monkeypatch, [_FakeResponse(404)], seen)
    result = await ReactFileReaderAdapter().invoke(
        {"url": "https://8.8.8.8/missing.txt?token=secret"}
    )
    assert result["content"] == ""
    assert "secret" not in result["error"]

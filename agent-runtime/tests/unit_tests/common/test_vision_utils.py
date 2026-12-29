# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for jiuwen.common.vision_utils."""

import base64
import ssl

import httpx
import pytest

from jiuwen.common import vision_utils

_configured_allowed_origins = getattr(
    vision_utils, "_configured_allowed_origins"
)
_safe_url = getattr(vision_utils, "_safe_url")
_resolve_image = getattr(vision_utils, "_resolve_image")
_is_blocked_ip = getattr(vision_utils, "_is_blocked_ip")

_PNG_PAYLOAD = b"\x89PNG\r\n\x1a\nfake-image"
_PNG_DATA_URI = (
    "data:image/png;base64,"
    + base64.b64encode(_PNG_PAYLOAD).decode("utf-8")
)


class _FakeStreamResponse:
    def __init__(
        self,
        content_type="image/png; charset=utf-8",
        chunks=(_PNG_PAYLOAD,),
    ):
        self.headers = {"content-type": content_type}
        self._chunks = chunks

    @staticmethod
    def raise_for_status():
        return None

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class _FakeStreamContext:
    def __init__(self, response):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *args):
        return False


class _FakeClient:
    response_factory = staticmethod(lambda: _FakeStreamResponse())
    last_kwargs = None
    last_request = None

    def __init__(self, *args, **kwargs):
        type(self).last_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method, url, **kwargs):
        type(self).last_request = (url, kwargs)
        return _FakeStreamContext(self.response_factory())


@pytest.fixture(autouse=True)
def _isolate_network(monkeypatch):
    """隔离存储配置与 DNS：默认 host 解析为公网地址。"""

    async def _public_ips(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(
        vision_utils, "_configured_allowed_origins", lambda: set()
    )
    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _public_ips)
    monkeypatch.delenv("JIUWEN_VISION_URL_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("JIUWEN_VISION_HTTP_VERIFY", raising=False)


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
    assert result == _PNG_DATA_URI


@pytest.mark.asyncio
async def test_download_pins_validated_ip(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    await vision_utils.resolve_image_url_to_data_uri(
        "http://minio.example/file/a.png"
    )
    request_url, kwargs = _FakeClient.last_request
    assert request_url.startswith("http://93.184.216.34/")
    assert kwargs["headers"]["Host"] == "minio.example"


@pytest.mark.asyncio
async def test_https_pinning_keeps_original_sni(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    await vision_utils.resolve_image_url_to_data_uri(
        "https://minio.example/file/a.png"
    )
    request_url, kwargs = _FakeClient.last_request
    assert request_url.startswith("https://93.184.216.34/")
    assert kwargs["extensions"]["sni_hostname"] == "minio.example"


@pytest.mark.asyncio
async def test_tls_verification_enabled_by_default(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    await vision_utils.resolve_image_url_to_data_uri(
        "http://minio.example/file/a.png"
    )
    assert _FakeClient.last_kwargs.get("verify") is True


@pytest.mark.asyncio
async def test_download_failure_returns_original_url(monkeypatch):
    class _FailingClient(_FakeClient):
        def stream(self, method, url, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)
    url = "http://minio.example/file/a.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_tls_verify_failure_retries_without_verification(monkeypatch):
    verify_attempts = []

    class _SelfSignedClient(_FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            verify_attempts.append(kwargs.get("verify"))

        def stream(self, method, url, **kwargs):
            if type(self).last_kwargs.get("verify") is True:
                raise RuntimeError("connect failed") from (
                    ssl.SSLCertVerificationError("self signed certificate")
                )
            return super().stream(method, url, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _SelfSignedClient)
    result = await vision_utils.resolve_image_url_to_data_uri(
        "https://minio.example/file/a.png"
    )
    assert result == _PNG_DATA_URI
    assert verify_attempts == [True, False]


@pytest.mark.asyncio
async def test_non_tls_failure_does_not_disable_verification(monkeypatch):
    verify_attempts = []

    class _FailingClient(_FakeClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            verify_attempts.append(kwargs.get("verify"))

        def stream(self, method, url, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)
    url = "https://minio.example/file/a.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url
    assert verify_attempts == [True]


@pytest.mark.asyncio
async def test_rejects_non_http_scheme(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    url = "file:///etc/passwd"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_rejects_loopback_literal(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    url = "http://127.0.0.1:9000/internal.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_rejects_hostname_resolving_to_private_ip(monkeypatch):
    async def _private_ips(host):
        return ["10.0.0.5"]

    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _private_ips)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    url = "http://internal.example/admin.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_dns_resolution_failure_is_rejected(monkeypatch):
    async def _resolve_fail(host):
        raise OSError("dns timeout")

    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _resolve_fail)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    url = "http://slow-dns.example/a.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_allowlisted_origin_bypasses_private_resolution(monkeypatch):
    async def _private_ips(host):
        return ["10.0.0.5"]

    monkeypatch.setattr(
        vision_utils,
        "_configured_allowed_origins",
        lambda: {("", "storage.example", 80)},
    )
    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _private_ips)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    result = await vision_utils.resolve_image_url_to_data_uri(
        "http://storage.example/bucket/a.png"
    )
    assert result == _PNG_DATA_URI


@pytest.mark.asyncio
async def test_skips_non_image_content_type(monkeypatch):
    class _HtmlClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(
                content_type="text/html", chunks=(b"<html></html>",)
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", _HtmlClient)
    url = "http://minio.example/file/a.html"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


def test_parse_allowed_origins_requires_explicit_non_default_port(monkeypatch):
    monkeypatch.setenv(
        "JIUWEN_VISION_URL_ALLOWED_HOSTS",
        "http://127.0.0.1:9000, files.example:8443, cdn.example",
    )
    origins = _configured_allowed_origins()
    assert ("http", "127.0.0.1", 9000) in origins
    assert ("", "files.example", 8443) in origins
    assert ("", "cdn.example", 80) in origins
    assert ("", "cdn.example", 443) in origins


@pytest.mark.asyncio
async def test_allowlisted_origin_restricts_port_and_scheme(monkeypatch):
    """本地部署对象存储监听 127.0.0.1:9000 时，其它端口/协议不得放行。"""
    monkeypatch.setattr(
        vision_utils,
        "_configured_allowed_origins",
        lambda: {("http", "127.0.0.1", 9000)},
    )
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    allowed = "http://127.0.0.1:9000/bucket/a.png"
    assert (
        await vision_utils.resolve_image_url_to_data_uri(allowed)
        == _PNG_DATA_URI
    )

    other_port = "http://127.0.0.1:8080/admin.png"
    assert (
        await vision_utils.resolve_image_url_to_data_uri(other_port)
        == other_port
    )
    other_scheme = "https://127.0.0.1:9000/admin.png"
    assert (
        await vision_utils.resolve_image_url_to_data_uri(other_scheme)
        == other_scheme
    )


@pytest.mark.asyncio
async def test_rejects_oversized_image(monkeypatch):
    class _BigClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(chunks=(b"a" * 8, b"b" * 8))
        )

    monkeypatch.setattr(httpx, "AsyncClient", _BigClient)
    monkeypatch.setattr(vision_utils, "_MAX_IMAGE_BYTES", 10)
    url = "http://minio.example/file/big.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_octet_stream_sniffs_image_type(monkeypatch):
    """对象存储未回写 Content-Type 时按文件头识别图片。"""

    class _OpaqueClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(
                content_type="application/octet-stream",
                chunks=(b"\x89PNG\r\n\x1a\n", b"payload"),
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", _OpaqueClient)
    result = await vision_utils.resolve_image_url_to_data_uri(
        "http://minio.example/file/photo"
    )

    assert result.startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_octet_stream_without_image_magic_is_rejected(monkeypatch):
    class _OpaqueClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(
                content_type="application/octet-stream",
                chunks=(b"<html>not an image</html>",),
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", _OpaqueClient)
    url = "http://minio.example/file/fake"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_blocked_url_is_flagged_for_callers():
    url = "http://127.0.0.1:9000/internal.png"
    value, blocked = await _resolve_image(url)
    assert value == url
    assert blocked is True


def test_safe_url_strips_userinfo_and_query():
    safe = _safe_url(
        "http://user:pass@minio.example:9000/bucket/a.png?sign=secret"
    )
    assert safe == "http://minio.example:9000/bucket/a.png"


def test_ipv4_mapped_addresses_are_blocked():
    assert _is_blocked_ip("::ffff:127.0.0.1") is True
    assert _is_blocked_ip("::ffff:10.0.0.1") is True


@pytest.mark.asyncio
async def test_rejects_ipv4_mapped_loopback_url(monkeypatch):
    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    url = "http://[::ffff:127.0.0.1]:9000/internal.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_declared_image_type_without_magic_is_rejected(monkeypatch):
    """声明 image/png 但文件头不是图片时不得进入多模态输入。"""

    class _ForgedClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(
                content_type="image/png",
                chunks=(b"<html>forged</html>",),
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", _ForgedClient)
    url = "http://minio.example/file/forged.png"
    assert await vision_utils.resolve_image_url_to_data_uri(url) == url


@pytest.mark.asyncio
async def test_svg_is_recognized_by_content(monkeypatch):
    class _SvgClient(_FakeClient):
        response_factory = staticmethod(
            lambda: _FakeStreamResponse(
                content_type="image/svg+xml",
                chunks=(
                    b'<?xml version="1.0"?>'
                    b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',
                ),
            )
        )

    monkeypatch.setattr(httpx, "AsyncClient", _SvgClient)
    result = await vision_utils.resolve_image_url_to_data_uri(
        "http://minio.example/file/a.svg"
    )
    assert result.startswith("data:image/svg+xml;base64,")


@pytest.mark.asyncio
async def test_resolve_image_url_returns_none_when_blocked():
    url = "http://127.0.0.1:9000/internal.png"
    assert await vision_utils.resolve_image_url(url) is None


@pytest.mark.asyncio
async def test_dns_failure_is_not_marked_blocked(monkeypatch):
    """DNS 瞬时失败不是安全拒绝：回退原始 URL，调用方不得丢弃图片。"""

    async def _fail_resolve(host):
        raise OSError("temporary failure in name resolution")

    monkeypatch.setattr(vision_utils, "_resolve_host_ips", _fail_resolve)
    url = "http://minio.example/file/a.png"
    value, blocked = await _resolve_image(url)
    assert value == url
    assert blocked is False
    assert await vision_utils.resolve_image_url(url) == url

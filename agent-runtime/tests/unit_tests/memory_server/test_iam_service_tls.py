# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""IAM token validation must verify TLS certificates by default."""

# pylint: disable=protected-access

import datetime
import importlib.util
import ipaddress
import pathlib
import ssl
import sys
import types

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def _install_memory_service_stub():
    try:
        import memory_service.config.settings  # noqa: F401
    except ImportError:
        pkg = types.ModuleType("memory_service")
        pkg.__path__ = []
        cfg = types.ModuleType("memory_service.config")
        cfg.__path__ = []
        settings = types.ModuleType("memory_service.config.settings")
        settings.IAM_ENDPOINT = ""
        sys.modules.setdefault("memory_service", pkg)
        sys.modules.setdefault("memory_service.config", cfg)
        sys.modules["memory_service.config.settings"] = settings
    module_name = "iam_service_under_test"
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = (
        pathlib.Path(__file__).resolve().parents[3]
        / "agent_runtime"
        / "memory_server"
        / "utils"
        / "iam_service.py"
    )
    spec = importlib.util.spec_from_file_location(module_name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _write_self_signed(tmp_path):
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert_name = x509.Name.from_rfc4514_string("CN=127.0.0.1")
    current = datetime.datetime.now(datetime.timezone.utc)
    cert_builder = x509.CertificateBuilder()
    cert_builder = cert_builder.subject_name(cert_name)
    cert_builder = cert_builder.issuer_name(cert_name)
    cert_builder = cert_builder.public_key(signing_key.public_key())
    cert_builder = cert_builder.serial_number(x509.random_serial_number())
    cert_builder = cert_builder.not_valid_before(current - datetime.timedelta(days=1))
    cert_builder = cert_builder.not_valid_after(current + datetime.timedelta(days=1))
    cert_builder = cert_builder.add_extension(
        x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
        critical=False,
    )
    server_cert = cert_builder.sign(signing_key, hashes.SHA256())
    cert_file = tmp_path / "iam.crt"
    key_file = tmp_path / "iam.key"
    cert_file.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        signing_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_file, key_file


@pytest.mark.asyncio
async def test_iam_token_request_rejects_untrusted_certificate(tmp_path, monkeypatch):
    iam_service = _install_memory_service_stub()
    cert_path, key_path = _write_self_signed(tmp_path)
    captured = {}

    async def handler(request):
        captured["token"] = request.headers.get("X-Auth-Token")
        payload = {
            "token": {
                "user": {"name": "u", "id": "uid", "domain": {"name": "d", "id": "did"}},
                "project": {"name": "p", "id": "pid", "domain": {"name": "d", "id": "did"}},
                "expires_at": "2099-01-01T00:00:00Z",
            }
        }
        return web.json_response(payload)

    app = web.Application()
    app.router.add_get("/v3/auth/tokens", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(str(cert_path), str(key_path))
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        monkeypatch.setattr(iam_service, "IAM_ENDPOINT", f"https://127.0.0.1:{port}")
        monkeypatch.delenv("IAM_SSL_VERIFY", raising=False)
        monkeypatch.delenv("IAM_CA_CERT", raising=False)

        with pytest.raises(RuntimeError):
            await iam_service.IamService()._analyze_iam_token("secret-token")
        assert "token" not in captured

        monkeypatch.setenv("IAM_CA_CERT", str(cert_path))
        result = await iam_service.IamService()._analyze_iam_token("secret-token")
        assert result is not None
        assert result.user.name == "u"
        assert captured["token"] == "secret-token"
    finally:
        await runner.cleanup()


def test_iam_tls_setting_defaults_to_verified_context(monkeypatch):
    iam_service = _install_memory_service_stub()
    monkeypatch.delenv("IAM_SSL_VERIFY", raising=False)
    monkeypatch.delenv("IAM_CA_CERT", raising=False)
    context = iam_service._build_iam_tls_setting()
    assert context is not False
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_iam_tls_setting_requires_explicit_disable(monkeypatch):
    iam_service = _install_memory_service_stub()
    monkeypatch.setenv("IAM_SSL_VERIFY", "false")
    assert iam_service._build_iam_tls_setting() is False

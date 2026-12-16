# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a._validate_a2a_auth 鉴权头取值单测。

覆盖 PR #2898 评审建议：网关转发时把 Authorization 改名为 x-origin-authorization，
runtime 需同时接受两个头，且任一头携带合法 token 即通过（另一头为非 A2A 凭据时不得遮蔽）。
"""
from __future__ import annotations

import pytest
from starlette.requests import Request

from agent_runtime.serve.apis import a2a

TOKEN = "local-dev-token"


def _request(*headers: tuple[str, str]) -> Request:
    """按 ASGI 规范构造 Starlette Request：scope 中的头名须为小写字节（由 uvicorn 等服务器归一化）。

    Starlette Headers.get 对 scope 原始键做精确字节比较、不再转小写，因此此处必须模拟服务器行为，
    否则混合大小写的客户端头名（如 Authorization）在真实链路能命中、在单测中却会被误判为缺失。
    """
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/a2a",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers],
    }
    return Request(scope)


@pytest.fixture
def configured_token(monkeypatch):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param([("Authorization", f"Bearer {TOKEN}")], id="direct-bearer"),
        pytest.param([("x-origin-authorization", f"Bearer {TOKEN}")], id="renamed-header-only"),
        pytest.param([("X-Origin-Authorization", f"Bearer {TOKEN}")], id="renamed-header-case-insensitive"),
        pytest.param(
            [("Authorization", "Basic dXNlcjpwYXNz"), ("x-origin-authorization", f"Bearer {TOKEN}")],
            id="basic-auth-plus-renamed",
        ),
        pytest.param(
            [("Authorization", "Bearer other-token"), ("x-origin-authorization", f"Bearer {TOKEN}")],
            id="other-bearer-plus-renamed",
        ),
        pytest.param(
            [("x-origin-authorization", f"Bearer {TOKEN}"), ("Authorization", "Bearer other-token")],
            id="renamed-first-plus-other-bearer",
        ),
    ],
)
def test_valid_token_in_either_header_passes(configured_token, headers):
    assert a2a._validate_a2a_auth(_request(*headers)) is True


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param([], id="no-headers"),
        pytest.param([("Authorization", "Bearer wrong-token")], id="wrong-token-direct"),
        pytest.param([("x-origin-authorization", "Bearer wrong-token")], id="wrong-token-renamed"),
        pytest.param([("Authorization", "Bearer ")], id="empty-token"),
        pytest.param(
            [("Authorization", "Basic dXNlcjpwYXNz"), ("x-origin-authorization", "Basic dXNlcjpwYXNz")],
            id="non-bearer-both",
        ),
    ],
)
def test_invalid_credentials_rejected(configured_token, headers):
    assert a2a._validate_a2a_auth(_request(*headers)) is False


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param([("Authorization", f"Bearer {TOKEN}")], id="direct-bearer"),
        pytest.param([("x-origin-authorization", f"Bearer {TOKEN}")], id="renamed-header"),
    ],
)
def test_unconfigured_token_fails_closed(monkeypatch, headers):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", "")
    assert a2a._validate_a2a_auth(_request(*headers)) is False

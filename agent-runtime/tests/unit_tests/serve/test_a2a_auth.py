# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a.handle_a2a 鉴权行为单测。

覆盖 PR #2898 评审建议：网关转发时把 Authorization 改名为 x-origin-authorization，
runtime 需同时接受两个头，且任一头携带合法 token 即通过（另一头为非 A2A 凭据时不得遮蔽）。

通过公开入口 handle_a2a 验证（不访问受保护成员）：请求体使用不支持的方法 Foo，
鉴权通过后会被方法白名单拦截返回 -32601，鉴权失败则返回 -32004，且不会触发工作流执行。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.requests import Request

from agent_runtime.serve.a2a.error_codes import A2aErrorCode
from agent_runtime.serve.apis import a2a

TOKEN = "local-dev-token"
REQUEST_ID = "auth-test"


async def _receive():
    """模拟 ASGI receive：一次性给出 JSON-RPC 请求体。"""
    body = json.dumps({"jsonrpc": "2.0", "id": REQUEST_ID, "method": "Foo"}).encode("utf-8")
    return {"type": "http.request", "body": body, "more_body": False}


def _request(*headers: tuple[str, str]) -> Request:
    """按 ASGI 规范构造 Starlette Request：scope 中的头名须为小写字节（由 uvicorn 等服务器归一化）。

    Starlette Headers.get 对 scope 原始键做精确字节比较、不再转小写，因此此处必须模拟服务器行为，
    否则混合大小写的客户端头名（如 Authorization）在真实链路能命中、在单测中却会被误判为缺失。
    """
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/a2a",
        "query_string": b"",
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers],
    }
    return Request(scope, _receive)


def _rpc_error_code(*headers: tuple[str, str]) -> int:
    """经公开入口 handle_a2a 发起调用，返回 JSON-RPC 错误码。"""
    response = asyncio.run(a2a.handle_a2a(_request(*headers), agent_id=None))
    return json.loads(response.body)["error"]["code"]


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
    # 鉴权通过后请求被方法白名单拦截（-32601），而不是 -32004
    assert _rpc_error_code(*headers) == A2aErrorCode.METHOD_NOT_FOUND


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
    assert _rpc_error_code(*headers) == A2aErrorCode.UNAUTHORIZED


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param([("Authorization", f"Bearer {TOKEN}")], id="direct-bearer"),
        pytest.param([("x-origin-authorization", f"Bearer {TOKEN}")], id="renamed-header"),
    ],
)
def test_unconfigured_token_fails_closed(monkeypatch, headers):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", "")
    assert _rpc_error_code(*headers) == A2aErrorCode.UNAUTHORIZED

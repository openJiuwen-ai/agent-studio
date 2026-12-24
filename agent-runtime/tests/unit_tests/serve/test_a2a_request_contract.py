# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a.handle_a2a 路由目标与会话归属单测。

覆盖 issue #1859（agent_id 多处声明冲突需拒绝）与 #1860（contextId 归属只接受可归因身份：
网关 x-user-id / 平台登录态，其次自声明 callerId；不使用中间件兜底的 testUser / 请求体 userId）。
通过公开入口 handle_a2a 验证，不访问受保护成员。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.routing import Route
from starlette.testclient import TestClient

from agent_runtime.context.middleware import RequestContextMiddleware
from agent_runtime.context.request_context import RequestContext, _request_ctx
from agent_runtime.serve.a2a import context_mapper
from agent_runtime.serve.a2a.error_codes import A2aErrorCode
from agent_runtime.serve.apis import a2a

TOKEN = "local-dev-token"
REQUEST_ID = "routing-test"


def _request(body: dict, agent_id: str | None = None, headers=()) -> Request:
    """构造携带 JSON-RPC 请求体的 Starlette Request（query 仅用于显式传入的 agent_id）。"""
    query = f"agent_id={agent_id}".encode("latin-1") if agent_id else b""
    raw_headers = [(b"authorization", f"Bearer {TOKEN}".encode("latin-1"))]
    raw_headers += [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers]
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/a2a",
        "query_string": query,
        "scheme": "http",
        "server": ("127.0.0.1", 31016),
        "headers": raw_headers,
    }

    async def _receive():
        return {"type": "http.request", "body": json.dumps(body).encode("utf-8"), "more_body": False}

    return Request(scope, _receive)


def _message_body(**params) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": REQUEST_ID,
        "method": "SendMessage",
        "params": {"message": {"parts": [{"kind": "text", "text": "hi"}]}, **params},
    }


def _handle(body: dict, agent_id: str | None = None, headers=()) -> dict:
    response = asyncio.run(a2a.handle_a2a(_request(body, agent_id, headers), agent_id=agent_id))
    return json.loads(response.body)


class _Meta:
    app_type = "AGENT"
    version_id = "v1"


@pytest.fixture
def configured_token(monkeypatch):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)


@pytest.fixture
def reset_request_ctx():
    """用例内改写请求上下文后恢复进程级默认值。"""
    yield
    _request_ctx.set(RequestContext())


# ── #1859 agent_id 冲突 ──────────────────────────────────────────────────

@pytest.mark.parametrize(
    "agent_id, params",
    [
        pytest.param("agent-A", {"agentId": "agent-B"}, id="query-vs-params"),
        pytest.param("agent-A", {"metadata": {"agentId": "agent-B"}}, id="query-vs-metadata"),
        pytest.param(None, {"agentId": "agent-A", "metadata": {"agentId": "agent-B"}}, id="params-vs-metadata"),
    ],
)
def test_conflicting_agent_id_rejected(configured_token, agent_id, params):
    frame = _handle(_message_body(**params), agent_id=agent_id)

    assert frame["error"]["code"] == A2aErrorCode.INVALID_PARAMS
    assert "Conflicting agent_id" in frame["error"]["message"]
    assert frame["id"] == REQUEST_ID


def test_consistent_agent_id_declarations_accepted(configured_token, monkeypatch):
    """三处声明一致时按该 agent_id 继续（metadata 未发布 → TASK_NOT_FOUND，而非参数错误）。"""
    calls = []

    async def _get_publish_metadata(agent_id):
        calls.append(agent_id)
        return None

    monkeypatch.setattr(a2a.PublishVersionCache, "get_publish_metadata", _get_publish_metadata)
    frame = _handle(_message_body(agentId="agent-A", metadata={"agentId": "agent-A"}), agent_id="agent-A")

    assert calls == ["agent-A"]
    assert frame["error"]["code"] == A2aErrorCode.TASK_NOT_FOUND


# ── #1860 会话归属 ──────────────────────────────────────────────────────

class _FakeRedis:
    """记录 contextId 映射键的最小 Redis 桩。"""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, condition=None, duration=None):
        if condition is not None and key in self.store:
            return False
        self.store[key] = value
        return True


@pytest.fixture
def fake_redis(monkeypatch):
    redis = _FakeRedis()
    monkeypatch.setattr(context_mapper.accessor, "is_initialized", lambda: True)
    monkeypatch.setattr(context_mapper.accessor, "get_redis", lambda: redis)
    return redis


def test_context_mapping_keyed_by_owner(fake_redis):
    """映射键包含已鉴权用户：同一 contextId 被不同用户使用时映射到不同会话。"""
    conv_a1 = asyncio.run(context_mapper.resolve_conversation_id("ctx-1", "agent-1", _Meta(), "userA"))
    conv_b = asyncio.run(context_mapper.resolve_conversation_id("ctx-1", "agent-1", _Meta(), "userB"))
    conv_a2 = asyncio.run(context_mapper.resolve_conversation_id("ctx-1", "agent-1", _Meta(), "userA"))

    assert conv_a1 == conv_a2, "same owner + contextId must reuse the conversation"
    assert conv_b != conv_a1, "another user must never hit the same conversation"
    assert set(fake_redis.store) == {
        "a2a:context:agent-1|userA|ctx-1",
        "a2a:context:agent-1|userB|ctx-1",
    }


def test_context_mapping_owner_defaults_to_anonymous(fake_redis):
    asyncio.run(context_mapper.resolve_conversation_id("ctx-1", "agent-1", _Meta()))
    assert list(fake_redis.store) == ["a2a:context:agent-1|anonymous|ctx-1"]


def _capture_owner(monkeypatch) -> dict:
    """打桩元数据查询与映射解析，记录入口实际传入的 owner_id 后中断执行。"""
    captured = {}

    async def _get_meta(agent_id):
        return _Meta()

    async def _resolve(context_id, agent_id, metadata, owner_id):
        captured["owner_id"] = owner_id
        raise RuntimeError("stop here")

    monkeypatch.setattr(a2a.PublishVersionCache, "get_publish_metadata", _get_meta)
    monkeypatch.setattr(a2a, "resolve_conversation_id", _resolve)
    return captured


def _body_with_context(caller_id: str | None = None, top_level_user: str | None = None) -> dict:
    """带 contextId 的请求体；top_level_user 模拟调用方在 JSON-RPC 顶层塞入的 userId。"""
    body = _message_body(metadata={"callerId": caller_id} if caller_id else {})
    body["params"]["message"]["contextId"] = "ctx-1"
    if top_level_user is not None:
        body["userId"] = top_level_user
    return body


@pytest.mark.parametrize(
    "headers, expected",
    [
        pytest.param((("x-user-id", "userA"),), "userA", id="gateway-x-user-id"),
        pytest.param((("X-Auth-Token", "userC|proj-1"),), "userC", id="auth-token"),
        pytest.param((("Cookie", "other=1; AGENT_SID=userD|proj-1"),), "userD", id="agent-sid-cookie"),
    ],
)
def test_handle_a2a_owner_from_attributable_sources(configured_token, monkeypatch, headers, expected):
    """网关 x-user-id / 平台登录态优先于自声明 callerId 与请求体 userId。"""
    captured = _capture_owner(monkeypatch)
    body = _body_with_context(caller_id="userB", top_level_user="spoofed")

    frame = _handle(body, agent_id="agent-1", headers=headers)

    assert captured["owner_id"] == expected
    assert frame["error"]["code"] == A2aErrorCode.INTERNAL_ERROR


def test_handle_a2a_owner_never_falls_to_middleware_default(
    configured_token, monkeypatch, reset_request_ctx
):
    """中间件把 ctx.user_id 兜底为 testUser / 请求体 userId 时不能作为归属：
    回退到自声明 callerId，再回退 anonymous。"""
    _request_ctx.set(RequestContext(user_id="testUser"))
    captured = _capture_owner(monkeypatch)

    _handle(_body_with_context(caller_id="callerB", top_level_user="spoofed"), agent_id="agent-1")
    assert captured["owner_id"] == "callerB"

    captured.clear()
    _handle(_body_with_context(top_level_user="spoofed"), agent_id="agent-1")
    assert captured["owner_id"] == "anonymous"


def test_owner_through_request_context_middleware(configured_token, monkeypatch):
    """经过真实 RequestContextMiddleware 的 HTTP 入口：无身份头时 ctx.user_id 会被兜底为
    请求体 userId / testUser，但会话归属仍取自声明 callerId，调用方之间不共享命名空间。"""
    captured = _capture_owner(monkeypatch)

    async def _route(request: Request):
        return await a2a.handle_a2a(request, agent_id=request.query_params.get("agent_id"))

    app = Starlette(routes=[Route("/a2a", _route, methods=["POST"])])
    app.add_middleware(RequestContextMiddleware)

    body = _body_with_context(caller_id="callerB", top_level_user="spoofed")
    resp = TestClient(app).post(
        "/a2a?agent_id=agent-1", json=body, headers={"Authorization": f"Bearer {TOKEN}"}
    )

    assert resp.status_code == 200
    assert captured["owner_id"] == "callerB"

    # 对照：同一中间件确实把 ctx.user_id 兜底成了请求体 userId（证明不能直接拿它当归属）
    seen = {}

    async def _probe(request: Request):
        seen["ctx_user_id"] = _request_ctx.get().user_id
        return a2a.JSONResponse({"ok": True})

    probe = Starlette(routes=[Route("/probe", _probe, methods=["POST"])])
    probe.add_middleware(RequestContextMiddleware)
    TestClient(probe).post("/probe", json={"userId": "spoofed"})

    assert seen["ctx_user_id"] == "spoofed"

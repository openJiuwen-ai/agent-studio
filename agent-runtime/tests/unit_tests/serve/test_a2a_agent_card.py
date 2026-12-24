# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""a2a Agent Card 读取与 well-known 探活单测。

覆盖 issue #1854（写入侧把卡片再编码成 JSON 字符串字面量时需兼容解析）与
#1861（RDC 匿名 GET /.well-known/agent-card.json 探活应返回 2xx，而非 401）。
通过公开入口 get_agent_card 验证。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from starlette.requests import Request

from agent_runtime.serve.apis import a2a

TOKEN = "local-dev-token"
CARD = {"name": "demo", "url": "http://127.0.0.1:31016/a2a", "version": "1.0", "skills": []}


class _FakeRedis:
    def __init__(self, raw):
        self._raw = raw

    async def get(self, key):
        return self._raw


@pytest.fixture
def fake_redis(monkeypatch):
    def _install(raw):
        monkeypatch.setattr(a2a.accessor, "is_initialized", lambda: True)
        monkeypatch.setattr(a2a.accessor, "get_redis", lambda: _FakeRedis(raw))

    return _install


def _get_request(*headers: tuple[str, str]) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": a2a.WELL_KNOWN_PATH,
        "query_string": b"",
        "scheme": "http",
        "server": ("127.0.0.1", 31016),
        "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers],
    }
    return Request(scope)


# ── #1854 卡片双重编码 ──────────────────────────────────────────────────

def test_read_agent_card_plain_json(fake_redis):
    fake_redis(json.dumps(CARD).encode("utf-8"))
    assert asyncio.run(a2a._read_agent_card("agent-1")) == CARD


def test_read_agent_card_json_string_literal(fake_redis):
    """JsonJacksonCodec 把 String 写成 JSON 字符串字面量（多一层引号）：需再解析一层。"""
    fake_redis(json.dumps(json.dumps(CARD)).encode("utf-8"))
    assert asyncio.run(a2a._read_agent_card("agent-1")) == CARD


def test_read_agent_card_non_object_is_none(fake_redis):
    fake_redis(b'42')
    assert asyncio.run(a2a._read_agent_card("agent-1")) is None


def test_read_agent_card_corrupted_is_none(fake_redis):
    fake_redis(b'{"name": ')
    assert asyncio.run(a2a._read_agent_card("agent-1")) is None


# ── #1861 well-known 匿名探活 ────────────────────────────────────────────

def test_well_known_anonymous_probe_returns_runtime_card(monkeypatch):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)
    response = asyncio.run(a2a.get_agent_card(_get_request(), agent_id=None))

    assert response.status_code == 200
    card = json.loads(response.body)
    assert card["name"] == "agent-studio-runtime"
    assert card["url"] == "http://127.0.0.1:31016/a2a"
    assert card["skills"] == []
    assert "text" in card["defaultInputModes"]


def test_well_known_anonymous_with_agent_id_still_unauthorized(monkeypatch):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)
    response = asyncio.run(a2a.get_agent_card(_get_request(), agent_id="agent-1"))
    assert response.status_code == 401


def test_well_known_authorized_without_agent_id_keeps_400(monkeypatch):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)
    response = asyncio.run(
        a2a.get_agent_card(_get_request(("Authorization", f"Bearer {TOKEN}")), agent_id=None)
    )
    assert response.status_code == 400


def test_well_known_authorized_with_agent_id_reads_card(monkeypatch, fake_redis):
    monkeypatch.setattr(a2a, "_A2A_AUTH_TOKEN", TOKEN)
    fake_redis(json.dumps(CARD).encode("utf-8"))
    response = asyncio.run(
        a2a.get_agent_card(_get_request(("Authorization", f"Bearer {TOKEN}")), agent_id="agent-1")
    )
    assert response.status_code == 200
    assert json.loads(response.body) == CARD

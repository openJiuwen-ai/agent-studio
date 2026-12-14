# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Template regression cases with no model, network or database dependency.

All cases drive the public component entry points (``invoke``) and assert on
what the component sends out: the last message handed to the model, the body
posted to the Java manager, or the prompt content of the intent detection call.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from openjiuwen.core.common.exception.errors import ValidationError
from openjiuwen.core.session import execution_session_ctx as ctx

from jiuwen.extension.workflow_node import flow_sql, intent_detection
from jiuwen.extension.workflow_node.llm_chain import LLMChain


@pytest.fixture(autouse=True)
def _clean_component_exec():
    """执行期 ContextVar 通道进程内共享，用例前后复位避免互相串扰。"""
    ctx.set_component_exec(None, None)
    yield
    ctx.set_component_exec(None, None)


def stub_model(monkeypatch):
    """桩掉 LLMChain 的模型工厂，返回记录调用参数的模型替身。"""
    model = MagicMock()
    model.invoke = AsyncMock(
        return_value=SimpleNamespace(content="ok", reasoning_content="")
    )
    monkeypatch.setattr(LLMChain, "_create_llm_instance", AsyncMock(return_value=model))
    return model


def llm_chain(template, allow_literal=False):
    return LLMChain(
        {
            "templateContent": [{"role": "user", "content": template}],
            "allowLiteralBraces": allow_literal,
        }
    )


async def llm_prompt(monkeypatch, template, data, allow_literal=False):
    """渲染模板并返回发给模型的最后一条消息内容。"""
    model = stub_model(monkeypatch)
    await llm_chain(template, allow_literal).invoke(
        {"userFields": dict(data)}, None, None
    )
    return model.invoke.await_args.kwargs["messages"][-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data, expected",
    [
        ({"a": {"b": 7}}, "7"),
        ({"a.b": 8}, "8"),
    ],
)
async def test_llm_path(monkeypatch, data, expected):
    monkeypatch.delenv("ALLOW_LITERAL_BRACES", raising=False)
    assert await llm_prompt(monkeypatch, "{{a.b}}", data) == expected


@pytest.mark.asyncio
async def test_llm_literal_mode(monkeypatch):
    prompt = await llm_prompt(
        monkeypatch, "{{a.b}} {{unknown}}", {"a": {"b": 7}}, allow_literal=True
    )
    assert prompt == "7 {{unknown}}"


@pytest.mark.asyncio
async def test_prompt_precedence_and_safe_lookup(monkeypatch):
    monkeypatch.delenv("ALLOW_LITERAL_BRACES", raising=False)
    assert await llm_prompt(monkeypatch, "{{ a.b }}", {"a.b": 1, "a": {"b": 2}}) == "1"
    assert (
        await llm_prompt(monkeypatch, "{{a.b.c}}", {"a": {"b": {"c": False}}})
        == "False"
    )


@pytest.mark.asyncio
async def test_prompt_rejects_dangerous_placeholder(monkeypatch):
    monkeypatch.delenv("ALLOW_LITERAL_BRACES", raising=False)
    model = stub_model(monkeypatch)
    chain = llm_chain("{{a.__class__}}")
    with pytest.raises(ValidationError) as exc_info:
        await chain.invoke({"userFields": {"a": {"b": 1}}}, None, None)
    cause = exc_info.value.__cause__
    assert isinstance(cause, ValueError)
    assert "dangerous placeholder" in str(cause)
    model.invoke.assert_not_called()


def intent_session():
    session = MagicMock(
        spec_set=[
            "get_session_id",
            "get_component_id",
            "get_global_state",
            "trace",
            "interact",
        ]
    )
    session.get_session_id.return_value = "session"
    session.get_component_id.return_value = "intent"
    session.get_global_state.return_value = None
    session.trace = AsyncMock()
    return session


async def intent_content(data, history=False):
    node = intent_detection.IntentDetection(
        {
            "branches": [{"id": "branch_0", "catalog": "A"}],
            "prompt": "classify",
            "enableInput": True,
            "enableHistory": history,
        }
    )
    node.llm = MagicMock()
    node.llm.invoke = AsyncMock(return_value=SimpleNamespace(content="{}"))
    await node.invoke(data, intent_session(), None)
    return node.llm.invoke.await_args.kwargs["messages"][-1].content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "history",
    [
        True,
        False,
    ],
)
async def test_intent_history(history):
    content = await intent_content({"input": "hello"}, history)
    assert "{{chat_history}}" not in content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        {},
        {"input": None},
        {"input": "hello"},
        {"userFields": {"input": "hello"}},
        {"userFields": {"input": None}, "input": "hello"},
    ],
)
async def test_intent_prompt(data):
    content = await intent_content(data)
    assert "{{input}}" not in content
    if data.get("input") or data.get("userFields"):
        assert "hello" in content


def stub_manager(monkeypatch):
    """桩掉 aiohttp 会话，返回记录请求体的 post 替身。"""
    client = MagicMock()
    monkeypatch.setattr(flow_sql.aiohttp, "ClientSession", client)
    post = MagicMock()
    client.return_value.__aenter__.return_value.post = post
    response = post.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={})
    return post


def sql_node(query, conditions):
    return flow_sql.FlowSql({"id": "demo", "sql": query, "conditions": conditions})


async def sql_body(monkeypatch, query, conditions, data):
    """执行 SQL 节点并返回发给 Java manager 的请求体。"""
    post = stub_manager(monkeypatch)
    await sql_node(query, conditions).invoke(dict(data), None, None)
    return post.call_args.kwargs["json"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query, conditions",
    [
        ("select '{{x}}'", []),
        ("select ?", ["{{x}}"]),
    ],
)
@pytest.mark.parametrize(
    "data",
    [
        {},
        {"x": None},
        {"x": False},
        {"x": 0},
    ],
)
async def test_sql_request(monkeypatch, query, conditions, data):
    post = stub_manager(monkeypatch)
    node = sql_node(query, conditions)
    if "x" not in data:
        with pytest.raises(flow_sql.JiuWenBaseException, match="Missing SQL parameter"):
            await node.invoke(dict(data), None, None)
        post.assert_not_called()
        return
    await node.invoke(dict(data), None, None)
    value = data["x"]
    assert post.call_args.kwargs["json"] == {
        "query": "select ?",
        "conditions": [None if value is None else str(value)],
    }


@pytest.mark.asyncio
async def test_sql_preserves_order_and_nulls(monkeypatch):
    body = await sql_body(
        monkeypatch, "SELECT '{{x}}', {{ y }}, {{x}}", [], {"x": 0, "y": None}
    )
    assert body == {"query": "SELECT ?, ?, ?", "conditions": ["0", None, "0"]}

    body = await sql_body(monkeypatch, "SELECT 1", ["prefix-{{x}}"], {"x": False})
    assert body["conditions"] == ["prefix-False"]

    with pytest.raises(flow_sql.JiuWenBaseException, match="null SQL parameter"):
        await sql_body(monkeypatch, "SELECT 1", ["prefix-{{x}}"], {"x": None})

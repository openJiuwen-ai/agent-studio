# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Template regression cases with no model, network or database dependency."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from jiuwen.extension.workflow_node import flow_sql, intent_detection
from jiuwen.extension.workflow_node.llm_chain import LLMChain


@pytest.mark.parametrize(
    "data, expected",
    [
        ({"a": {"b": 7}}, "7"),
        ({"a.b": 8}, "8"),
    ],
)
def test_llm_path(monkeypatch, data, expected):
    monkeypatch.delenv("ALLOW_LITERAL_BRACES", raising=False)
    llm = LLMChain()
    llm._validate_prompt_template("{{a.b}}")
    assert llm._render_prompt("{{a.b}}", data) == expected


def test_llm_literal_mode():
    llm = LLMChain({"allowLiteralBraces": True})
    assert llm._render_prompt("{{a.b}} {{unknown}}", {"a": {"b": 7}}) == "7 {{unknown}}"


async def intent_content(data, history=False):
    node = intent_detection.IntentDetection(
        {
            "branches": [{"id": "branch_0", "catalog": "A"}],
            "prompt": "classify",
            "enableInput": True,
            "enableHistory": history,
        }
    )
    node.llm = AsyncMock()
    await node.get_llm_result(node._prepare_detection_inputs(data, [], []))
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
    client = MagicMock()
    monkeypatch.setattr(flow_sql.aiohttp, "ClientSession", client)
    post = MagicMock()
    client.return_value.__aenter__.return_value.post = post
    response = post.return_value.__aenter__.return_value
    response.status = 200
    response.json = AsyncMock(return_value={})
    node = flow_sql.FlowSql({"id": "demo", "sql": query, "conditions": conditions})
    if "x" not in data:
        with pytest.raises(flow_sql.JiuWenBaseException, match="Missing SQL parameter"):
            await node._call_execute_api(data)
        post.assert_not_called()
        return
    await node._call_execute_api(data)
    value = data["x"]
    assert post.call_args.kwargs["json"] == {
        "query": "select ?",
        "conditions": [None if value is None else str(value)],
    }


def test_sql_preserves_order_and_nulls():
    query, params = flow_sql.FlowSql._parameterize_template(
        "SELECT '{{x}}', {{ y }}, {{x}}", {"x": 0, "y": None}
    )
    assert query == "SELECT ?, ?, ?"
    assert params == ["0", None, "0"]
    assert (
        flow_sql.FlowSql._render_template("prefix-{{x}}", {"x": False})
        == "prefix-False"
    )
    with pytest.raises(flow_sql.JiuWenBaseException, match="null SQL parameter"):
        flow_sql.FlowSql._render_template("prefix-{{x}}", {"x": None})


def test_prompt_precedence_and_safe_lookup():
    llm = LLMChain()
    assert llm._render_prompt("{{ a.b }}", {"a.b": 1, "a": {"b": 2}}) == "1"
    assert llm._render_prompt("{{a.b.c}}", {"a": {"b": {"c": False}}}) == "False"
    with pytest.raises(ValueError):
        llm._validate_prompt_template("{{a.__class__}}")

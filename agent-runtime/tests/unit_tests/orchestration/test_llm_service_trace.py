# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from jiuwen.orchestration.model_io import base as base_module
from jiuwen.orchestration.model_io import llm_service as llm_service_module
from jiuwen.orchestration.model_io.llm_service import LLMChatService


class _BoomFactory:
    @staticmethod
    def get_model(**kwargs):
        raise RuntimeError("model boom")


class _FakeChatAgent:
    def __init__(self, result):
        self._result = result

    def invoke(self, inputs):
        return self._result[0]

    def stream(self, inputs):
        return iter(self._result)


class _Factory:
    def __init__(self, result):
        self._result = result

    def get_model(self, **kwargs):
        return _FakeChatAgent(self._result)


def _chunk(content):
    return SimpleNamespace(
        type="ai",
        content=content,
        tool_calls=SimpleNamespace(name=None, args=None),
    )


class _Service(LLMChatService):
    def invoke(self, inputs, **kwargs):
        raise NotImplementedError(type(self).__name__)


def _service() -> LLMChatService:
    return _Service(url="http://localhost:8000", model="test-model")


def _patch_llm_trace(monkeypatch, trace: AsyncMock, factory=None) -> None:
    # Keep the real _before_action so on_llm_start is exercised through it.
    monkeypatch.setattr(
        base_module.TraceManager,
        "generate_manager",
        staticmethod(lambda *args, **kwargs: trace),
    )
    monkeypatch.setattr(
        LLMChatService,
        "_ensure_query_dialog",
        lambda self, inputs: [{"role": "user", "content": "hi"}],
    )
    monkeypatch.setattr(
        LLMChatService,
        "_to_request_param",
        lambda self, dialog, stream_mode=False: (
            {},
            b'{"messages": [{"role": "user", "content": "hi"}]}',
        ),
    )
    monkeypatch.setattr(
        llm_service_module, "ModelFactory", lambda: factory or _BoomFactory()
    )


@pytest.mark.asyncio
async def test_ainvoke_awaits_before_action_and_keeps_original_error(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(monkeypatch, trace)

    with pytest.raises(RuntimeError, match="model boom"):
        await _service().ainvoke({"query": "hi"})

    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_awaited_once()
    trace.on_llm_end.assert_not_awaited()


@pytest.mark.asyncio
async def test_ainvoke_awaits_llm_end_on_success(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(
        monkeypatch, trace, factory=_Factory([_chunk("hello")])
    )

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["content"] == "hello"
    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="hello"))


@pytest.mark.asyncio
async def test_astream_awaits_before_action_inside_running_loop(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(monkeypatch, trace)

    with pytest.raises(RuntimeError, match="model boom"):
        async for _ in _service().astream({"query": "hi"}):
            pass

    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_awaited_once()
    trace.on_llm_end.assert_not_awaited()


@pytest.mark.asyncio
async def test_astream_awaits_llm_end_on_success(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(
        monkeypatch,
        trace,
        factory=_Factory([_chunk("first"), _chunk("second")]),
    )

    chunks = [item async for item in _service().astream({"query": "hi"})]

    assert [item[0]["content"] for item in chunks] == ["first", "second"]
    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="firstsecond"))


@pytest.mark.asyncio
async def test_astream_early_close_closes_span_without_error(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(
        monkeypatch,
        trace,
        factory=_Factory([_chunk("first"), _chunk("second")]),
    )

    stream = _service().astream({"query": "hi"})
    first = await stream.__anext__()
    assert first[0]["content"] == "first"
    await stream.aclose()

    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(
        dict(content="first", interrupted=True)
    )


@pytest.mark.asyncio
async def test_astream_consumer_injected_error_is_not_model_error(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(
        monkeypatch,
        trace,
        factory=_Factory([_chunk("first"), _chunk("second")]),
    )

    stream = _service().astream({"query": "hi"})
    assert (await stream.__anext__())[0]["content"] == "first"
    with pytest.raises(ValueError, match="consumer boom"):
        await stream.athrow(ValueError("consumer boom"))

    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(
        dict(content="first", interrupted=True)
    )


@pytest.mark.asyncio
async def test_ainvoke_non_ai_response_reports_model_error(monkeypatch):
    trace = AsyncMock()
    non_ai = SimpleNamespace(
        type="tool",
        content="",
        tool_calls=SimpleNamespace(name=None, args=None),
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([non_ai]))

    with pytest.raises(RuntimeError, match="unexpected message type"):
        await _service().ainvoke({"query": "hi"})

    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_awaited_once()
    trace.on_llm_end.assert_not_awaited()


@pytest.mark.asyncio
async def test_trace_end_failure_does_not_fail_completed_calls(monkeypatch):
    trace = AsyncMock()
    trace.on_llm_end.side_effect = ValueError("trace backend down")
    _patch_llm_trace(
        monkeypatch, trace, factory=_Factory([_chunk("hello")])
    )

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["content"] == "hello"
    trace.on_llm_end.assert_awaited_once()
    trace.on_llm_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_astream_end_reports_tool_calls(monkeypatch):
    trace = AsyncMock()
    chunks = [
        SimpleNamespace(
            type="ai",
            content="calling ",
            tool_calls=SimpleNamespace(name="search", args={"q": "x"}),
        ),
        _chunk("done"),
    ]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_end.assert_awaited_once_with(
        dict(
            content="calling done",
            tool_calls=[{"name": "search", "arguments": '{"q": "x"}'}],
        )
    )


@pytest.mark.asyncio
async def test_astream_chunk_conversion_error_reports_model_error(monkeypatch):
    trace = AsyncMock()

    class _BrokenChunk:
        type = "ai"
        tool_calls = None

        @property
        def content(self):
            raise RuntimeError("bad chunk content")

    _patch_llm_trace(monkeypatch, trace, factory=_Factory([_BrokenChunk()]))

    with pytest.raises(RuntimeError, match="bad chunk content"):
        _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_start.assert_awaited_once()
    trace.on_llm_error.assert_awaited_once()
    trace.on_llm_end.assert_not_awaited()


@pytest.mark.asyncio
async def test_astream_multimodal_content_does_not_break_trace_end(monkeypatch):
    trace = AsyncMock()
    chunks = [
        SimpleNamespace(
            type="ai",
            content=[{"type": "text", "text": "see "}, {"type": "image_url"}],
            tool_calls=SimpleNamespace(name=None, args=None),
        ),
        _chunk("done"),
    ]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="see done"))


@pytest.mark.asyncio
async def test_tool_call_arguments_schema_is_consistent_across_paths(monkeypatch):
    trace = AsyncMock()
    chunk = SimpleNamespace(
        type="ai",
        content="call",
        tool_calls=SimpleNamespace(name="search", args={"q": "x"}),
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))
    await _service().ainvoke({"query": "hi"})
    ainvoke_end = trace.on_llm_end.await_args.args[0]

    trace.reset_mock()
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))
    _ = [item async for item in _service().astream({"query": "hi"})]
    astream_end = trace.on_llm_end.await_args.args[0]

    assert ainvoke_end["tool_calls"] == astream_end["tool_calls"]
    assert ainvoke_end["tool_calls"] == [
        {"name": "search", "arguments": '{"q": "x"}'}
    ]


def _final_chunk(content, finish_reason="stop", tool_calls=None):
    """Mimic qwen._stream's last frame: accumulated text + terminal finish_reason."""
    return SimpleNamespace(
        type="ai",
        content=content,
        tool_calls=tool_calls or SimpleNamespace(name=None, args=None),
        usage_metadata=SimpleNamespace(finish_reason=finish_reason),
    )


@pytest.mark.asyncio
async def test_astream_final_cumulative_frame_is_not_duplicated(monkeypatch):
    trace = AsyncMock()
    chunks = [_chunk("first"), _chunk("second"), _final_chunk("firstsecond")]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="firstsecond"))


@pytest.mark.asyncio
async def test_astream_terminal_frame_is_not_emitted_as_delta(monkeypatch):
    """终帧全文不再作为 delta 重复下发，按字符串拼接的消费方不会得到 HelloHello。"""
    trace = AsyncMock()
    chunks = [_chunk("Hel"), _chunk("lo"), _final_chunk("Hello")]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    out = [item async for item in _service().astream({"query": "hi"})]

    assert "".join(item[0]["content"] for item in out) == "Hello"
    assert out[-1][0]["content"] == ""
    trace.on_llm_end.assert_awaited_once_with(dict(content="Hello"))


@pytest.mark.asyncio
async def test_astream_partial_cumulative_frame_emits_only_the_tail(monkeypatch):
    """终帧只补未下发过的尾部，消费方拼接结果仍等于全文且不重复。"""
    trace = AsyncMock()
    chunks = [_chunk("Hel"), _final_chunk("Hello")]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    out = [item async for item in _service().astream({"query": "hi"})]

    assert [item[0]["content"] for item in out] == ["Hel", "lo"]
    assert "".join(item[0]["content"] for item in out) == "Hello"
    trace.on_llm_end.assert_awaited_once_with(dict(content="Hello"))


@pytest.mark.asyncio
async def test_astream_repeated_identical_deltas_are_kept(monkeypatch):
    trace = AsyncMock()
    chunks = [_chunk("a"), _chunk("a"), _final_chunk("aa", finish_reason="length")]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_end.assert_awaited_once_with(dict(content="aa"))


@pytest.mark.asyncio
async def test_astream_break_after_final_frame_is_not_interrupted(monkeypatch):
    trace = AsyncMock()
    chunks = [_chunk("first"), _chunk("second"), _final_chunk("firstsecond")]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    stream = _service().astream({"query": "hi"})
    for _ in range(3):
        await stream.__anext__()
    # Consumer stops right after the terminal frame instead of pulling once more.
    await stream.aclose()

    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="firstsecond"))


@pytest.mark.asyncio
async def test_astream_accepts_tool_calls_list(monkeypatch):
    trace = AsyncMock()
    chunk = SimpleNamespace(
        type="ai",
        content="",
        tool_calls=[
            SimpleNamespace(name="search", args={"q": "x"}),
            SimpleNamespace(name="fetch", args=None),
        ],
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk, _final_chunk("")]))

    _ = [item async for item in _service().astream({"query": "hi"})]

    trace.on_llm_error.assert_not_awaited()
    end = trace.on_llm_end.await_args.args[0]
    assert end["tool_calls"] == [
        {"name": "search", "arguments": '{"q": "x"}'},
        {"name": "fetch", "arguments": "null"},
    ]


@pytest.mark.asyncio
async def test_ainvoke_accepts_tool_calls_list(monkeypatch):
    trace = AsyncMock()
    chunk = SimpleNamespace(
        type="ai",
        content="call",
        tool_calls=[SimpleNamespace(name="search", args={"q": "x"})],
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["function_call"] == {
        "name": "search",
        "arguments": '{"q": "x"}',
    }
    trace.on_llm_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_ainvoke_reports_every_tool_call_to_trace(monkeypatch):
    """Message 只能带一个 function_call，但 trace 载荷应列全模型请求的所有 call。"""
    trace = AsyncMock()
    chunk = SimpleNamespace(
        type="ai",
        content="calls",
        tool_calls=[
            SimpleNamespace(name="search", args={"q": "x"}),
            SimpleNamespace(name="fetch", args={"id": 2}),
        ],
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["function_call"]["name"] == "search"
    trace.on_llm_end.assert_awaited_once_with({
        "content": "calls",
        "tool_calls": [
            {"name": "search", "arguments": '{"q": "x"}'},
            {"name": "fetch", "arguments": '{"id": 2}'},
        ],
    })


@pytest.mark.asyncio
async def test_ainvoke_accepts_assistant_message_type(monkeypatch):
    # qwen (the only registered model type) tags assistant messages "assistant".
    trace = AsyncMock()
    chunk = SimpleNamespace(type="assistant", content="ok", tool_calls=None)
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["content"] == "ok"
    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="ok"))


@pytest.mark.asyncio
async def test_astream_accepts_assistant_chunk_type(monkeypatch):
    trace = AsyncMock()
    chunks = [SimpleNamespace(type="assistant", content="ok", tool_calls=None)]
    _patch_llm_trace(monkeypatch, trace, factory=_Factory(chunks))

    out = [item async for item in _service().astream({"query": "hi"})]

    assert len(out) == 1
    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once()


@pytest.mark.asyncio
async def test_none_arguments_are_reported_as_json_null_on_both_paths(monkeypatch):
    trace = AsyncMock()
    chunk = SimpleNamespace(
        type="ai",
        content="call",
        tool_calls=SimpleNamespace(name="search", args=None),
    )
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))
    await _service().ainvoke({"query": "hi"})
    ainvoke_end = trace.on_llm_end.await_args.args[0]

    trace.reset_mock()
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([chunk]))
    _ = [item async for item in _service().astream({"query": "hi"})]
    astream_end = trace.on_llm_end.await_args.args[0]

    assert ainvoke_end["tool_calls"] == [{"name": "search", "arguments": "null"}]
    assert astream_end["tool_calls"] == ainvoke_end["tool_calls"]


@pytest.mark.asyncio
async def test_on_llm_start_failure_does_not_fail_completed_calls(monkeypatch):
    trace = AsyncMock()
    trace.on_llm_start.side_effect = ValueError("trace backend down")
    _patch_llm_trace(monkeypatch, trace, factory=_Factory([_chunk("hello")]))

    result = await _service().ainvoke({"query": "hi"})

    assert result[0]["content"] == "hello"
    trace.on_llm_error.assert_not_awaited()
    trace.on_llm_end.assert_awaited_once_with(dict(content="hello"))

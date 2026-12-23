# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from unittest.mock import AsyncMock

import pytest

from jiuwen.orchestration.model_io import llm_service as llm_service_module
from jiuwen.orchestration.model_io.llm_service import LLMChatService


class _BoomFactory:
    @staticmethod
    def get_model(**kwargs):
        raise RuntimeError("model boom")


class _Service(LLMChatService):
    def invoke(self, inputs, **kwargs):
        raise NotImplementedError(type(self).__name__)


def _service() -> LLMChatService:
    return _Service(url="http://localhost:8000", model="test-model")


def _patch_llm_trace(monkeypatch, trace: AsyncMock) -> None:
    async def fake_before(self, inputs, kwargs):
        return trace

    monkeypatch.setattr(LLMChatService, "_before_action", fake_before)
    monkeypatch.setattr(
        LLMChatService,
        "_ensure_query_dialog",
        lambda self, inputs: [{"role": "user", "content": "hi"}],
    )
    monkeypatch.setattr(
        LLMChatService,
        "_to_request_param",
        lambda self, dialog, stream_mode=False: ({}, b'{"messages": []}'),
    )
    monkeypatch.setattr(llm_service_module, "ModelFactory", _BoomFactory)


@pytest.mark.asyncio
async def test_ainvoke_awaits_before_action_and_keeps_original_error(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(monkeypatch, trace)

    with pytest.raises(RuntimeError, match="model boom"):
        await _service().ainvoke({"query": "hi"})

    trace.on_llm_error.assert_awaited_once()


@pytest.mark.asyncio
async def test_astream_awaits_before_action_inside_running_loop(monkeypatch):
    trace = AsyncMock()
    _patch_llm_trace(monkeypatch, trace)

    with pytest.raises(RuntimeError, match="model boom"):
        async for _ in _service().astream({"query": "hi"}):
            pass

    trace.on_llm_error.assert_awaited_once()

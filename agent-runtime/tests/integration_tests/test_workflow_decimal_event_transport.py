# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise Decimal event serialization with a real Start -> Code -> End graph."""

import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.session.stream import BaseStreamMode
from openjiuwen.core.workflow import create_workflow_session

from agent_runtime.common.config import settings
from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from agent_runtime.serve.apis import orchestration


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [True, False], ids=["private", "public"])
async def test_inprocess_decimal_survives_graph_until_event_encoding(monkeypatch, structured):
    ir_path = Path(__file__).resolve().parents[1] / "resource" / "ir_file" / "workflow_code.json"
    ir = json.loads(ir_path.read_text(encoding="utf-8"))
    ir["is_published"] = True
    ir["configs"] = {"mode": "workflow"}
    _, code, end = ir["components"]
    code["configs"]["userFields"]["outputs"][0]["type"] = "object"
    code["configs"]["code"] = (
        'from decimal import Decimal\n'
        'def main(args):\n'
        '    return {"out": {"amounts": [{"amount": Decimal("100.0"), '
        '"precise": Decimal("12345678901234567890.123400")}]}}\n'
    )
    end["inputs"]["userFields"]["result"] = "done"
    end["outputs"]["userFields"] = {"report": f"${{{code['id']}.userFields.out}}"}
    end["configs"]["userFields"]["outputs"] = [{"id": "report", "type": "object", "sourceType": "ref"}]

    monkeypatch.setattr(settings.code_execution, "allow_local_exec", True)
    monkeypatch.setattr(settings.code_execution, "local_exec_mode", "inprocess")
    registry = SimpleNamespace(register=AsyncMock(), unregister=AsyncMock(), clear_suspension=AsyncMock())
    monkeypatch.setattr(orchestration, "get_execution_registry", lambda: registry)
    workflow = await (await IRConverter.async_ir_to_workflow(ir)).instantiate()
    execution_id = str(uuid4())
    session = create_workflow_session(session_id=execution_id)
    raw_amounts = []

    class Runner:
        async def run_streaming(self, req, execution_id):
            wrapper = WorkflowStreamDataWrapper(execution_id=execution_id)
            async for chunk in workflow.stream(
                {"query": "test"}, session, stream_modes=[BaseStreamMode.OUTPUT, BaseStreamMode.CUSTOM]
            ):
                if chunk.type == "message_end":
                    payload = getattr(chunk, "payload", getattr(chunk, "data", {}))
                    report = payload.get("userFields", {}).get("report")
                    if report is not None:
                        raw_amounts.append(report["amounts"][0])
                for event in wrapper.wrap_stream_data(chunk):
                    yield event

    stream = orchestration.stream_response(
        SimpleNamespace(conversation_id=execution_id), execution_id, Runner(), structured_output=structured,
    )
    frames = []
    async for item in stream:
        if isinstance(item, bytes):
            item = item.decode("utf-8")
        frames.append(json.loads(item.removeprefix("data: ")) if isinstance(item, str) else item)

    events = [frame["event"] for frame in frames]
    assert "error" not in events
    assert events[-1] == "done"
    assert events.count("done") == 1
    assert len(raw_amounts) == 1
    assert all(isinstance(value, Decimal) for value in raw_amounts[0].values())
    [end_fields] = [
        frame["data"]["outputs"]["user_fields"]
        for frame in frames
        if frame["event"] == "message_end" and "report" in frame["data"]["outputs"]["user_fields"]
    ]
    assert end_fields["report"]["amounts"] == [{"amount": "100.0", "precise": "12345678901234567890.123400"}]

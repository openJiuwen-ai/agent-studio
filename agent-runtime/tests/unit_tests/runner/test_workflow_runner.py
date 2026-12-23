# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for WorkflowRunner exception handling and QA resume tracing."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from opentelemetry import context as otel_context, trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider

from agent_runtime.observability.otel_id_generator import RequestDerivedIdGenerator
from agent_runtime.observability.otel_trace_context import (
    get_effective_trace_id_hex,
    reset_effective_trace_id_holder,
    reset_request_derived_trace_id,
    set_effective_trace_id_holder,
    set_request_derived_trace_id,
)
from agent_runtime.runner import workflow_runner
from agent_runtime.runner.workflow_runner import WorkflowRunner


def _make_mock_req(conversation_id="conv-1", query="test"):
    """Create a minimal ExecutionRequest mock."""
    req = MagicMock()
    req.conversation_id = conversation_id
    req.ir_path = "workflow/ir/test/test.json"
    req.query = query
    req.resume_input = None
    req.user_id = "testUser"
    req.params = MagicMock()
    req.params.is_debug = False
    req.params.model_dump = MagicMock(return_value={})
    req.params.conversation_history = []
    req.params.enable_memory_extract = False
    return req


class TestWorkflowRunnerAbortException:
    """Test WorkflowRunner behavior for WorkflowAbortException vs other ExecutionError.

    These tests patch the infrastructure layer of run_streaming() to isolate
    just the exception-handling try/except block.
    """

    @pytest.mark.asyncio
    async def test_abort_exception_done_event_uses_exception_node_info(self):
        """When WorkflowAbortException is raised, done event should use exception
        node's node_id/node_name/node_type, not the last normal node's."""
        from jiuwen.extension.workflow_node.utils import WorkflowAbortException

        abort_exc = WorkflowAbortException(
            data={"error_code": "10025"},
            node_id="node_exception",
            node_name="异常",
            node_type="jiuwen.exception",
        )
        events = await self._run_exception_path(abort_exc)

        done_events = [e for e in events if e["event"] == "done"]
        assert len(done_events) == 1
        assert done_events[0]["data"]["node_id"] == "node_exception"
        assert done_events[0]["data"]["node_name"] == "异常"
        assert done_events[0]["data"]["node_type"] == "jiuwen.exception"

    @pytest.mark.asyncio
    async def test_abort_exception_no_error_event(self):
        """WorkflowAbortException should NOT emit an error event (exception already sent via stream)."""
        from jiuwen.extension.workflow_node.utils import WorkflowAbortException

        abort_exc = WorkflowAbortException(
            data={"error_code": "10025"},
            node_id="node_exception",
            node_name="异常",
            node_type="jiuwen.exception",
        )
        events = await self._run_exception_path(abort_exc)

        error_events = [e for e in events if e["event"] == "error"]
        assert len(error_events) == 0

    @pytest.mark.asyncio
    async def test_other_execution_error_emits_error_event(self):
        """Non-WorkflowAbortException ExecutionError should still emit error event."""
        from openjiuwen.core.common.exception.codes import StatusCode
        from openjiuwen.core.common.exception.errors import ExecutionError

        other_exc = ExecutionError(StatusCode.ERROR, message="something broke")
        events = await self._run_exception_path(other_exc)

        error_events = [e for e in events if e["event"] == "error"]
        assert len(error_events) == 1

    @pytest.mark.asyncio
    async def test_abort_exception_clears_execution_id_store(self):
        """WorkflowAbortException should clear ExecutionIdStore so next run is independent."""
        from jiuwen.extension.workflow_node.utils import WorkflowAbortException

        abort_exc = WorkflowAbortException(
            data={"error_code": "10025"},
            node_id="node_exception",
            node_name="异常",
            node_type="jiuwen.exception",
        )

        with patch(
            "agent_runtime.runner.workflow_runner.ExecutionIdStore"
        ) as mock_store:
            mock_store.delete = AsyncMock()
            await self._run_exception_path(abort_exc)
            mock_store.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_other_execution_error_does_not_clear_execution_id_store(self):
        """Non-WorkflowAbortException should NOT clear ExecutionIdStore."""
        from openjiuwen.core.common.exception.codes import StatusCode
        from openjiuwen.core.common.exception.errors import ExecutionError

        other_exc = ExecutionError(StatusCode.ERROR, message="something broke")

        with patch(
            "agent_runtime.runner.workflow_runner.ExecutionIdStore"
        ) as mock_store:
            mock_store.delete = AsyncMock()
            await self._run_exception_path(other_exc)
            mock_store.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_abort_exception_missing_node_id_uses_last_node(self):
        """When WorkflowAbortException has no node_id (SubWorkflow case),
        done event should fallback to last_node and log a warning."""
        from jiuwen.extension.workflow_node.utils import WorkflowAbortException

        abort_exc = WorkflowAbortException(
            data={"error_code": "10025"},
            # No node_id, node_name, node_type — simulates SubWorkflow propagation
        )
        events = await self._run_exception_path(
            abort_exc, last_node={"node_id": "node_msg", "node_type": "jiuwen.message"}
        )

        done_events = [e for e in events if e["event"] == "done"]
        assert len(done_events) == 1
        # Falls back to last_node since e.node_id is None
        assert done_events[0]["data"]["node_id"] == "node_msg"

    # ── Helpers ──────────────────────────────────────────────────

    async def _run_exception_path(self, exception, last_node=None):
        """Run the exception-handling path of WorkflowRunner.run_streaming().

        Patches all infrastructure to isolate just the try/except block.
        Returns the list of yielded events from the except handler.
        """
        from agent_runtime.runner.workflow_stream_data_wrapper import (
            WorkflowStreamDataWrapper,
        )

        runner = WorkflowRunner(api_key="test-key")

        req = _make_mock_req()

        # Mock the wrapper — return a controllable last_node
        mock_wrapper = MagicMock(spec=WorkflowStreamDataWrapper)
        mock_wrapper.get_last_node.return_value = last_node or {
            "node_id": "node_msg",
            "node_type": "jiuwen.message",
        }
        mock_wrapper.wrap_stream_data = MagicMock(return_value=[])

        ir_json = {
            "workflowId": "wf-test",
            "workflowName": "TestWorkflow",
        }

        # Create a mock workflow that raises the exception immediately
        mock_workflow = MagicMock()

        async def _stream_raising(*args, **kwargs):
            raise exception
            yield  # make this an async generator

        mock_workflow.stream = _stream_raising

        # Patch all the infrastructure
        mock_checkpointer = MagicMock()
        mock_checkpointer.session_exists = AsyncMock(return_value=False)

        with patch(
            "agent_runtime.runner.workflow_runner.async_ir_load",
            new_callable=AsyncMock,
            return_value=ir_json,
        ), patch(
            "agent_runtime.runner.workflow_runner.IRConverter.extract_node_defs",
            new_callable=AsyncMock,
            return_value={"wf-test": {"node_msg": {"node_name": "消息", "node_type": "jiuwen.message"}}},
        ), patch.object(
            runner._ir_converter,
            "async_ir_to_workflow",
            new_callable=AsyncMock,
            return_value=mock_workflow,
        ), patch(
            "agent_runtime.runner.workflow_runner.create_conversation_context",
        ), patch(
            "agent_runtime.runner.workflow_runner.create_workflow_session_with_trace",
        ), patch(
            "agent_runtime.runner.workflow_runner.CheckpointerFactory.get_checkpointer",
            return_value=mock_checkpointer,
        ), patch(
            "agent_runtime.runner.workflow_runner.WorkflowStreamDataWrapper",
            return_value=mock_wrapper,
        ), patch(
            "agent_runtime.runner.workflow_runner.ExecutionIdStore.save",
            new_callable=AsyncMock,
        ), patch(
            "agent_runtime.runner.workflow_runner.ExecutionIdStore.get",
            new_callable=AsyncMock,
            return_value=None,
        ), patch(
            "agent_runtime.runner.workflow_runner._resolve_node_name",
            side_effect=lambda defs, wf_id, nid: nid,
        ):
            events = []
            async for event in runner.run_streaming(req, execution_id="exec-1"):
                events.append(event)
            return events


_SAVED_TRACE = "0123456789abcdef0123456789abcdef"
_SAVED_TRACE_ID = int(_SAVED_TRACE, 16)
_PREFETCH_TRACE_ID = 101
_BODY_TRACE_ID = 102


@contextmanager
def _request_trace(trace_id):
    token = set_request_derived_trace_id(trace_id)
    try:
        yield
    finally:
        reset_request_derived_trace_id(token)


@pytest.fixture
def resumed_workflow(monkeypatch):
    runner = WorkflowRunner(api_key="test-key")
    req = _make_mock_req()
    req.resume_input = "QA reply"
    workflow = SimpleNamespace()
    session = object()
    make_session = MagicMock(return_value=session)
    wrapper = MagicMock()

    def wrap_stream_data(chunk, **_):
        return [chunk]

    wrapper.wrap_stream_data.side_effect = wrap_stream_data
    monkeypatch.setattr(workflow_runner, "async_ir_load", AsyncMock(return_value={"workflowId": "wf-qa"}))
    monkeypatch.setattr(workflow_runner.IRConverter, "extract_node_defs", AsyncMock(return_value={}))
    monkeypatch.setattr(workflow_runner, "aget_or_create_workflow_instance", AsyncMock(return_value=workflow))
    monkeypatch.setattr(workflow_runner, "create_conversation_context", MagicMock())
    monkeypatch.setattr(workflow_runner, "create_workflow_session_with_trace", make_session)
    monkeypatch.setattr(workflow_runner, "WorkflowStreamDataWrapper", MagicMock(return_value=wrapper))
    monkeypatch.setattr(workflow_runner.TraceIdStore, "get", AsyncMock(return_value=_SAVED_TRACE))
    monkeypatch.setattr(workflow_runner.ExecutionIdStore, "get", AsyncMock(return_value="saved-execution"))
    monkeypatch.setattr(runner, "_is_session_interrupted", AsyncMock(return_value=True))
    monkeypatch.setattr(runner, "_is_session_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(runner, "_trigger_memory_extraction", AsyncMock())
    return runner, req, workflow, make_session


@pytest.mark.asyncio
async def test_qa_resume_restores_trace_in_both_prefetch_and_body_tasks(resumed_workflow):
    runner, req, workflow, make_session = resumed_workflow
    generator = RequestDerivedIdGenerator()
    trace_during_execution = []
    terminal_event = {"event": "done", "data": {"answer": "QA finished"}}

    async def upstream(inputs, *_args, **_kwargs):
        assert inputs.raw_inputs == "QA reply"
        trace_during_execution.append(generator.generate_trace_id())
        yield terminal_event
        trace_during_execution.append(generator.generate_trace_id())

    workflow.stream = upstream
    stream = runner.run_streaming(req, execution_id="new-execution")
    holder = set_effective_trace_id_holder()
    try:
        async def prefetch():
            with _request_trace(_PREFETCH_TRACE_ID):
                start = await anext(stream)
                return start, generator.generate_trace_id()

        start, after_prefetch = await asyncio.create_task(prefetch())
        assert start["event"] == "start"
        assert start["executionId"] == "saved-execution"
        assert get_effective_trace_id_hex() == _SAVED_TRACE

        with _request_trace(_BODY_TRACE_ID):
            assert await anext(stream) == terminal_event
            assert generator.generate_trace_id() == _BODY_TRACE_ID
            with pytest.raises(StopAsyncIteration):
                await anext(stream)
            assert generator.generate_trace_id() == _BODY_TRACE_ID
        assert after_prefetch == _PREFETCH_TRACE_ID
        assert trace_during_execution == [_SAVED_TRACE_ID, _SAVED_TRACE_ID]
        make_session.assert_called_once_with(
            session_id=req.conversation_id, trace_id=_SAVED_TRACE, execution_id="saved-execution",
        )
    finally:
        await stream.aclose()
        reset_effective_trace_id_holder(holder)


@pytest.mark.asyncio
async def test_qa_run_blocking_restores_ambient_span_without_an_upstream_span(resumed_workflow):
    runner, req, workflow, _ = resumed_workflow
    tracer = TracerProvider(id_generator=RequestDerivedIdGenerator()).get_tracer(__name__)

    async def upstream(*_args, **_kwargs):
        # Core attaches the root without detaching it in the iterator's task.
        span = tracer.start_span("qa")
        assert span.get_span_context().trace_id == _SAVED_TRACE_ID
        otel_context.attach(otel_trace.set_span_in_context(span))
        span.end()
        yield {"event": "done", "data": {"answer": "QA finished"}}

    workflow.stream = upstream
    ambient = otel_context.attach(otel_context.Context())
    try:
        with _request_trace(_BODY_TRACE_ID):
            assert await runner.run_blocking(req) == "QA finished"
            with tracer.start_as_current_span("after QA") as span:
                assert span.parent is None
                assert span.get_span_context().trace_id == _BODY_TRACE_ID
    finally:
        otel_context.detach(ambient)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_reason", [
    "start-only", "early-close", "business-error", "close-cancelled-future", "cancel", "cancel-during-close",
])
async def test_qa_resume_closes_its_upstream_without_leaking_trace(resumed_workflow, exit_reason):
    runner, req, workflow, _ = resumed_workflow
    generator = RequestDerivedIdGenerator()
    upstream_opened = []
    close_traces = []
    entered = asyncio.Event()
    closing = asyncio.Event()
    closed = asyncio.Event()
    error_reasons = {"business-error", "close-cancelled-future", "cancel-during-close"}
    event = {"event": "message", "data": {"answer": "part"}}

    class Upstream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            assert generator.generate_trace_id() == _SAVED_TRACE_ID
            entered.set()
            if exit_reason in error_reasons:
                raise RuntimeError("workflow failed")
            if exit_reason == "cancel":
                await asyncio.Future()
            return event

        async def aclose(self):
            await asyncio.sleep(0)
            close_traces.append(generator.generate_trace_id())
            closed.set()
            if exit_reason == "business-error":
                raise ValueError("close failed")
            if exit_reason == "close-cancelled-future":
                future = asyncio.Future()
                future.cancel()
                await future
            if exit_reason == "cancel-during-close":
                closing.set()
                await asyncio.Future()

    def upstream(*_args, **_kwargs):
        upstream_opened.append(generator.generate_trace_id())
        return Upstream()

    workflow.stream = upstream
    stream = runner.run_streaming(req)

    async def prefetch():
        with _request_trace(_PREFETCH_TRACE_ID):
            return await anext(stream)

    assert (await asyncio.create_task(prefetch()))["event"] == "start"

    async def consume():
        with _request_trace(_BODY_TRACE_ID):
            try:
                if exit_reason != "start-only":
                    received = await anext(stream)
                    if exit_reason in error_reasons:
                        assert received["event"] == "error"
                        assert closed.is_set(), "close before exposing the business error"
                    else:
                        assert received == event
            finally:
                await stream.aclose()
                assert generator.generate_trace_id() == _BODY_TRACE_ID

    body = asyncio.create_task(consume())
    if exit_reason in {"cancel", "cancel-during-close"}:
        await asyncio.wait_for((entered if exit_reason == "cancel" else closing).wait(), timeout=2)
        body.cancel()
        with pytest.raises(asyncio.CancelledError):
            await body
    else:
        await body
    expected = [] if exit_reason == "start-only" else [_SAVED_TRACE_ID]
    assert upstream_opened == close_traces == expected

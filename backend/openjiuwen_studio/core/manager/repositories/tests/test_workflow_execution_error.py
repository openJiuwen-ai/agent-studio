#!/usr/bin/env python
# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Regression coverage for workflow execution failure summaries."""
from datetime import datetime, timedelta

import pytest
from openjiuwen.core.session.stream import TraceSchema
from openjiuwen.core.session.tracer.span import TraceWorkflowSpan
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import openjiuwen_studio.core.manager.repositories.workflow_execution_repository as repository_module
from openjiuwen_studio.core.executor.util.utils import handle_stream_error
from openjiuwen_studio.models.workflow import WorkflowBaseDB
from openjiuwen_studio.models.workflow_execution import WorkflowExecutionDB, WorkflowExecutionDetailsDB
from openjiuwen_studio.schemas.workflow import WorkflowId


@pytest.fixture
def workflow_store(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'execution.sqlite3').as_posix()}")
    tables = [WorkflowBaseDB.__table__, WorkflowExecutionDB.__table__, WorkflowExecutionDetailsDB.__table__]
    WorkflowBaseDB.metadata.create_all(engine, tables=tables)
    sessions = sessionmaker(bind=engine)
    workflow = WorkflowId(
        space_id="test-space", workflow_id="test-workflow", workflow_version=WorkflowBaseDB.__version_none__
    )
    with sessions() as session:
        session.add(WorkflowBaseDB(**workflow.model_dump(), name="Test workflow"))
        session.commit()
    monkeypatch.setattr(repository_module, "get_db_jw", lambda _db_session=None: sessions())
    try:
        yield workflow, sessions
    finally:
        engine.dispose()


def _started_span():
    return TraceWorkflowSpan(
        trace_id="test-trace",
        execution_id="test-execution",
        invoke_id="node-1",
        component_name="Test component",
        component_type="Start",
        status="start",
        start_time=datetime(2026, 1, 1, 0, 0, 0),
    )


@pytest.mark.asyncio
async def test_stream_error_preserves_code_and_reason_in_workflow_summary(workflow_store):
    workflow, sessions = workflow_store
    started = _started_span()
    terminal = started.model_copy(update={"end_time": started.start_time + timedelta(seconds=1)})
    last_chunk = TraceSchema(type="tracer_workflow", payload=terminal.model_dump(by_alias=True))

    await handle_stream_error([started], [], last_chunk, -1, "Test workflow failure", workflow)

    with sessions() as session:
        summary = session.scalars(select(WorkflowExecutionDB)).one()
        assert summary.status == "error"
        assert summary.error_code == -1
        assert summary.fail_reason == "Test workflow failure"


@pytest.mark.parametrize("raw_code, expected_code", [("102", 102), ("bad", None)])
def test_structured_failure_keeps_its_message(workflow_store, raw_code, expected_code):
    workflow, sessions = workflow_store
    started = _started_span()
    failed = started.model_copy(update={"status": "error", "error": {"code": raw_code, "message": "detail"}})

    repository_module.workflow_execution_repository.create_workflow_execution_log(workflow, [started, failed])

    with sessions() as session:
        summary = session.scalars(select(WorkflowExecutionDB)).one()
        assert summary.error_code == expected_code
        assert summary.fail_reason == "detail"

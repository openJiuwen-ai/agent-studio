# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""终止接口 403 错误码按被取消执行的实际入口类型选择（#1882）。"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from agent_runtime.serve.apis.orchestration import (
    _CODE_AGENT_PERMISSION,
    _CODE_WORKFLOW_PERMISSION,
    CancelCheckContext,
    _permission_code_of,
    cancel_execution,
)
from fastapi.responses import JSONResponse


def _make_request(headers: dict | None = None):
    from fastapi import Request

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/proj-1/conversations/conv-1/cancel",
        "headers": [
            (k.lower().encode("utf-8"), v.encode("utf-8")) for k, v in (headers or {}).items()
        ],
        "query_string": b"",
    }
    return Request(scope)


def _registry(registration: dict | None, suspension: dict | None = None):
    registry = MagicMock()
    registry.get_registration = AsyncMock(return_value=registration or {})
    registry.get_suspension = AsyncMock(return_value=suspension or {})
    registry.mark_cancelled = AsyncMock()
    return registry


class TestPermissionCodeSelection:
    """码表跟资源走：调用方传错入口参数也不会拿到另一类资源的错误码。"""

    @staticmethod
    def test_workflow_snapshot_wins_over_agent_query():
        ctx = CancelCheckContext(project_id="p", agent_id="agent-x")
        assert _permission_code_of({"entry_type": "workflow"}, ctx) == _CODE_WORKFLOW_PERMISSION

    @staticmethod
    def test_agent_snapshot_wins_over_workflow_query():
        ctx = CancelCheckContext(project_id="p", workflow_id="wf-x")
        assert _permission_code_of({"entry_type": "agent"}, ctx) == _CODE_AGENT_PERMISSION

    @staticmethod
    def test_legacy_snapshot_falls_back_to_query():
        assert (
            _permission_code_of({}, CancelCheckContext(project_id="p", agent_id="a"))
            == _CODE_AGENT_PERMISSION
        )
        assert (
            _permission_code_of({}, CancelCheckContext(project_id="p", workflow_id="w"))
            == _CODE_WORKFLOW_PERMISSION
        )
        assert (
            _permission_code_of({}, CancelCheckContext(project_id="p"))
            == _CODE_WORKFLOW_PERMISSION
        )


class TestCancelEndpointCodeMismatch:
    """端点级：入口参数与快照类型不一致时，仍按快照类型给码。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_workflow_run_cancelled_with_agent_query():
        registry = _registry(
            {
                "instance_id": "i-1",
                "project_id": "proj-1",
                "agent_id": "wf-real",
                "entry_type": "workflow",
            }
        )
        sentinel = JSONResponse(status_code=403, content={"error_code": "sentinel"})

        with patch("agent_runtime.serve.apis.orchestration._build_error_response") as ber:
            ber.return_value = sentinel
            with patch(
                "agent_runtime.serve.apis.orchestration.get_execution_registry", lambda: registry
            ):
                resp = await cancel_execution(
                    _make_request(),
                    project_id="proj-1",
                    conversation_id="conv-1",
                    agent_id="agent-wrong",
                )

        assert resp is sentinel
        ber.assert_called_once_with(403, _CODE_WORKFLOW_PERMISSION, "zh-cn")

    @staticmethod
    @pytest.mark.asyncio
    async def test_agent_run_cancelled_with_workflow_query():
        registry = _registry(
            {
                "instance_id": "i-1",
                "project_id": "proj-1",
                "agent_id": "agent-real",
                "entry_type": "agent",
            }
        )
        sentinel = JSONResponse(status_code=403, content={"error_code": "sentinel"})

        with patch("agent_runtime.serve.apis.orchestration._build_error_response") as ber:
            ber.return_value = sentinel
            with patch(
                "agent_runtime.serve.apis.orchestration.get_execution_registry", lambda: registry
            ):
                resp = await cancel_execution(
                    _make_request(),
                    project_id="proj-1",
                    conversation_id="conv-1",
                    workflow_id="wf-wrong",
                )

        assert resp is sentinel
        ber.assert_called_once_with(403, _CODE_AGENT_PERMISSION, "zh-cn")

    @staticmethod
    @pytest.mark.asyncio
    async def test_suspended_workflow_run_cancelled_with_agent_query():
        """挂起快照路径同样按 entry_type 选码。"""
        registry = _registry(
            None,
            {
                "project_id": "proj-1",
                "agent_id": "wf-suspended",
                "entry_type": "workflow",
            },
        )
        sentinel = JSONResponse(status_code=403, content={"error_code": "sentinel"})

        with patch("agent_runtime.serve.apis.orchestration._build_error_response") as ber:
            ber.return_value = sentinel
            with patch(
                "agent_runtime.serve.apis.orchestration.get_execution_registry", lambda: registry
            ):
                resp = await cancel_execution(
                    _make_request(),
                    project_id="proj-1",
                    conversation_id="conv-1",
                    agent_id="agent-wrong",
                )

        assert resp is sentinel
        ber.assert_called_once_with(403, _CODE_WORKFLOW_PERMISSION, "zh-cn")
        registry.mark_cancelled.assert_not_awaited()

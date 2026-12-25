# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Unit tests for FastRedisCheckpointer."""

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_runtime.runner.fast_redis_checkpointer import (
    FastRedisCheckpointer,
    NsIndexingGraphStore,
)


def _make_mock_delegate():
    """Create a mock RedisCheckpointer with all abstract methods."""
    delegate = MagicMock()
    delegate.pre_workflow_execute = AsyncMock()
    delegate.post_workflow_execute = AsyncMock()
    delegate.pre_agent_execute = AsyncMock()
    delegate.pre_agent_team_execute = AsyncMock()
    delegate.interrupt_agent_execute = AsyncMock()
    delegate.post_agent_execute = AsyncMock()
    delegate.post_agent_team_execute = AsyncMock()
    delegate.session_exists = AsyncMock()
    delegate.release = AsyncMock()
    delegate.graph_store = MagicMock(return_value=MagicMock())
    # workflow_storage mock — set via setattr to avoid protected-access lint
    workflow_storage_mock = MagicMock()
    workflow_storage_mock.clear = AsyncMock()
    setattr(delegate, "_workflow_storage", workflow_storage_mock)
    # graph_state mock — used as fallback for prefix delete
    graph_state_mock = MagicMock()
    graph_state_mock.delete = AsyncMock()
    setattr(delegate, "_graph_state", graph_state_mock)
    return delegate


def _smembers(index_members, sentinel_members=(b"wf-1",)):
    """SMEMBERS side effect: NS index SET first, then sentinel SET (Step 1.5 guard)."""
    return AsyncMock(side_effect=[set(index_members), set(sentinel_members)])


def _scan_iter(keys):
    """scan_iter mock yielding the given keys (prefix-delete fallback)."""

    async def _gen(*args, **kwargs):
        for key in keys:
            yield key

    return MagicMock(side_effect=_gen)


@pytest.fixture
def mock_delegate():
    return _make_mock_delegate()


@pytest.fixture
def mock_redis():
    """Create a mock redis.asyncio.Redis client."""
    return MagicMock()


@pytest.fixture
def checkpointer(mock_delegate, mock_redis):
    return FastRedisCheckpointer(
        delegate=mock_delegate,
        redis_client=mock_redis,
        ttl_seconds=86400,
    )


class TestSessionExists:
    @pytest.mark.asyncio
    async def test_session_exists_no_sentinel(self, checkpointer, mock_redis):
        """New session: sentinel SET empty → returns False."""
        mock_redis.scard = AsyncMock(return_value=0)
        result = await checkpointer.session_exists("test-session-123")
        assert result is False
        mock_redis.scard.assert_awaited_once_with(
            "agentBuilder:session_exists:test-session-123"
        )

    @pytest.mark.asyncio
    async def test_session_exists_with_sentinel(self, checkpointer, mock_redis):
        """Existing session: sentinel SET has members → returns True."""
        mock_redis.scard = AsyncMock(return_value=1)
        result = await checkpointer.session_exists("test-session-123")
        assert result is True
        mock_redis.scard.assert_awaited_once_with(
            "agentBuilder:session_exists:test-session-123"
        )

    @pytest.mark.asyncio
    async def test_session_exists_multiple_workflows(self, checkpointer, mock_redis):
        """Session with multiple workflow sentinels (nested workflow) → returns True."""
        mock_redis.scard = AsyncMock(return_value=2)
        result = await checkpointer.session_exists("test-session-123")
        assert result is True

    @pytest.mark.asyncio
    async def test_session_exists_redis_error_returns_false(
        self, checkpointer, mock_redis
    ):
        """Redis error on SCARD → return False (safe default)."""
        mock_redis.scard = AsyncMock(side_effect=Exception("Redis down"))
        result = await checkpointer.session_exists("test-session-123")
        assert result is False


class TestHasWorkflowCheckpoint:
    @pytest.mark.asyncio
    async def test_sentinel_hit_returns_true(self, checkpointer, mock_redis):
        """Active checkpoint: workflow_id in sentinel SET → returns True."""
        mock_redis.sismember = AsyncMock(return_value=1)
        result = await checkpointer.has_workflow_checkpoint(
            "test-session-123", "wf-1"
        )
        assert result is True
        mock_redis.sismember.assert_awaited_once_with(
            "agentBuilder:session_exists:test-session-123", "wf-1"
        )

    @pytest.mark.asyncio
    async def test_sentinel_miss_returns_false(self, checkpointer, mock_redis):
        """Checkpoint cleaned (SREM'd): workflow_id not in sentinel SET → False."""
        mock_redis.sismember = AsyncMock(return_value=0)
        result = await checkpointer.has_workflow_checkpoint(
            "test-session-123", "wf-1"
        )
        assert result is False
        mock_redis.sismember.assert_awaited_once_with(
            "agentBuilder:session_exists:test-session-123", "wf-1"
        )

    @pytest.mark.asyncio
    async def test_redis_error_returns_true_conservatively(
        self, checkpointer, mock_redis
    ):
        """Redis error on SISMEMBER → return True (safe default, keeps recovery)."""
        mock_redis.sismember = AsyncMock(side_effect=Exception("Redis down"))
        result = await checkpointer.has_workflow_checkpoint(
            "test-session-123", "wf-1"
        )
        assert result is True


class TestPreWorkflowExecute:
    @pytest.mark.asyncio
    async def test_pre_workflow_writes_sentinel(self, checkpointer, mock_delegate, mock_redis):
        """pre_workflow_execute delegates + SADD workflow_id to sentinel SET."""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")

        await checkpointer.pre_workflow_execute(mock_session, MagicMock())

        # Delegate was called
        mock_delegate.pre_workflow_execute.assert_awaited_once()
        # SADD workflow_id to sentinel SET
        mock_redis.sadd.assert_any_await(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )
        # TTL set on the SET key
        mock_redis.expire.assert_any_await(
            "agentBuilder:session_exists:sess-1", 86400
        )

    @pytest.mark.asyncio
    async def test_pre_workflow_sentinel_write_failure_no_raise(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Sentinel write failure does NOT raise — logs warning."""
        mock_redis.sadd = AsyncMock(side_effect=Exception("Redis write error"))
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")

        # Should NOT raise
        await checkpointer.pre_workflow_execute(mock_session, MagicMock())

        # Delegate was still called
        mock_delegate.pre_workflow_execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_fresh_run_is_marked_and_indexed(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """非 InteractiveInput = 全新进入：写入 #indexed 标记并登记 fresh run。"""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.delete = AsyncMock(return_value=2)
        mock_delegate.graph_store.return_value.get = AsyncMock(return_value="state")
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")

        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})

        mock_redis.sadd.assert_any_await(
            "agentBuilder:graph_ns:sess-1", "#indexed:wf-1"
        )
        mock_redis.expire.assert_any_await("agentBuilder:graph_ns:sess-1", 86400)
        # 已登记为 fresh run：graph_store 读到的 checkpoint 被读时守卫丢弃
        assert await checkpointer.graph_store().get("sess-1", "wf-1") is None

    @pytest.mark.asyncio
    async def test_resume_is_not_marked_and_clears_fresh(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """InteractiveInput = 中断恢复：不打标记，且撤销可能残留的 fresh 登记。"""
        from openjiuwen.core.session import InteractiveInput

        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.delete = AsyncMock()
        mock_delegate.graph_store.return_value.get = AsyncMock(return_value="state")
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")
        # 先以全新输入进入（登记 fresh），再以 InteractiveInput 恢复
        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})
        calls_before = len(mock_redis.sadd.await_args_list)

        await checkpointer.pre_workflow_execute(mock_session, InteractiveInput())

        # 恢复只写哨兵，不写索引标记
        resume_calls = [
            c.args for c in mock_redis.sadd.await_args_list[calls_before:]
        ]
        assert resume_calls == [("agentBuilder:session_exists:sess-1", "wf-1")]
        # fresh 登记已撤销：恢复路径正常读取 checkpoint
        assert await checkpointer.graph_store().get("sess-1", "wf-1") == "state"
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_workflow_id_skips_mark(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """workflow_id 为空：不写标记、不登记 fresh（避免波及整个会话）。"""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.delete = AsyncMock()
        mock_delegate.graph_store.return_value.get = AsyncMock(return_value="state")
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="")

        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})

        index_calls = [
            c.args for c in mock_redis.sadd.await_args_list
            if c.args[0] == "agentBuilder:graph_ns:sess-1"
        ]
        assert index_calls == []
        # 未登记 fresh：graph_store 正常返回 checkpoint
        assert await checkpointer.graph_store().get("sess-1", "wf-1") == "state"
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_marker_write_failure_does_not_raise(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """标记 SADD 失败只告警：清理会退回 prefix 兜底，不阻断执行。"""
        mock_redis.sadd = AsyncMock(side_effect=[1, Exception("Redis write error")])
        mock_redis.expire = AsyncMock(return_value=True)
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")

        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})

        mock_delegate.pre_workflow_execute.assert_awaited_once()


class TestPostWorkflowExecute:
    @staticmethod
    def _make_session(session_id="sess-1", workflow_id="wf-1"):
        mock = MagicMock()
        mock.session_id = MagicMock(return_value=session_id)
        mock.workflow_id = MagicMock(return_value=workflow_id)
        return mock

    @pytest.mark.asyncio
    async def test_normal_completion_deletes_sentinel_and_graph_keys(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Normal completion: precise GraphStore delete + SREM from sentinel SET + workflow_storage.clear."""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_session = self._make_session()

        result = {}  # No TASK_STATUS_INTERRUPT → normal completion
        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Redis.delete called with precise GraphStore keys
        expected_type_key = "sess-1:workflow-graph:wf-1:checkpoint_data_type"
        expected_value_key = "sess-1:workflow-graph:wf-1:checkpoint_data_value"
        mock_redis.delete.assert_any_call(expected_type_key, expected_value_key)

        # SREM ns from NS index SET (not DELETE the whole key)
        mock_redis.srem.assert_any_call("agentBuilder:graph_ns:sess-1", "wf-1")
        # SREM workflow_id from sentinel SET (Redis auto-deletes empty SET)
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )

        # No manual DELETE of the sentinel key or NS index key
        delete_calls = [c[0][0] for c in mock_redis.delete.call_args_list if c[0]]
        assert "agentBuilder:session_exists:sess-1" not in delete_calls
        assert "agentBuilder:graph_ns:sess-1" not in delete_calls

        # workflow_storage.clear delegated
        getattr(mock_delegate, "_workflow_storage").clear.assert_awaited_once_with("wf-1", "sess-1")

    @pytest.mark.asyncio
    async def test_normal_completion_set_not_empty_keeps_key(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Normal completion: SREM only removes own workflow_id, never DELETEs the SET."""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_session = self._make_session()

        result = {}
        await checkpointer.post_workflow_execute(mock_session, result, None)

        # SREM called for own workflow_id on sentinel SET and ns on NS index SET
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )
        mock_redis.srem.assert_any_call(
            "agentBuilder:graph_ns:sess-1", "wf-1"
        )
        # No manual DELETE of the sentinel key or NS index key
        delete_calls = [c[0][0] for c in mock_redis.delete.call_args_list if c[0]]
        assert "agentBuilder:session_exists:sess-1" not in delete_calls
        assert "agentBuilder:graph_ns:sess-1" not in delete_calls

    @pytest.mark.asyncio
    async def test_exception_path_clears_checkpoint(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Non-WorkflowAbortException path: clear checkpoint + SREM (terminal state).

        Any execution exception (plugin config error, runtime error, etc.) is treated
        as a terminal state, not an interrupt. The checkpoint is cleared and the
        workflow_id is SREM'd from the sentinel SET so the next run with the same
        conversation_id starts fresh instead of erroneously resuming from the failed
        node. True interrupts go through the exception=None branch and are unaffected.
        """
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_session = self._make_session()
        test_exception = RuntimeError("boom")

        await checkpointer.post_workflow_execute(mock_session, None, test_exception)

        # Delegate.post_workflow_execute should NOT be called (we clear ourselves)
        mock_delegate.post_workflow_execute.assert_not_called()

        # Redis.delete called with precise GraphStore keys (same as normal completion)
        expected_type_key = "sess-1:workflow-graph:wf-1:checkpoint_data_type"
        expected_value_key = "sess-1:workflow-graph:wf-1:checkpoint_data_value"
        mock_redis.delete.assert_any_call(expected_type_key, expected_value_key)

        # SREM workflow_id from sentinel SET and ns from NS index SET
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )
        mock_redis.srem.assert_any_call(
            "agentBuilder:graph_ns:sess-1", "wf-1"
        )

        # workflow_storage.clear delegated
        getattr(mock_delegate, "_workflow_storage").clear.assert_awaited_once_with("wf-1", "sess-1")

    @pytest.mark.asyncio
    async def test_workflow_abort_exception_clears_checkpoint(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """WorkflowAbortException (异常结束节点) clears checkpoint like normal completion."""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_session = self._make_session()

        from jiuwen.extension.workflow_node.utils import WorkflowAbortException
        abort_exc = WorkflowAbortException(
            data={"error_code": "10025"},
            node_id="node_1782702227731",
            node_name="异常",
            node_type="jiuwen.exception",
        )

        await checkpointer.post_workflow_execute(mock_session, None, abort_exc)

        # Delegate.post_workflow_execute should NOT be called (we handle it ourselves)
        mock_delegate.post_workflow_execute.assert_not_called()

        # Redis.delete called with precise GraphStore keys (same as normal completion)
        expected_type_key = "sess-1:workflow-graph:wf-1:checkpoint_data_type"
        expected_value_key = "sess-1:workflow-graph:wf-1:checkpoint_data_value"
        mock_redis.delete.assert_any_call(expected_type_key, expected_value_key)

        # SREM workflow_id from sentinel SET and ns from NS index SET
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )
        mock_redis.srem.assert_any_call(
            "agentBuilder:graph_ns:sess-1", "wf-1"
        )

        # workflow_storage.clear delegated
        getattr(mock_delegate, "_workflow_storage").clear.assert_awaited_once_with("wf-1", "sess-1")

    @pytest.mark.asyncio
    async def test_exception_path_clears_without_raising(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Exception path: decorator clears checkpoint and returns normally.

        Exception propagation is NOT the decorator's responsibility — it is handled
        by CompiledGraph._invoke (patched version, see workflow_sub_stream_patch.py),
        which re-raises the exception after post_workflow_execute returns. Therefore
        the decorator must NOT call delegate.post_workflow_execute (which would save
        the checkpoint) and must NOT raise itself; it just clears and returns.
        """
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_session = self._make_session()
        test_exception = RuntimeError("workflow failed")

        # Decorator returns normally (does not raise); _invoke re-raises separately
        await checkpointer.post_workflow_execute(mock_session, None, test_exception)

        # Delegate.post_workflow_execute NOT called (no checkpoint save)
        mock_delegate.post_workflow_execute.assert_not_called()

        # Checkpoint cleared: GraphStore keys deleted + workflow_id SREM'd from sentinel SET + ns SREM'd from NS index
        mock_redis.delete.assert_called()
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "wf-1"
        )
        mock_redis.srem.assert_any_call(
            "agentBuilder:graph_ns:sess-1", "wf-1"
        )

    @pytest.mark.asyncio
    async def test_interrupt_path_keeps_sentinel(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Interrupt path: delegate saves checkpoint, sentinel kept."""
        mock_session = self._make_session()
        # Simulate TASK_STATUS_INTERRUPT present in result
        # TASK_STATUS_INTERRUPT = "__interrupt__" (from openjiuwen.core.graph.pregel)
        result = {"__interrupt__": True}

        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Delegate was called (saves checkpoint)
        mock_delegate.post_workflow_execute.assert_awaited_once()
        # No Redis delete or SREM calls
        mock_redis.delete.assert_not_called()
        mock_redis.srem.assert_not_called()

    @pytest.mark.asyncio
    async def test_fresh_mark_cleared_when_run_ends(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """运行结束（完成 / 异常 / 中断）后 fresh 登记失效，恢复路径不受读守卫影响。"""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.delete = AsyncMock()
        mock_delegate.graph_store.return_value.get = AsyncMock(return_value="state")
        mock_session = self._make_session()
        # 全新进入（登记 fresh）→ 运行结束（中断）
        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})
        await checkpointer.post_workflow_execute(
            mock_session, {"__interrupt__": True}, None
        )

        # fresh 登记已失效：后续恢复读到的 checkpoint 正常返回
        assert await checkpointer.graph_store().get("sess-1", "wf-1") == "state"
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_precise_delete_failure_falls_back_to_prefix_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Precise batch_delete failure → fallback to prefix GraphStore delete."""
        mock_redis.delete = AsyncMock(side_effect=Exception("Redis delete error"))
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_redis.scan_iter = MagicMock(side_effect=Exception("scan failed"))
        mock_session = self._make_session()
        result = {}  # Normal completion

        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Fallback to delegate's _graph_state.delete (prefix delete)
        getattr(mock_delegate, "_graph_state").delete.assert_awaited_once_with("sess-1", "wf-1")
        # Delegate.post_workflow_execute NOT called (prefix delete succeeded)
        mock_delegate.post_workflow_execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_precise_delete_failure_and_prefix_failure_falls_back_to_delegate(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Both precise and prefix delete fail → fallback to delegate post_workflow_execute."""
        mock_redis.delete = AsyncMock(side_effect=Exception("Redis delete error"))
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_redis.scan_iter = MagicMock(side_effect=Exception("scan failed"))
        getattr(mock_delegate, "_graph_state").delete = AsyncMock(
            side_effect=Exception("prefix delete also failed")
        )
        mock_session = self._make_session()
        result = {}

        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Delegate.post_workflow_execute called as final fallback
        mock_delegate.post_workflow_execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_workflow_storage_clear_failure_falls_back_to_delegate(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """workflow_storage.clear() failure → fallback to delegate."""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        getattr(mock_delegate, "_workflow_storage").clear = AsyncMock(
            side_effect=Exception("Redis error in clear")
        )
        mock_session = self._make_session()
        result = {}

        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Fallback to delegate's post_workflow_execute
        mock_delegate.post_workflow_execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_no_workflow_storage_falls_back_to_delegate(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """If delegate has no _workflow_storage attribute → fallback to delegate."""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        # Remove _workflow_storage from delegate to simulate missing attribute
        delattr(mock_delegate, "_workflow_storage")
        mock_session = self._make_session()
        result = {}

        await checkpointer.post_workflow_execute(mock_session, result, None)

        # Fallback to delegate's post_workflow_execute
        mock_delegate.post_workflow_execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_sub_workflow_completion_preserves_main_checkpoint(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Sub-workflow normal completion does NOT delete main workflow's checkpoint.

        This is the core regression test: when a sub-workflow completes normally,
        _clear_checkpoint_and_sentinel must only delete GraphStore keys whose ns
        matches the sub-workflow's workflow_id, preserving the main workflow's
        interrupt checkpoint for resume.

        The NS index SET contains both main and sub NS, but only sub-wf matches
        the workflow_id filter. Main-wf's keys must NOT be deleted.
        """
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        # NS index contains both main-wf and sub-wf; only sub-wf is marked as
        # having entered fresh on this version
        mock_redis.smembers = _smembers(
            {b"main-wf", b"sub-wf", b"#indexed:sub-wf"},
            sentinel_members=(b"main-wf", b"sub-wf"),
        )
        # Sub-workflow completes normally
        sub_session = self._make_session(session_id="sess-1", workflow_id="sub-wf")
        result = {}

        await checkpointer.post_workflow_execute(sub_session, result, None)

        # SREM only sub-wf from sentinel SET, NOT main-wf
        mock_redis.srem.assert_any_call(
            "agentBuilder:session_exists:sess-1", "sub-wf"
        )
        # SREM only sub-wf from NS index SET, NOT main-wf
        mock_redis.srem.assert_any_call(
            "agentBuilder:graph_ns:sess-1", "sub-wf"
        )
        # main-wf must NOT be SREM'd from either SET
        srem_args = [c.args for c in mock_redis.srem.call_args_list]
        for args in srem_args:
            assert "main-wf" not in args, \
                f"main-wf should not be SREM'd, but got call: {args}"

        # GraphStore keys for sub-wf were deleted
        expected_type_key = "sess-1:workflow-graph:sub-wf:checkpoint_data_type"
        expected_value_key = "sess-1:workflow-graph:sub-wf:checkpoint_data_value"
        mock_redis.delete.assert_any_call(expected_type_key, expected_value_key)

        # GraphStore keys for main-wf must NOT be deleted
        main_type_key = "sess-1:workflow-graph:main-wf:checkpoint_data_type"
        main_value_key = "sess-1:workflow-graph:main-wf:checkpoint_data_value"
        delete_calls = [c.args for c in mock_redis.delete.call_args_list]
        for args in delete_calls:
            assert main_type_key not in args, \
                f"main-wf type key should not be deleted, but got: {args}"
            assert main_value_key not in args, \
                f"main-wf value key should not be deleted, but got: {args}"

    @pytest.mark.asyncio
    async def test_main_workflow_deletes_sub_ns_with_pipe_separator(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Main workflow completion deletes its own NS + sub-NS (pipe separator).

        Sub-workflow NS format is {main}|{exe}|{sub}. The prefix filter
        ns.startswith(workflow_id) must match both main NS and sub-NS.
        """
        mock_redis.delete = AsyncMock(return_value=4)
        mock_redis.srem = AsyncMock(return_value=1)
        main_wf = "663621b9-f3b7-4c01-b278-960f860178f2"
        sub_ns = f"{main_wf}|exe-123|sub-wf-456"
        mock_redis.smembers = _smembers(
            {main_wf.encode(), sub_ns.encode(), f"#indexed:{main_wf}".encode()}
        )

        main_session = self._make_session(session_id="sess-1", workflow_id=main_wf)
        result = {}

        await checkpointer.post_workflow_execute(main_session, result, None)

        # Both main NS and sub-NS keys should be deleted
        main_type = f"sess-1:workflow-graph:{main_wf}:checkpoint_data_type"
        sub_type = f"sess-1:workflow-graph:{sub_ns}:checkpoint_data_type"
        delete_args = [args for c in mock_redis.delete.call_args_list for args in c.args]
        assert main_type in delete_args
        assert sub_type in delete_args

        # Both NS SREM'd from index
        srem_index_calls = [
            c.args for c in mock_redis.srem.call_args_list
            if c.args[0] == "agentBuilder:graph_ns:sess-1"
        ]
        srem_members = set()
        for call_args in srem_index_calls:
            srem_members.update(call_args[1:])
        assert main_wf in srem_members
        assert sub_ns in srem_members


class TestDelegatePassthrough:
    @pytest.mark.asyncio
    async def test_pre_agent_execute(self, checkpointer, mock_delegate):
        mock_session = MagicMock()
        await checkpointer.pre_agent_execute(mock_session, "inputs")
        mock_delegate.pre_agent_execute.assert_awaited_once_with(mock_session, "inputs")

    @pytest.mark.asyncio
    async def test_pre_agent_team_execute(self, checkpointer, mock_delegate):
        mock_session = MagicMock()
        await checkpointer.pre_agent_team_execute(mock_session, "inputs")
        mock_delegate.pre_agent_team_execute.assert_awaited_once_with(mock_session, "inputs")

    @pytest.mark.asyncio
    async def test_interrupt_agent_execute(self, checkpointer, mock_delegate):
        mock_session = MagicMock()
        await checkpointer.interrupt_agent_execute(mock_session)
        mock_delegate.interrupt_agent_execute.assert_awaited_once_with(mock_session)

    @pytest.mark.asyncio
    async def test_post_agent_execute(self, checkpointer, mock_delegate):
        mock_session = MagicMock()
        await checkpointer.post_agent_execute(mock_session)
        mock_delegate.post_agent_execute.assert_awaited_once_with(mock_session)

    @pytest.mark.asyncio
    async def test_post_agent_team_execute(self, checkpointer, mock_delegate):
        mock_session = MagicMock()
        await checkpointer.post_agent_team_execute(mock_session)
        mock_delegate.post_agent_team_execute.assert_awaited_once_with(mock_session)

    @pytest.mark.asyncio
    async def test_release_uses_fast_path_not_delegate(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() with agent_id=None uses fast O(K) path, NOT delegate.

        Sentinel SET is NOT deleted — relies on TTL for cleanup.
        Delegate.release should NOT be called on the fast path.
        """
        # Both index SETs return some members
        mock_redis.smembers = AsyncMock(
            side_effect=[{"ns-1"}, {"wf-1"}]  # NS index, sentinel
        )
        mock_redis.delete = AsyncMock(return_value=5)

        await checkpointer.release("sess-1")

        # Fast path: delegate.release NOT called
        mock_delegate.release.assert_not_called()
        # Sentinel SET NOT deleted (only NS index + checkpoint keys deleted)
        # First delete call: checkpoint keys, second: NS index SET
        assert mock_redis.delete.await_count >= 1

    @pytest.mark.asyncio
    async def test_release_no_keys_skips_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() with empty index SETs → no keys to delete, returns early."""
        mock_redis.smembers = AsyncMock(return_value=set())  # both SETs empty
        mock_redis.delete = AsyncMock(return_value=0)

        await checkpointer.release("sess-1")

        # No checkpoint keys to delete; NS index SET also empty/absent
        # Only the bare session_id key is in the list
        mock_delegate.release.assert_not_called()

    @pytest.mark.asyncio
    async def test_release_falls_back_on_smembers_failure(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() falls back to delegate when SMEMBERS raises."""
        mock_redis.smembers = AsyncMock(side_effect=Exception("Redis down"))

        await checkpointer.release("sess-1")

        # Fallback: delegate.release called with scan_iter path
        mock_delegate.release.assert_awaited_once_with("sess-1", None)

    @pytest.mark.asyncio
    async def test_release_falls_back_on_delete_failure(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() falls back to delegate when batch delete raises."""
        mock_redis.smembers = AsyncMock(
            side_effect=[{"ns-1"}, {"wf-1"}]
        )
        mock_redis.delete = AsyncMock(side_effect=Exception("Delete failed"))

        await checkpointer.release("sess-1")

        # Fallback: delegate.release called
        mock_delegate.release.assert_awaited_once_with("sess-1", None)

    @pytest.mark.asyncio
    async def test_release_with_agent_id(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """Agent-specific release delegates directly (no scan_iter)."""
        await checkpointer.release("sess-1", agent_id="agent-1")
        mock_delegate.release.assert_awaited_once_with("sess-1", "agent-1")

    @pytest.mark.asyncio
    async def test_release_deletes_correct_key_types(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() collects graph keys, workflow state keys, and bare session key."""
        mock_redis.smembers = AsyncMock(
            side_effect=[{"wf-1"}, {"wf-1"}]  # NS index, sentinel
        )
        mock_redis.delete = AsyncMock(return_value=10)

        await checkpointer.release("sess-1")

        # Collect all keys from ALL delete calls (checkpoint keys + NS index)
        # delete(*keys) unpacks the list, so each key is a separate positional arg
        all_keys = []
        for call in mock_redis.delete.await_args_list:
            all_keys.extend(call.args)

        # Graph state keys (2 per ns)
        assert any("workflow-graph" in k and "checkpoint_data_type" in k for k in all_keys)
        assert any("workflow-graph" in k and "checkpoint_data_value" in k for k in all_keys)
        # Workflow state keys (4 per workflow_id)
        assert any("workflow_state_blobs" in k for k in all_keys)
        assert any("workflow_update_blobs" in k for k in all_keys)
        # Bare session key
        assert "sess-1" in all_keys

    @pytest.mark.asyncio
    async def test_release_preserves_sentinel_set(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release() must NOT delete the sentinel SET key itself."""
        mock_redis.smembers = AsyncMock(
            side_effect=[{"ns-1"}, {"wf-1"}]
        )
        mock_redis.delete = AsyncMock(return_value=5)

        await checkpointer.release("sess-1")

        # Check that sentinel key is not in any delete call's key list
        for call in mock_redis.delete.await_args_list:
            keys = call.args[0] if call.args else call[0][0]
            sentinel_key = "agentBuilder:session_exists:sess-1"
            assert sentinel_key not in keys

    @staticmethod
    def test_graph_store(checkpointer, mock_delegate):
        mock_delegate.graph_store.return_value = "mock_graph_store"
        result = checkpointer.graph_store()
        assert isinstance(result, NsIndexingGraphStore)
        assert getattr(result, "_saver") is mock_delegate.graph_store.return_value
        mock_delegate.graph_store.assert_called_once()


class TestUnindexedWorkflowFallback:
    """Cleanup of workflows that never entered fresh on this version."""

    @staticmethod
    def _make_session(session_id="sess-1", workflow_id="wf-1"):
        mock = MagicMock()
        mock.session_id = MagicMock(return_value=session_id)
        mock.workflow_id = MagicMock(return_value=workflow_id)
        return mock

    _TYPE_KEY = "sess-1:workflow-graph:wf-1:checkpoint_data_type"
    _VALUE_KEY = "sess-1:workflow-graph:wf-1:checkpoint_data_value"
    _SUB_KEY = "sess-1:workflow-graph:wf-1:node_1:1:checkpoint_data_type"

    @staticmethod
    def _index_srem_calls(mock_redis):
        return [
            c.args for c in mock_redis.srem.await_args_list
            if c.args[0] == "agentBuilder:graph_ns:sess-1"
        ]

    @pytest.mark.asyncio
    async def test_unmarked_workflow_falls_back_to_prefix_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """索引为空（老数据 / 老 Pod 写入）→ prefix 删除，不遗留 sub-NS checkpoint。"""
        mock_redis.delete = AsyncMock(return_value=3)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())  # 未打标记
        mock_redis.scan_iter = _scan_iter(
            [self._TYPE_KEY, self._VALUE_KEY, self._SUB_KEY]
        )
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.scan_iter.assert_called_once_with(
            match="sess-1:workflow-graph:wf-1*", count=1000
        )
        deleted = {k for c in mock_redis.delete.await_args_list for k in c.args}
        assert {self._TYPE_KEY, self._VALUE_KEY, self._SUB_KEY} <= deleted
        # 未标记：不 SREM 索引、不走 delegate 的慢路径
        assert self._index_srem_calls(mock_redis) == []
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()
        mock_delegate.post_workflow_execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_indexed_ns_without_marker_still_prefix_deletes(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """索引里有真实 NS 但无标记（老 Pod 写入 + 本版本 save 过）→ 仍走 prefix 删除。

        pregel 每次中断都会保存顶层 NS，索引里有成员不代表没有未入索引的 key。
        """
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1"})
        mock_redis.scan_iter = _scan_iter([self._TYPE_KEY, self._SUB_KEY])
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.scan_iter.assert_called_once()
        assert self._index_srem_calls(mock_redis) == []
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_marker_uses_precise_delete_and_keeps_marker(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """已标记 → 精确删除，只 SREM 真实 NS，标记成员保留。"""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_redis.scan_iter = _scan_iter([])
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.delete.assert_any_await(self._TYPE_KEY, self._VALUE_KEY)
        assert self._index_srem_calls(mock_redis) == [
            ("agentBuilder:graph_ns:sess-1", "wf-1")
        ]
        mock_redis.scan_iter.assert_not_called()
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_marker_without_saved_ns_skips_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """已标记但本次运行没有 save 过图状态（正常完成）→ 不删、不扫。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers({b"#indexed:wf-1"})
        mock_redis.scan_iter = _scan_iter([])
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.scan_iter.assert_not_called()
        assert self._index_srem_calls(mock_redis) == []
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_smembers_failure_falls_back_to_prefix_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """SMEMBERS 失败 → 视为未标记，走 prefix 删除（不能只靠索引）。"""
        mock_redis.delete = AsyncMock(return_value=1)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = AsyncMock(side_effect=Exception("Redis down"))
        mock_redis.scan_iter = _scan_iter([self._SUB_KEY])
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.scan_iter.assert_called_once()
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_release_without_session_skips_prefix_delete_when_no_top_level_key(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release_workflow（session=None）未标记且顶层 key 不存在 → 不做空扫。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())
        mock_redis.exists = AsyncMock(return_value=0)
        mock_redis.scan_iter = _scan_iter([self._SUB_KEY])

        await checkpointer.release_workflow("sess-1", "wf-1")

        mock_redis.exists.assert_awaited_once_with(self._TYPE_KEY)
        mock_redis.scan_iter.assert_not_called()
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_release_without_session_prefix_deletes_when_top_level_key_exists(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """release_workflow（session=None）未标记但顶层 key 存在 → prefix 删除。"""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())
        mock_redis.exists = AsyncMock(return_value=1)
        mock_redis.scan_iter = _scan_iter([self._TYPE_KEY, self._SUB_KEY])

        await checkpointer.release_workflow("sess-1", "wf-1")

        mock_redis.scan_iter.assert_called_once()
        deleted = {k for c in mock_redis.delete.await_args_list for k in c.args}
        assert {self._TYPE_KEY, self._SUB_KEY} <= deleted

    @pytest.mark.asyncio
    async def test_prefix_delete_failure_falls_back_to_delegate_graph_state(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """自写 prefix 删除失败 → delegate GraphStore.delete（COUNT=10 慢路径）。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())
        mock_redis.scan_iter = MagicMock(side_effect=Exception("scan failed"))
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        getattr(mock_delegate, "_graph_state").delete.assert_awaited_once_with(
            "sess-1", "wf-1"
        )
        mock_delegate.post_workflow_execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_prefix_and_delegate_graph_state_failure_falls_back_to_delegate(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """自写 prefix 删除与 delegate GraphStore 都失败 → 走 delegate 全量清理。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())
        mock_redis.scan_iter = MagicMock(side_effect=Exception("scan failed"))
        getattr(mock_delegate, "_graph_state").delete = AsyncMock(
            side_effect=Exception("prefix delete also failed")
        )
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_delegate.post_workflow_execute.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_prefix_delete_failure_without_session_only_warns(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """session=None 时 delegate 兜底不可用：只告警，不抛异常。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set())
        mock_redis.exists = AsyncMock(return_value=1)
        mock_redis.scan_iter = MagicMock(side_effect=Exception("scan failed"))
        getattr(mock_delegate, "_graph_state").delete = AsyncMock(
            side_effect=Exception("prefix delete also failed")
        )

        await checkpointer.release_workflow("sess-1", "wf-1")

        mock_delegate.post_workflow_execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_index_srem_failure_does_not_trigger_prefix_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """精确删除成功但索引 SREM 失败 → 只告警，不退回 prefix 删除。"""
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(side_effect=Exception("Redis down"))
        mock_redis.smembers = _smembers({b"wf-1", b"#indexed:wf-1"})
        mock_redis.scan_iter = _scan_iter([])
        mock_session = self._make_session()

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.delete.assert_any_await(self._TYPE_KEY, self._VALUE_KEY)
        mock_redis.scan_iter.assert_not_called()
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_workflow_id_skips_graph_delete(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """workflow_id 为空：prefix 删除会波及整个会话，直接跳过。"""
        mock_redis.delete = AsyncMock(return_value=0)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(set(), sentinel_members=())
        mock_redis.scan_iter = _scan_iter([])
        mock_session = self._make_session(workflow_id="")

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.scan_iter.assert_not_called()
        getattr(mock_delegate, "_graph_state").delete.assert_not_called()
        mock_delegate.post_workflow_execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_sub_workflow_scope_uses_main_marker(
        self, checkpointer, mock_delegate, mock_redis
    ):
        """子工作流 scope {main}|{exe}|{sub} 归属主工作流标记 → 精确删除。"""
        scope = "main-wf|exe-1|sub-wf"
        mock_redis.delete = AsyncMock(return_value=2)
        mock_redis.srem = AsyncMock(return_value=1)
        mock_redis.smembers = _smembers(
            {scope.encode(), b"#indexed:main-wf"},
            sentinel_members=(b"main-wf", scope.encode()),
        )
        mock_redis.scan_iter = _scan_iter([])
        mock_session = self._make_session(workflow_id=scope)

        await checkpointer.post_workflow_execute(mock_session, {}, None)

        mock_redis.delete.assert_any_await(
            f"sess-1:workflow-graph:{scope}:checkpoint_data_type",
            f"sess-1:workflow-graph:{scope}:checkpoint_data_value",
        )
        mock_redis.scan_iter.assert_not_called()

    @pytest.mark.asyncio
    async def test_release_fast_path_skips_marker_members(
        self, checkpointer, mock_redis
    ):
        """release() 快速路径不把 #indexed: 标记成员当成 NS 拼 key。"""
        mock_redis.smembers = AsyncMock(
            side_effect=[{b"wf-1", b"#indexed:wf-1"}, {b"wf-1"}]
        )
        mock_redis.delete = AsyncMock(return_value=5)

        await checkpointer.release("sess-1")

        all_keys = {k for c in mock_redis.delete.await_args_list for k in c.args}
        assert not any("#indexed:" in k for k in all_keys)
        assert "sess-1:workflow-graph:wf-1:checkpoint_data_type" in all_keys


class TestFreshRunCheckpointGuard:
    """NsIndexingGraphStore.get：全新进入的运行不读残留 checkpoint。"""

    @staticmethod
    def _store(mock_redis, state="state", fresh_runs=None):
        delegate_saver = MagicMock()
        delegate_saver.get = AsyncMock(return_value=state)
        store = NsIndexingGraphStore(
            delegate_saver=delegate_saver,
            redis_client=mock_redis,
            ttl_seconds=86400,
            fresh_runs=fresh_runs,
        )
        return store, delegate_saver

    @pytest.mark.asyncio
    async def test_fresh_run_drops_and_deletes_stale_checkpoint(self, mock_redis):
        """全新进入读到残留 checkpoint → 丢弃并精确删除 2 个 key。"""
        mock_redis.delete = AsyncMock(return_value=2)
        store, saver = self._store(mock_redis, fresh_runs={("sess-1", "wf-1")})

        assert await store.get("sess-1", "wf-1") is None

        saver.get.assert_awaited_once_with("sess-1", "wf-1")
        mock_redis.delete.assert_awaited_once_with(
            "sess-1:workflow-graph:wf-1:checkpoint_data_type",
            "sess-1:workflow-graph:wf-1:checkpoint_data_value",
        )

    @pytest.mark.asyncio
    async def test_resumed_run_returns_checkpoint(self, mock_redis):
        """中断恢复（不在 fresh 集合）→ 正常返回 checkpoint。"""
        mock_redis.delete = AsyncMock()
        store, _ = self._store(mock_redis, fresh_runs=set())

        assert await store.get("sess-1", "wf-1") == "state"
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_checkpoint_is_not_deleted(self, mock_redis):
        """没有 checkpoint（绝大多数情况）→ 不产生额外 Redis 调用。"""
        mock_redis.delete = AsyncMock()
        store, _ = self._store(mock_redis, state=None, fresh_runs={("sess-1", "wf-1")})

        assert await store.get("sess-1", "wf-1") is None
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "ns",
        ["wf-1:node_1:1", "wf-1|exe-1|sub-wf", "wf-1|exe-1|sub-wf:node_1:1"],
    )
    async def test_fresh_run_drops_sub_ns_and_scope_ns(self, mock_redis, ns):
        """循环子图 NS 与子工作流 scope NS 同样按主工作流判定。"""
        mock_redis.delete = AsyncMock(return_value=2)
        store, _ = self._store(mock_redis, fresh_runs={("sess-1", "wf-1")})

        assert await store.get("sess-1", ns) is None
        mock_redis.delete.assert_awaited_once_with(
            f"sess-1:workflow-graph:{ns}:checkpoint_data_type",
            f"sess-1:workflow-graph:{ns}:checkpoint_data_value",
        )

    @pytest.mark.asyncio
    async def test_other_workflow_checkpoint_is_kept(self, mock_redis):
        """同会话其他工作流的 checkpoint 不受影响。"""
        mock_redis.delete = AsyncMock()
        store, _ = self._store(mock_redis, fresh_runs={("sess-1", "wf-1")})

        assert await store.get("sess-1", "wf-2") == "state"
        mock_redis.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_stale_delete_failure_still_drops(self, mock_redis):
        """残留删除失败只告警，仍然不恢复它。"""
        mock_redis.delete = AsyncMock(side_effect=Exception("Redis down"))
        store, _ = self._store(mock_redis, fresh_runs={("sess-1", "wf-1")})

        assert await store.get("sess-1", "wf-1") is None

    @staticmethod
    @pytest.mark.asyncio
    async def test_graph_store_sees_checkpointer_fresh_runs(
        checkpointer, mock_delegate, mock_redis
    ):
        """graph_store() 与 checkpointer 共享 fresh 集合（通过读时守卫行为验证）。"""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        mock_redis.delete = AsyncMock(return_value=2)
        mock_delegate.graph_store.return_value.get = AsyncMock(return_value="state")
        mock_session = MagicMock()
        mock_session.session_id = MagicMock(return_value="sess-1")
        mock_session.workflow_id = MagicMock(return_value="wf-1")

        await checkpointer.pre_workflow_execute(mock_session, {"query": "hi"})

        assert await checkpointer.graph_store().get("sess-1", "wf-1") is None


class TestNsIndexingGraphStoreSave:
    """Tests for NsIndexingGraphStore.save recording ns to index SET."""

    @pytest.mark.asyncio
    async def test_save_records_ns_to_index_set(self, mock_delegate, mock_redis):
        """NsIndexingGraphStore.save SADDs ns to per-session index SET."""
        mock_redis.sadd = AsyncMock(return_value=1)
        mock_redis.expire = AsyncMock(return_value=True)
        delegate_saver = MagicMock()
        delegate_saver.save = AsyncMock()

        store = NsIndexingGraphStore(
            delegate_saver=delegate_saver,
            redis_client=mock_redis,
            ttl_seconds=86400,
        )
        await store.save("sess-1", "wf-1", MagicMock())

        # Delegate save called
        delegate_saver.save.assert_awaited_once()
        # SADD ns to index SET
        mock_redis.sadd.assert_awaited_once_with("agentBuilder:graph_ns:sess-1", "wf-1")
        # TTL set on index key
        mock_redis.expire.assert_awaited_once_with(
            "agentBuilder:graph_ns:sess-1", 86400
        )

    @pytest.mark.asyncio
    async def test_save_empty_ns_does_not_sadd(self, mock_delegate, mock_redis):
        """NsIndexingGraphStore.save with empty ns → no SADD."""
        mock_redis.sadd = AsyncMock()
        delegate_saver = MagicMock()
        delegate_saver.save = AsyncMock()

        store = NsIndexingGraphStore(
            delegate_saver=delegate_saver,
            redis_client=mock_redis,
            ttl_seconds=86400,
        )
        await store.save("sess-1", "", MagicMock())

        delegate_saver.save.assert_awaited_once()
        mock_redis.sadd.assert_not_called()

    @pytest.mark.asyncio
    async def test_save_sadd_failure_does_not_block_save(self, mock_delegate, mock_redis):
        """NsIndexingGraphStore.save: SADD failure does not raise."""
        mock_redis.sadd = AsyncMock(side_effect=Exception("Redis write error"))
        mock_redis.expire = AsyncMock()
        delegate_saver = MagicMock()
        delegate_saver.save = AsyncMock()

        store = NsIndexingGraphStore(
            delegate_saver=delegate_saver,
            redis_client=mock_redis,
            ttl_seconds=86400,
        )
        # Should NOT raise
        await store.save("sess-1", "wf-1", MagicMock())

        # Delegate save still called
        delegate_saver.save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_and_delete_delegate(self, mock_delegate, mock_redis):
        """NsIndexingGraphStore.get/delete delegate to wrapped saver."""
        delegate_saver = MagicMock()
        delegate_saver.get = AsyncMock(return_value="state")
        delegate_saver.delete = AsyncMock()

        store = NsIndexingGraphStore(
            delegate_saver=delegate_saver,
            redis_client=mock_redis,
            ttl_seconds=86400,
        )
        result = await store.get("sess-1", "wf-1")
        assert result == "state"
        delegate_saver.get.assert_awaited_once_with("sess-1", "wf-1")

        await store.delete("sess-1", "wf-1")
        delegate_saver.delete.assert_awaited_once_with("sess-1", "wf-1")


class TestFeatureToggle:
    @staticmethod
    def test_toggle_default_is_enabled():
        """FAST_CHECKPOINTER_ENABLED defaults to True."""
        from agent_runtime.common.config import CheckpointerSettings
        settings = CheckpointerSettings()
        assert settings.fast_checkpointer_enabled is True

    @staticmethod
    def test_toggle_can_be_disabled():
        """FAST_CHECKPOINTER_ENABLED can be set to False."""
        from agent_runtime.common.config import CheckpointerSettings
        original = os.environ.get("FAST_CHECKPOINTER_ENABLED")
        try:
            os.environ["FAST_CHECKPOINTER_ENABLED"] = "false"
            settings = CheckpointerSettings()
            assert settings.fast_checkpointer_enabled is False
        finally:
            if original is not None:
                os.environ["FAST_CHECKPOINTER_ENABLED"] = original
            else:
                os.environ.pop("FAST_CHECKPOINTER_ENABLED", None)

    @pytest.mark.asyncio
    async def test_toggle_enabled_creates_fast_checkpointer(
        self, mock_delegate, mock_redis
    ):
        """When fast_checkpointer_enabled=True, FastRedisCheckpointer wraps delegate."""
        fast = FastRedisCheckpointer(
            delegate=mock_delegate,
            redis_client=mock_redis,
            ttl_seconds=86400,
        )
        assert isinstance(fast, FastRedisCheckpointer)
        # session_exists uses sentinel SET (SCARD), not delegate
        mock_redis.scard = AsyncMock(return_value=1)
        result = await fast.session_exists("sess-1")
        assert result is True
        mock_delegate.session_exists.assert_not_called()

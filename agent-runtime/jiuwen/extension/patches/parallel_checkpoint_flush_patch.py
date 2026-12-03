# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Fix parallel-branch checkpoint deadlock on GraphInterrupt.

When a ``GraphInterrupt`` fires during a Pregel super-step that also contains
nodes from a parallel sibling lane, those sibling nodes may have completed
successfully (their messages are in ``executor.succeed_messages``). The
original ``_save_state_on_error`` stores those messages in ``pending_buffer``
without delivering them to target channels — so the channel snapshot misses
them. On checkpoint restore, the sibling lane's downstream nodes never become
ready, the barrier at the convergence/join node is never satisfied, and the
workflow ends with no output (deadlock).

Fix: Before taking the channel snapshot, deliver ``succeed_messages`` to the
channel system via ``buffer_message`` + ``flush``. This makes the snapshot
reflect the completed sibling nodes' outputs, so downstream nodes are ready
on restore.

The patch is safe for non-parallel workflows: if there is only one active node
(the one that triggered the interrupt), ``succeed_messages`` is empty and the
flush is a no-op.
"""
# pylint: disable=protected-access

from __future__ import annotations

from openjiuwen.core.common.logging import graph_logger, LogEventType
from openjiuwen.core.graph.pregel.constants import SESSION_ID, NS
from openjiuwen.core.graph.store import create_state

_PATCH_APPLIED = False

_original_save_state_on_error = None


async def _save_state_on_error_patched(self, exception: Exception):
    """Patched version that flushes succeed_messages into channels.

    When a GraphInterrupt occurs mid-step, other concurrently executing nodes
    may have already completed. Their TriggerMessages sit in
    ``executor.succeed_messages`` and are never delivered to channels (because
    the normal ``_run_step`` post-step flush is skipped on exception).

    Previously these messages were dumped into ``pending_buffer`` and expected
    to be re-buffered on restore. But restore only buffers them — delivery
    depends on a subsequent ``flush()`` call which may not happen in the right
    step (e.g. when ``pending_node`` retry takes priority and completes without
    triggering another flush of the restored buffer).

    The fix delivers them to channels *before* snapshotting, so the channel
    state is authoritative and self-contained for restore.
    """
    graph_logger.debug(
        "Failed to run graph super-step[%s], caused by save state",
        self.step,
        event_type=LogEventType.GRAPH_SUPER_STEP_ERROR,
        exception=exception,
        graph_id=self.config.get(NS),
        session_id=self.config.get(SESSION_ID),
    )
    if not self.config.get(SESSION_ID) or not self.config.get(NS) or not self.saver:
        return

    pending_node: dict = {}
    if self.executor:
        # Deliver success messages to channels before snapshotting.
        # This ensures concurrently completed nodes' outputs are captured
        # in the channel snapshot rather than being orphaned in pending_buffer.
        if self.executor.succeed_messages:
            for msg in self.executor.succeed_messages:
                self.manager.buffer_message(msg)
            try:
                self.manager.flush()
            except Exception as flush_exc:
                # If flush fails (e.g. channel not found for a message target),
                # fall back to original behavior: keep messages in pending_buffer.
                graph_logger.warning(
                    "parallel_checkpoint_flush: flush failed during "
                    "save_state_on_error, falling back to pending_buffer. "
                    "Error: %s",
                    flush_exc,
                )
                # Re-buffer messages that weren't flushed (flush clears buffer
                # on success but may have partially processed on failure)
                for msg in self.executor.succeed_messages:
                    self.manager.buffer_message(msg)
        self.executor.succeed_messages.clear()
        pending_node = self.executor.failed

    # After flush, buffer should be empty (all messages delivered to channels).
    # If flush failed, buffer contains the re-added messages (fallback).
    pending_buffer = self.manager.buffer

    error_state = create_state(
        ns=self.config[NS],
        step=self.step,
        channel_snapshot=self.manager.snapshot(),
        pending_buffer=pending_buffer,
        pending_node=pending_node,
        node_version=self.node_version,
    )
    await self.saver.save(session_id=self.config[SESSION_ID], ns=self.config[NS], state=error_state)


def apply_parallel_checkpoint_flush_patch() -> bool:
    """Monkey-patch ``PregelLoop._save_state_on_error`` for parallel checkpoint fix.

    Returns True if the patch was applied (first call), False if already applied.
    """
    global _PATCH_APPLIED
    global _original_save_state_on_error

    if _PATCH_APPLIED:
        return False

    from openjiuwen.core.graph.pregel.engine import PregelLoop

    _original_save_state_on_error = PregelLoop._save_state_on_error
    PregelLoop._save_state_on_error = _save_state_on_error_patched

    _PATCH_APPLIED = True
    graph_logger.info("parallel_checkpoint_flush_patch applied")
    return True

# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
FastRedisCheckpointer — decorator that replaces O(N) scan_iter operations
in RedisCheckpointer with O(1) alternatives.

Eliminates two full-keyspace Redis scans per workflow request:
1. session_exists() → sentinel SET SCARD (O(1))
2. post_workflow_execute() → precise key deletion (O(K) instead of scan_iter)
"""

from typing import Optional

from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.session.checkpointer import Checkpointer
from openjiuwen.core.session.checkpointer.base import (
    SESSION_NAMESPACE_AGENT,
    SESSION_NAMESPACE_AGENT_TEAM,
    SESSION_NAMESPACE_WORKFLOW,
    WORKFLOW_NAMESPACE_GRAPH,
    build_key_with_namespace,
)
from openjiuwen.core.graph.store import Store
from redis.asyncio import Redis

# Agent state key suffixes — mirrors AgentStorage / AgentGroupStorage in
# openjiuwen/extensions/checkpointer/redis/storage.py
_AGENT_STATE_BLOBS = "agent_state_blobs"
_AGENT_STATE_DUMP_TYPE = "agent_state_blobs_dump_type"
_AGENT_GROUP_STATE_BLOBS = "agent_group_state_blobs"
_AGENT_GROUP_STATE_DUMP_TYPE = "agent_group_state_blobs_dump_type"

# Workflow state key suffixes — mirrors WorkflowStorage in storage.py
_WORKFLOW_STATE_BLOBS = "workflow_state_blobs"
_WORKFLOW_STATE_BLOBS_DUMP_TYPE = "workflow_state_blobs_dump_type"
_WORKFLOW_UPDATE_BLOBS = "workflow_update_blobs"
_WORKFLOW_UPDATE_BLOBS_DUMP_TYPE = "workflow_update_blobs_dump_type"


# GraphStore key suffixes — mirrors GraphStore._DATA_TYPE / _DATA_VALUE
# in openjiuwen/extensions/checkpointer/redis/storage.py
_GRAPH_DATA_TYPE = "checkpoint_data_type"
_GRAPH_DATA_VALUE = "checkpoint_data_value"

# Sentinel SET key — one per session, members are workflow_ids with active checkpoints.
# Format: agentBuilder:session_exists:{session_id}
# Members: {workflow_id} for each workflow that has a sentinel
#
# Using a SET instead of individual string keys per workflow keeps
# session_exists() at O(1) (SCARD) and allows per-workflow add/remove
# (SADD/SREM) without scan_iter.
_SENTINEL_PREFIX = "agentBuilder:session_exists:"

# NS index SET key — one per session, members are graph namespaces (ns) that
# have been saved via GraphStore. Used to do O(K) precise key deletion in
# _clear_checkpoint_and_sentinel instead of O(N) scan_iter.
# Format: agentBuilder:graph_ns:{session_id}
# Members: {ns} for each namespace saved (main + sub-workflow NS)
_NS_INDEX_PREFIX = "agentBuilder:graph_ns:"


def _sentinel_key(session_id: str) -> str:
    return f"{_SENTINEL_PREFIX}{session_id}"


def _ns_index_key(session_id: str) -> str:
    return f"{_NS_INDEX_PREFIX}{session_id}"


class NsIndexingGraphStore(Store):
    """Wrap a GraphStore saver, recording ns to a per-session index SET on save.

    This enables _clear_checkpoint_and_sentinel to do O(K) precise key deletion
    (SMEMBERS + batch_delete) instead of O(N) delete_by_prefix scan_iter.
    """

    def __init__(
        self,
        delegate_saver: Store,
        redis_client: Redis,
        ttl_seconds: int = 86400,
    ):
        self._saver = delegate_saver
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds

    async def save(self, session_id: str, ns: str, state) -> None:
        await self._saver.save(session_id, ns, state)
        if not ns:
            return
        try:
            key = _ns_index_key(session_id)
            await self._redis.sadd(key, ns)
            await self._redis.expire(key, self._ttl_seconds)
        except Exception as e:
            workflow_logger.warning(
                f"NsIndexingGraphStore: NS index SADD failed for "
                f"session {session_id}, ns {ns}: {e}"
            )

    async def get(self, session_id: str, ns: str):
        return await self._saver.get(session_id, ns)

    async def delete(self, session_id: str, ns: Optional[str] = None) -> None:
        await self._saver.delete(session_id, ns)


class FastRedisCheckpointer(Checkpointer):
    """Decorator around RedisCheckpointer that replaces scan_iter with O(1) operations.

    Overrides:
      - session_exists: O(1) sentinel SET check (SCARD)
      - pre_workflow_execute: delegate + SADD workflow_id to sentinel SET
      - post_workflow_execute: precise GraphStore key delete + SREM from sentinel SET

    All other methods delegate to the original RedisCheckpointer unchanged.
    """

    def __init__(
        self,
        delegate: Checkpointer,
        redis_client: Redis,
        ttl_seconds: int = 86400,  # 24h — sentinel key 过期时间，兜底清理
    ):
        self._delegate = delegate
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds

    # ── Overridden methods ──────────────────────────────────────

    async def session_exists(self, session_id: str) -> bool:
        """O(1) sentinel SET check — SCARD returns member count.

        Returns False if Redis is unreachable (safe default: treat as new session).
        """
        try:
            count = await self._redis.scard(_sentinel_key(session_id))
            return count > 0
        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: sentinel SCARD failed for session "
                f"{session_id}, returning False: {e}"
            )
            return False

    async def pre_workflow_execute(self, session, inputs):
        """Delegate + SADD workflow_id to sentinel SET (idempotent).

        Sentinel is written AFTER delegate succeeds. If delegate raises (e.g.,
        CHECKPOINTER_PRE_WORKFLOW_EXECUTION_ERROR), the sentinel is NOT written,
        which is correct — the session never started, so session_exists() should
        return False.
        """
        await self._delegate.pre_workflow_execute(session, inputs)
        session_id = session.session_id()
        workflow_id = session.workflow_id()
        try:
            key = _sentinel_key(session_id)
            await self._redis.sadd(key, workflow_id)
            await self._redis.expire(key, self._ttl_seconds)
        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: sentinel SADD failed for session "
                f"{session_id}, workflow {workflow_id}: {e}"
            )

    async def post_workflow_execute(self, session, result, exception):
        """Replace GraphStore.delete() scan_iter with precise key deletion.

        On normal completion:
          1. Construct exact GraphStore keys and batch_delete them (O(2))
          2. SREM workflow_id from sentinel SET
          3. Delegate workflow_storage.clear()
        On any execution exception (WorkflowAbortException / plugin config error /
        runtime error):
          Treated as a terminal state, not an interrupt. Clear checkpoint + SREM
          sentinel so the next run with the same conversation_id starts fresh
          instead of erroneously resuming from the failed node. Exception
          propagation is NOT done here — it is handled by CompiledGraph._invoke
          (patched version), which re-raises after this method returns.
        On true interrupt (TASK_STATUS_INTERRUPT in result, exception is None):
          delegate saves checkpoint for resume.
        """
        session_id = session.session_id()
        workflow_id = session.workflow_id()

        if exception is not None:
            # 任何执行异常都视为终态，清除 checkpoint + 哨兵 SET 中的 workflow_id，
            # 避免下次同 conversationId 运行被误判为中断恢复而重跑失败节点。真正的中断
            # 由 TASK_STATUS_INTERRUPT 在 exception=None 分支处理，不受影响。
            #
            # 异常的向上传播由 CompiledGraph._invoke（patched 版本，见
            # workflow_sub_stream_patch.py）在调用本方法后自行 re-raise 负责，因此这里
            # 只需清理、无需 re-raise，也不调用 delegate.post_workflow_execute（它会在
            # 异常时保存 checkpoint 并 re-raise，正是被修复的旧行为）。
            from jiuwen.extension.workflow_node.utils import WorkflowAbortException
            if isinstance(exception, WorkflowAbortException):
                workflow_logger.info(
                    f"FastRedisCheckpointer: WorkflowAbortException detected, "
                    f"clearing checkpoint for session {session_id}, "
                    f"workflow {workflow_id}"
                )
            else:
                workflow_logger.info(
                    f"FastRedisCheckpointer: execution exception "
                    f"{type(exception).__name__} treated as terminal, clearing "
                    f"checkpoint for session {session_id}, workflow {workflow_id} "
                    f"(true interrupts go through the exception=None branch)"
                )
            await self._clear_checkpoint_and_sentinel(session_id, workflow_id, session)
            return

        from openjiuwen.core.graph.pregel import TASK_STATUS_INTERRUPT

        if result.get(TASK_STATUS_INTERRUPT) is None:
            # Normal completion — clear checkpoint
            await self._clear_checkpoint_and_sentinel(session_id, workflow_id, session)
        else:
            # Interrupt — delegate saves checkpoint
            await self._delegate.post_workflow_execute(session, result, exception)

    # ── Internal helpers ────────────────────────────────────────

    async def _clear_checkpoint_and_sentinel(
        self, session_id: str, workflow_id: str, session=None
    ):
        """Clear GraphStore keys, remove workflow_id from sentinel SET, and workflow storage.

        Used for both normal completion and WorkflowAbortException (异常结束节点),
        which should both result in a clean slate for the next run.

        session is optional — release_workflow() calls this without a session
        object; in that case delegate fallback paths are skipped (precise
        deletion failure is logged instead).

        Only removes the given workflow_id from the sentinel SET — other workflows
        in the same session (e.g., the main workflow when a sub-workflow completes)
        remain as SET members so session_exists() stays correct.
        """
        # Step 1: O(K) precise GraphStore key deletion via per-session NS index SET.
        # 维护了一个 per-session 的 NS 索引 SET（save 时 SADD 记录），
        # 清理时 SMEMBERS 拿到全部 ns → 为每个 ns 构造 2 个精确 key → batch_delete，
        # 替代原 delete_by_prefix 的 O(N) scan_iter。
        # 兜底：索引 SET 不存在或为空（老数据 / save 未命中）时，退回原 prefix 删除。
        index_key = _ns_index_key(session_id)
        ns_list = []
        try:
            ns_list = list(await self._redis.smembers(index_key))
        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: SMEMBERS ns index failed, "
                f"falling back to prefix delete: {e}"
            )

        # 过滤：只删除属于当前 workflow_id 的 NS，保持与原 prefix 删除相同的语义。
        # 原 prefix 删除 {session_id}:workflow-graph:{workflow_id}* 只匹配以 workflow_id
        # 开头的 ns（含 sub-NS 如 {main}|{exe}|{sub}）。如果不做过滤，sub-workflow 完成
        # 时会误删主工作流的 interrupt checkpoint，导致 resume 失败。
        filtered_ns = []
        for ns in ns_list:
            if isinstance(ns, bytes):
                ns = ns.decode("utf-8")
            if ns == workflow_id or ns.startswith(workflow_id):
                filtered_ns.append(ns)

        if filtered_ns:
            # 精确 key batch_delete，仅删除当前 workflow_id 范围内的 NS
            keys = []
            for ns in filtered_ns:
                keys.append(build_key_with_namespace(
                    session_id, WORKFLOW_NAMESPACE_GRAPH, ns, _GRAPH_DATA_TYPE))
                keys.append(build_key_with_namespace(
                    session_id, WORKFLOW_NAMESPACE_GRAPH, ns, _GRAPH_DATA_VALUE))
            try:
                await self._redis.delete(*keys)
                # 从 NS index SET 中删除已清理的 NS，保留其他 workflow 的 NS
                await self._redis.srem(index_key, *filtered_ns)
                workflow_logger.info(
                    f"FastRedisCheckpointer: precise delete {len(keys)} keys for "
                    f"session {session_id}, workflow {workflow_id}, "
                    f"{len(filtered_ns)} namespaces"
                )
            except Exception as e:
                workflow_logger.warning(
                    f"FastRedisCheckpointer: precise batch_delete failed, "
                    f"falling back to prefix delete: {e}"
                )
                graph_state = getattr(self._delegate, "_graph_state", None)
                if graph_state is not None:
                    try:
                        await graph_state.delete(session_id, workflow_id)
                    except Exception:
                        await self._delegate_fallback_clear(
                            session_id, workflow_id, session
                        )
                        return
                else:
                    await self._delegate_fallback_clear(
                        session_id, workflow_id, session
                    )
                    return
        else:
            probe_key = build_key_with_namespace(
                session_id, WORKFLOW_NAMESPACE_GRAPH, workflow_id, _GRAPH_DATA_TYPE)
            try:
                exists = await self._redis.exists(probe_key)
            except Exception as exc:
                workflow_logger.warning(
                    f"FastRedisCheckpointer: probe exists failed for "
                    f"session {session_id}, workflow {workflow_id}: {exc}"
                )
                exists = 1
            if not exists:
                workflow_logger.info(
                    f"FastRedisCheckpointer: no graph state keys found for "
                    f"session {session_id}, workflow {workflow_id}, "
                    f"skipping prefix delete"
                )
 
        # Step 1.5: Delete bare session key (clears comp_state with QA
        #            QUESTIONER_STATE_KEY + comp_state_updates, ensuring next
        #            round starts fresh).
        # bare session key（session_id 无 namespace）由 AsyncStateManager 管理，包含 comp_state（框架快照，含 QA 的 USER_INTERACT 拋留）和
        # comp_state_updates（update_state 追加的增量）。不清掉会导致下一轮
        # QA 的 _load_state_from_session 从 comp_state 读到旧的 USER_INTERACT，
        # 走恢复路径而非新开始路径，不生成问题文本。
        # conversationHistory 不受影响——下一轮 Start 节点从 inputs（请求传入）重建。
        # 注意：bare key 是 session 级共享的。若 session 内还有其他工作流持有
        # 中断 checkpoint（哨兵 SET 存在别的成员），不能删——否则其他中断工作流
        # 恢复时会丢失组件状态（如嵌套子工作流的中断上下文）。
        if await self._session_has_other_checkpoints(session_id, workflow_id):
            workflow_logger.info(
                f"FastRedisCheckpointer: skip bare session key delete for "
                f"session {session_id}, other workflows still hold checkpoints"
            )
        else:
            try:
                await self._redis.delete(session_id)
                workflow_logger.info(
                    f"FastRedisCheckpointer: deleted bare session key for "
                    f"session {session_id}"
                )
            except Exception as e:
                workflow_logger.warning(
                    f"FastRedisCheckpointer: bare session key delete failed: {e}"
                )

        # Remove this workflow_id from the sentinel SET (not the whole SET)
        # Redis auto-deletes the key when the last member is removed, so no
        # A standalone SREM is enough and avoids redundant SCARD/DELETE operations.
        try:
            key = _sentinel_key(session_id)
            await self._redis.srem(key, workflow_id)
        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: sentinel SREM failed for session "
                f"{session_id}, workflow {workflow_id}: {e}"
            )

        # Delegate workflow_storage.clear() (this is O(K), not scan_iter)
        # NOTE: Uses getattr to avoid protected-access lint warning.
        # The delegate (RedisCheckpointer) has a _workflow_storage attribute
        # with a clear() method. If it's not accessible or fails, fall back
        # to the full delegate post_workflow_execute (includes scan_iter).
        workflow_storage = getattr(self._delegate, "_workflow_storage", None)
        if workflow_storage is not None and hasattr(workflow_storage, "clear"):
            try:
                await workflow_storage.clear(workflow_id, session_id)
            except Exception as e:
                workflow_logger.warning(
                    f"FastRedisCheckpointer: workflow_storage.clear() failed, "
                    f"falling back to full delegate post_workflow_execute for session "
                    f"{session_id}, workflow {workflow_id}: {e}"
                )
                await self._delegate_fallback_clear(session_id, workflow_id, session)
        else:
            workflow_logger.warning(
                f"FastRedisCheckpointer: workflow_storage not accessible on delegate, "
                f"falling back to full delegate post_workflow_execute for session "
                f"{session_id}, workflow {workflow_id}"
            )
            await self._delegate_fallback_clear(session_id, workflow_id, session)

    async def _delegate_fallback_clear(self, session_id, workflow_id, session) -> None:
        """Fallback to the delegate's full clear path when precise deletion fails.

        Skipped when session is None (release_workflow path) — precise deletion
        failure is already logged by the caller.
        """
        if session is None:
            workflow_logger.warning(
                f"FastRedisCheckpointer: delegate fallback unavailable "
                f"(no session object) for session {session_id}, "
                f"workflow {workflow_id}"
            )
            return
        await self._delegate.post_workflow_execute(session, {}, None)

    async def _session_has_other_checkpoints(
        self, session_id: str, workflow_id: str
    ) -> bool:
        """Check whether other workflows in this session still hold checkpoints.

        Used to guard session-wide shared resources (e.g., the bare session
        key) from being deleted while another workflow's interrupt checkpoint
        is still alive.
        """
        try:
            members = await self._redis.smembers(_sentinel_key(session_id))
        except Exception as e:
            # 查询失败时保守视为存在其他 checkpoint，跳过 bare key 删除：
            # 误保留会在其他工作流的 checkpoint 清理时自愈（届时守卫正常执行），
            # 而误删除会丢掉同会话其他中断工作流的会话级 comp_state 上下文
            workflow_logger.warning(
                f"FastRedisCheckpointer: sentinel SMEMBERS failed for "
                f"session {session_id}, skipping bare session key delete: {e}"
            )
            return True
        for member in members:
            if isinstance(member, bytes):
                member = member.decode("utf-8")
            if member and member != workflow_id:
                return True
        return False

    async def release_workflow(self, session_id: str, workflow_id: str) -> None:
        """Release checkpoint state for a single workflow within a session.

        Unlike release(session_id) — which deletes ALL checkpoint keys of the
        session — this only clears the graph state (NS filtered by workflow_id,
        including sub-workflow scoped NS like {main}|{node}|{sub}), workflow
        state and sentinel membership belonging to workflow_id. Interrupt
        checkpoints of OTHER workflows in the same session are preserved so
        they can still be resumed.
        """
        await self._clear_checkpoint_and_sentinel(session_id, workflow_id, None)

    async def has_workflow_checkpoint(
        self, session_id: str, workflow_id: str
    ) -> bool:
        """Check if a workflow has an active checkpoint via sentinel SET.

        The sentinel SET is populated by pre_workflow_execute (SADD) and
        cleaned by _clear_checkpoint_and_sentinel (SREM). SISMEMBER provides
        an O(1) existence check.

        Returns True conservatively on query failure to avoid breaking
        legitimate recovery flows.
        """
        try:
            return bool(
                await self._redis.sismember(
                    _sentinel_key(session_id), workflow_id
                )
            )
        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: sentinel SISMEMBER failed for "
                f"session {session_id}, workflow {workflow_id}: {e}"
            )
            return True

    # ── Delegate pass-through methods ───────────────────────────

    async def pre_agent_execute(self, session, inputs):
        await self._delegate.pre_agent_execute(session, inputs)

    async def pre_agent_team_execute(self, session, inputs):
        await self._delegate.pre_agent_team_execute(session, inputs)

    async def interrupt_agent_execute(self, session):
        await self._delegate.interrupt_agent_execute(session)

    async def post_agent_execute(self, session):
        await self._delegate.post_agent_execute(session)

    async def post_agent_team_execute(self, session):
        await self._delegate.post_agent_team_execute(session)

    async def release(self, session_id: str, agent_id: Optional[str] = None):
        """Release session resources using O(K) precise key deletion.

        For agent-specific release (agent_id is not None): delegate directly
        — AgentStorage.clear only deletes 2 keys, no scan_iter.

        For full-session release (agent_id is None): collect all checkpoint
        keys via existing index SETs (SMEMBERS) and batch_delete them, instead
        of the delegate's O(N) delete_by_prefix scan_iter.

        Sentinel SET is NOT deleted — it will expire via TTL. This avoids
        accidental loss of interrupt state if release is called prematurely.
        The sentinel TTL (default 24h, configurable via
        FAST_CHECKPOINTER_SENTINEL_TTL_SECONDS) ensures eventual cleanup.

        Fallback: if any index SET read fails, falls back to the delegate's
        release (scan_iter path), ensuring correctness at the cost of speed.
        """
        if agent_id is not None:
            await self._delegate.release(session_id, agent_id)
            return

        success = await self._fast_release_session(session_id)
        if not success:
            workflow_logger.warning(
                f"FastRedisCheckpointer: fast release fell back to delegate "
                f"(scan_iter) for session {session_id}"
            )
            await self._delegate.release(session_id, agent_id)

    async def _fast_release_session(self, session_id: str) -> bool:
        """Precise O(K) deletion of all checkpoint keys for a session.

        Returns False on any failure (caller should fall back to delegate).
        Sentinel SET is left intact — relies on TTL for cleanup.
        """
        keys_to_delete: list = []

        try:
            # 1. Graph state keys: enumerate NS index SET, build 2 keys per ns
            ns_index = _ns_index_key(session_id)
            ns_members = await self._redis.smembers(ns_index)
            for ns in ns_members:
                if isinstance(ns, bytes):
                    ns = ns.decode("utf-8")
                if not ns:
                    continue
                keys_to_delete.append(
                    build_key_with_namespace(
                        session_id, WORKFLOW_NAMESPACE_GRAPH, ns,
                        _GRAPH_DATA_TYPE))
                keys_to_delete.append(
                    build_key_with_namespace(
                        session_id, WORKFLOW_NAMESPACE_GRAPH, ns,
                        _GRAPH_DATA_VALUE))

            # 2. Workflow state keys: enumerate sentinel SET members, build
            #    4 keys per workflow_id (state + dump_type + updates + dump_type)
            sentinel = _sentinel_key(session_id)
            wf_members = await self._redis.smembers(sentinel)
            for wf_id in wf_members:
                if isinstance(wf_id, bytes):
                    wf_id = wf_id.decode("utf-8")
                if not wf_id:
                    continue
                keys_to_delete.append(build_key_with_namespace(
                    session_id, SESSION_NAMESPACE_WORKFLOW, wf_id,
                    _WORKFLOW_STATE_BLOBS))
                keys_to_delete.append(build_key_with_namespace(
                    session_id, SESSION_NAMESPACE_WORKFLOW, wf_id,
                    _WORKFLOW_STATE_BLOBS_DUMP_TYPE))
                keys_to_delete.append(build_key_with_namespace(
                    session_id, SESSION_NAMESPACE_WORKFLOW, wf_id,
                    _WORKFLOW_UPDATE_BLOBS))
                keys_to_delete.append(build_key_with_namespace(
                    session_id, SESSION_NAMESPACE_WORKFLOW, wf_id,
                    _WORKFLOW_UPDATE_BLOBS_DUMP_TYPE))

            # 3. Agent state keys: agent_id is dynamic per workflow, but the
            #    sentinel SET only holds workflow_ids, not agent_ids. Since we
            #    cannot enumerate agent_ids without a separate index, we probe
            #    using the agent_id field from the session's workflow context.
            #    For now, agent/team state keys are left to the delegate's TTL.
            #    This is acceptable because:
            #    a) The delegate's delete_by_prefix would have caught them, but
            #       we're avoiding scan_iter.
            #    b) Agent state keys have their own TTL (configured in
            #       RedisCheckpointer init).
            #    c) 111121 is triggered by workflow/graph state, not agent state.
            # NOTE: If an agent_id index SET is added in the future, we can
            #       extend this section to delete agent state keys precisely.

            # 4. Bare session key (comp_state with QA QUESTIONER_STATE_KEY)
            keys_to_delete.append(session_id)

            if not keys_to_delete:
                workflow_logger.info(
                    f"FastRedisCheckpointer: no checkpoint keys found for "
                    f"session {session_id}, skipping release"
                )
                return True

            # 5. Batch delete all collected keys
            deleted = await self._redis.delete(*keys_to_delete)

            # 6. Clean up the NS index SET (now that all graph keys are gone)
            try:
                await self._redis.delete(ns_index)
            except Exception as e:
                workflow_logger.warning(
                    f"FastRedisCheckpointer: NS index SET delete failed for "
                    f"session {session_id}: {e}"
                )

            workflow_logger.info(
                f"FastRedisCheckpointer: fast release deleted {deleted} keys "
                f"for session {session_id} (sentinel SET left for TTL)"
            )
            return True

        except Exception as e:
            workflow_logger.warning(
                f"FastRedisCheckpointer: fast release failed for session "
                f"{session_id}: {e}"
            )
            return False

    def graph_store(self):
        return NsIndexingGraphStore(
            delegate_saver=self._delegate.graph_store(),
            redis_client=self._redis,
            ttl_seconds=self._ttl_seconds,
        )

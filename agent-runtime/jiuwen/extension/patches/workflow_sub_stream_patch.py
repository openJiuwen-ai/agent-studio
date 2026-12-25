# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""
Patch openjiuwen Workflow._sub_stream / _sub_invoke and CompiledGraph._invoke for nested
sub-workflow interrupts.

Root causes:
1. After child graph interrupt, _sub_stream blocks on empty sub_workflow_stream.
2. CompiledGraph._invoke runs pregel.run() but never returns its result, so checking
   result.get("__interrupt__") in _sub_stream always fails.

Applied at import time from jiuwen SubWorkflow until agent-core develop merges the fix.
"""

from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar
from typing import Any, AsyncIterator, Optional

from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.context_engine import ModelContext
from openjiuwen.core.graph.base import CONFIG_KEY, INPUTS_KEY
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.graph.pregel import TASK_STATUS_INTERRUPT
from openjiuwen.core.graph.pregel.base import Interrupt
from openjiuwen.core.graph.pregel.config import PregelConfig
from openjiuwen.core.graph.pregel.constants import MAX_RECURSIVE_LIMIT
from openjiuwen.core.common.constants.constant import INTERACTIVE_INPUT
from openjiuwen.core.session import InteractiveInput
from openjiuwen.core.session import (
    WORKFLOW_EXECUTE_TIMEOUT,
    WORKFLOW_STREAM_FRAME_TIMEOUT,
    NodeSession,
    SubWorkflowSession,
    execution_session_ctx,
)
from openjiuwen.core.session.stream import OutputSchema, StreamEmitter
from openjiuwen.core.workflow.components.base import ComponentAbility

from jiuwen.extension.patches.aggregate_upstream_resolver import (
    resolve_aggregate_upstream_node_ids_from_workflow,
)

_DEFAULT_SUB_STREAM_RECEIVE_TIMEOUT = 30
_CHECKPOINT_SCOPE_SEPARATOR = "|"

_PATCH_APPLIED = False


def _validated_scope_part(name: str, value: str) -> str:
    if not isinstance(value, str) or not value or _CHECKPOINT_SCOPE_SEPARATOR in value:
        raise ValueError(
            f"Invalid checkpoint scope {name}: expected a non-empty string "
            f"without '{_CHECKPOINT_SCOPE_SEPARATOR}'"
        )
    return value


def _checkpoint_scope_id(session) -> str:
    workflow_id = session.workflow_id()
    if not isinstance(session, SubWorkflowSession):
        return workflow_id

    main_workflow_id = session.main_workflow_id()
    executable_id = session.executable_id()
    try:
        checkpoint_scope = _CHECKPOINT_SCOPE_SEPARATOR.join(
            (
                _validated_scope_part("main_workflow_id", main_workflow_id),
                _validated_scope_part("executable_id", executable_id),
                _validated_scope_part("sub_workflow_id", workflow_id),
            )
        )
    except ValueError:
        workflow_logger.error(
            "Invalid subworkflow checkpoint scope: "
            f"session_id={session.session_id()}, "
            f"main_workflow_id={main_workflow_id}, "
            f"executable_id={executable_id}, "
            f"sub_workflow_id={workflow_id}"
        )
        raise

    workflow_logger.debug(
        "Resolved subworkflow checkpoint scope",
        extra={
            "session_id": session.session_id(),
            "workflow_id": workflow_id,
            "checkpoint_scope": checkpoint_scope,
        },
    )
    return checkpoint_scope


class _CheckpointScopedSessionView(SubWorkflowSession):
    """Type-compatible read-through view with a scoped checkpoint workflow ID.

    The native WorkflowStorage path uses ``isinstance(session, NodeSession)`` to
    retain the parent executable path for node-targeted interactive inputs. This
    view deliberately skips ``SubWorkflowSession.__init__`` and delegates every
    missing attribute to the original session, so it neither creates nor copies
    mutable session state while preserving native NodeSession type semantics.
    """

    def __init__(self, session, checkpoint_scope: str):
        self._checkpoint_session_target = session
        self._checkpoint_scope = checkpoint_scope

    def workflow_id(self) -> str:
        return self._checkpoint_scope

    def __getattr__(self, name: str):
        return getattr(self._checkpoint_session_target, name)


def _checkpoint_session(session) -> tuple[object, str]:
    checkpoint_scope = _checkpoint_scope_id(session)
    if checkpoint_scope == session.workflow_id():
        return session, checkpoint_scope
    return _CheckpointScopedSessionView(session, checkpoint_scope), checkpoint_scope


def _bounded_stream_timeout(session) -> float:
    for key in (WORKFLOW_STREAM_FRAME_TIMEOUT, WORKFLOW_EXECUTE_TIMEOUT):
        timeout = session.get_env(key) if session else None
        if timeout is not None and timeout > 0:
            return float(timeout)
    return float(_DEFAULT_SUB_STREAM_RECEIVE_TIMEOUT)


def _sub_workflow_scope_id(sub_workflow_session) -> str:
    return (
        sub_workflow_session.executable_id()
        if hasattr(sub_workflow_session, "executable_id")
        else sub_workflow_session.node_id()
    )


# Child graphs inherit the parent's absolute deadline; consumers may reserve
# a small part of the remaining budget for returning a node error.
workflow_deadline = ContextVar("workflow_deadline", default=float("inf"))


async def _patched_compiled_invoke(self, inputs, session, config=None):
    """CompiledGraph._invoke that returns pregel.run() result (upstream omits return)."""
    is_main = False
    session_id = session.session_id()
    checkpoint_session, checkpoint_scope = _checkpoint_session(session)
    checkpointer = getattr(self, "_checkpointer")

    if config is None:
        is_main = True
        config = PregelConfig(
            session_id=session_id,
            ns=checkpoint_scope,
            recursion_limit=MAX_RECURSIVE_LIMIT,
        )

    try:
        if is_main:
            await checkpointer.pre_workflow_execute(checkpoint_session, inputs)
        if isinstance(session, SubWorkflowSession):
            _prepare_sub_workflow_aggregate_io("compiled_invoke", session, inputs)
            # 子工作流恢复场景：确保 raw_inputs 写入 workflow_state，使 QA 能读到用户回复。
            # 仅在 InteractiveInput 且 raw_inputs 非空时写入（补足 is_main=False 时
            # pre_workflow_execute 不被调用的缺口）；非恢复场景的泄漏清除由 QA 节点负责。
            if isinstance(inputs, InteractiveInput) and inputs.raw_inputs is not None:
                session.state().update_and_commit_workflow_state(
                    {INTERACTIVE_INPUT: inputs.raw_inputs}
                )
        if not isinstance(inputs, InteractiveInput):
            session.state().commit_user_inputs(inputs)
        result = None
        exception = None

        # 子图继承父工作流绝对截止时间；消费者可预留少量余量用于返回节点错误。
        # 该替换可能没有静态图包装器，需在此设置并在 finally 恢复。
        # 内部 WorkflowSession 通过 config() 暴露环境，外层会话可直接提供 get_env。
        get_config = getattr(session, "config", None)
        session_config = get_config() if callable(get_config) else None
        get_env = getattr(session_config, "get_env", None) or getattr(session, "get_env", None)
        budget = get_env(WORKFLOW_EXECUTE_TIMEOUT) if get_env else None
        deadline = workflow_deadline.get()
        if isinstance(budget, (int, float)) and not isinstance(budget, bool) and budget > 0:
            deadline = min(deadline, time.monotonic() + budget - min(10, budget * 0.1))
        # This replacement can run without the static-graph wrapper. Dispatch
        # needs this session when an invoke timeout moves the node into a child task.
        token = execution_session_ctx.set_workflow_session(session)
        deadline_token = workflow_deadline.set(deadline)
        try:
            result = await self._pregel.run(config=config)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            exception = e
        finally:
            execution_session_ctx.reset_workflow_session(token)
            workflow_deadline.reset(deadline_token)

        if is_main:
            await checkpointer.post_workflow_execute(
                checkpoint_session, result, exception
            )
        elif exception is not None:
            raise exception

        if exception is not None:
            raise exception
        return result
    except asyncio.CancelledError:
        if is_main:
            await checkpointer.post_workflow_execute(
                checkpoint_session, {}, None
            )
        raise


def _interrupt_output_schema(result: Any) -> Optional[OutputSchema]:
    if not isinstance(result, dict):
        return None
    interrupt_bundle = result.get(TASK_STATUS_INTERRUPT)
    if interrupt_bundle is None:
        return None

    candidates = (
        interrupt_bundle if isinstance(interrupt_bundle, tuple) else (interrupt_bundle,)
    )
    for item in candidates:
        if isinstance(item, Interrupt):
            value = item.value
            if isinstance(value, OutputSchema):
                return value
    return None


def _clear_scoped_node_io_state(
    sub_workflow_session, scope_id: str, node_ids: tuple[str, ...]
) -> list[str]:
    """Drop io_state outputs for scoped nodes under a sub-workflow / loop-body scope."""
    io_state = getattr(sub_workflow_session.state(), "_io_state", None)
    if io_state is None or not scope_id or not node_ids:
        return []

    cleared: list[str] = []
    for node_id in node_ids:
        nested_key = f"{scope_id}.{node_id}"
        io_state.update_by_id(nested_key, {nested_key: None})
        cleared.append(node_id)
    if cleared:
        io_state.commit()
    return cleared


def _cache_aggregate_ids_on_session(sub_workflow_session, workflow_self) -> None:
    sub_workflow_session._aggregate_upstream_node_ids = (
        resolve_aggregate_upstream_node_ids_from_workflow(workflow_self)
    )


def _prepare_sub_workflow_aggregate_io(
    mode: str, sub_workflow_session, inputs: Input
) -> None:
    """Prepare aggregate io_state before a sub-workflow graph run.

    - InteractiveInput resume: clear only upstream branches not in
      ``executed_nodes``. Aggregate outputs are preserved because pregel
      skips nodes already in ``executed_nodes``; clearing them would leave
      downstream references (``${aggregate.xxx}``) reading None on resume.
    - Fresh / loop re-entry (non-InteractiveInput): clear **all** aggregate upstream
      io so first-non-null does not read a prior path/round (executed_nodes may still
      list nodes from the previous inner run).
    """
    if not isinstance(sub_workflow_session, SubWorkflowSession):
        return

    scope_id = _sub_workflow_scope_id(sub_workflow_session)
    if not scope_id:
        return

    upstream_ids = getattr(sub_workflow_session, "_aggregate_upstream_node_ids", ()) or ()

    if isinstance(inputs, InteractiveInput):
        executed_nodes = set(
            sub_workflow_session.state().get_workflow_state("executed_nodes") or []
        )
        stale_upstream = tuple(
            node_id for node_id in upstream_ids if node_id not in executed_nodes
        )
        _clear_scoped_node_io_state(sub_workflow_session, scope_id, stale_upstream)
        return

    _clear_scoped_node_io_state(sub_workflow_session, scope_id, upstream_ids)


def _reset_sub_workflow_runtime_state(self) -> None:
    internal = getattr(self, "_internal", None)
    graph = getattr(internal, "_graph", None) if internal is not None else None
    get_nodes = getattr(graph, "get_nodes", None)
    if get_nodes is None:
        return
    for vertex in get_nodes().values():
        executable = getattr(vertex, "_executable", None)
        if hasattr(executable, "_invoke_executed"):
            setattr(executable, "_invoke_executed", False)
        if hasattr(executable, "_stream_executed"):
            setattr(executable, "_stream_executed", False)
        if hasattr(executable, "_collect_executed"):
            setattr(executable, "_collect_executed", False)
        if hasattr(executable, "_transform_executed"):
            setattr(executable, "_transform_executed", False)
        reset_stream_output = getattr(executable, "_reset_stream_output", None)
        if callable(reset_stream_output):
            reset_stream_output()


def _reset_sub_workflow_component_outputs(self, sub_workflow_session, inputs: Input) -> None:
    """Clear stale outputs for nodes inside a sub-workflow before a fresh run."""
    if isinstance(inputs, InteractiveInput):
        return

    internal = getattr(self, "_internal", None)
    if internal is None:
        return
    workflow_spec = internal.config().spec
    node_ids = list((workflow_spec.comp_configs or {}).keys())
    if not node_ids:
        return

    scope_id = _sub_workflow_scope_id(sub_workflow_session)
    if not scope_id:
        return

    io_state = getattr(sub_workflow_session.state(), "_io_state", None)
    if io_state is None:
        return
    io_state.update_by_id(scope_id, {scope_id: None})
    io_state.commit()


async def _compensate_unexecuted_stream_producers(
    workflow_self, sub_workflow_session
) -> None:
    """图引擎返回后，为本轮从未产帧的流生产者补发 end_message。

    分支未走到的节点（如被 end 节点输入引用的 LLM）不执行：不产帧、不发
    END_<id>、不进 finished_stream_nodes。ActorManager.consume() 的补偿逻辑
    只覆盖 finished_stream_nodes，会跳过它，end 节点的流任务因此永远收不到
    该 producer 的收尾帧 → sub_workflow_stream 收不到 END_FRAME → 外层
    while 循环等满 stream_timeout（300s）。

    图返回后一切已定：ActorManager 每次 _create_workflow_session 重建，
    凡不在 _active_producer_ids 中的声明 producer 本轮必然不会再产帧
    （含未执行、以及执行了但零帧两种情况），补发 end_message 让已启动的
    end 节点 transform 正常结束并发出 END_FRAME（帧不丢、语义完整）。

    兜底：end 节点流任务从未启动时（无任何帧到达，后发消息会被
    StreamActor.send 丢弃），它永远不会发 END_FRAME，按期望数量直接向
    sub_workflow_stream 补齐，解除外层接收循环阻塞。
    """
    actor_mgr = sub_workflow_session.actor_manager()
    if actor_mgr is None or not getattr(actor_mgr, "_sub_graph", False):
        return

    producer_abilities = getattr(actor_mgr, "_producer_abilities", None) or {}
    active_ids = getattr(actor_mgr, "_active_producer_ids", None) or {}
    try:
        for producer_id, abilities in producer_abilities.items():
            if producer_id in active_ids:
                continue
            for ability in abilities:
                await actor_mgr.end_message(producer_id, ability)
                actor_mgr.active_produce_ability(producer_id, ability)
    except Exception as e:
        workflow_logger.warning(f"compensate unexecuted stream producers failed: {e}")

    try:
        end_comp_id = getattr(workflow_self, "_end_comp_id", None)
        end_actor = (getattr(actor_mgr, "_streams", None) or {}).get(end_comp_id)
        if end_actor is not None and getattr(end_actor, "_task", None) is None:
            sub_end_ability = (
                workflow_self._internal.config()
                .spec.comp_configs.get(end_comp_id)
                .abilities
            )
            missing = sum(
                ability in sub_end_ability
                for ability in (ComponentAbility.STREAM, ComponentAbility.TRANSFORM)
            )
            queue = actor_mgr.sub_workflow_stream()
            for _ in range(missing):
                await queue.send(StreamEmitter.END_FRAME)
    except Exception as e:
        workflow_logger.warning(f"compensate missing END_FRAMEs failed: {e}")


async def _patched_sub_stream(
    self,
    inputs: Input,
    session,
    context: ModelContext = None,
    **kwargs,
) -> AsyncIterator[Output]:
    sub_workflow_session = self._create_workflow_session(session, is_sub=True)
    _cache_aggregate_ids_on_session(sub_workflow_session, self)
    try:
        _reset_sub_workflow_runtime_state(self)
        if bool(kwargs.get("reset_sub_outputs")):
            _reset_sub_workflow_component_outputs(self, sub_workflow_session, inputs)
        _prepare_sub_workflow_aggregate_io("sub_stream", sub_workflow_session, inputs)
        compiled_graph = self._internal.compile(sub_workflow_session, context=context)
        result = await compiled_graph.invoke(
            {INPUTS_KEY: inputs, CONFIG_KEY: kwargs.get(CONFIG_KEY)},
            sub_workflow_session,
        )

        interrupt_chunk = _interrupt_output_schema(result)
        if interrupt_chunk is not None:
            yield interrupt_chunk
            return

        if self._is_streaming:
            # 图引擎已完成后，为本轮从未产帧的声明 producer 补发 end_message，
            # 避免 end 节点流任务死等（分支未走到的 LLM 被 end 输入引用）导致
            # receive 等满 stream_timeout（300s）。
            await _compensate_unexecuted_stream_producers(
                self, sub_workflow_session
            )
            stream_timeout = _bounded_stream_timeout(session)
            sub_end_ability = (
                self._internal.config()
                .spec.comp_configs.get(self._end_comp_id)
                .abilities
            )
            required_abilities = [ComponentAbility.STREAM, ComponentAbility.TRANSFORM]
            stream_ability_count = sum(
                ability in sub_end_ability for ability in required_abilities
            )
            while stream_ability_count > 0:
                try:
                    frame = (
                        await sub_workflow_session.actor_manager()
                        .sub_workflow_stream()
                        .receive(stream_timeout)
                    )
                except asyncio.TimeoutError:
                    return
                if frame is None:
                    continue
                if frame == StreamEmitter.END_FRAME:
                    stream_ability_count -= 1
                    continue
                yield frame
    finally:
        await asyncio.shield(sub_workflow_session.close())
        await asyncio.shield(self._internal.reset())


async def _patched_sub_invoke(
    self,
    inputs: Input,
    session,
    context: ModelContext = None,
    **kwargs,
) -> Output:
    sub_workflow_session = self._create_workflow_session(session, is_sub=True)
    _cache_aggregate_ids_on_session(sub_workflow_session, self)

    try:
        _reset_sub_workflow_runtime_state(self)
        if bool(kwargs.get("reset_sub_outputs")):
            _reset_sub_workflow_component_outputs(self, sub_workflow_session, inputs)
        _prepare_sub_workflow_aggregate_io("sub_invoke", sub_workflow_session, inputs)
        compiled_graph = self._internal.compile(sub_workflow_session, context)
        result = await compiled_graph.invoke(
            {INPUTS_KEY: inputs, CONFIG_KEY: kwargs.get(CONFIG_KEY)},
            sub_workflow_session,
        )

        interrupt_chunk = _interrupt_output_schema(result)
        if interrupt_chunk is not None:
            return {"stream": [interrupt_chunk]}

        if self._is_streaming:
            messages = []
            sub_end_ability = (
                self._internal.config()
                .spec.comp_configs.get(self._end_comp_id)
                .abilities
            )
            required_abilities = [ComponentAbility.STREAM, ComponentAbility.TRANSFORM]
            stream_ability_count = sum(
                ability in sub_end_ability for ability in required_abilities
            )
            # 图引擎已完成后，ActorManager.consume() 只为 finished_stream_nodes
            # 中的 producer 补发 end_message。未执行的 producer（如不可达分支上的
            # LLM 节点）不在 finished_stream_nodes 中，被跳过 → end 节点的 stream
            # actor 永远等该 producer 的 END_FRAME → sub_workflow_stream 收不到
            # END_FRAME → while 循环死锁。
            # 修复：为本轮从未产帧的声明 producer 补发 end_message，让 end 节点
            # 正常跑完 transform 并发出 END_FRAME（帧不丢）；其流任务从未启动时
            # 直接补齐缺失的 END_FRAME。不再 shutdown+close 强关队列（会丢帧）。
            _actor_mgr = sub_workflow_session.actor_manager()
            await _compensate_unexecuted_stream_producers(
                self, sub_workflow_session
            )
            stream_timeout = _bounded_stream_timeout(session)
            while stream_ability_count > 0:
                try:
                    frame = (
                        await _actor_mgr.sub_workflow_stream()
                        .receive(stream_timeout)
                    )
                except (asyncio.TimeoutError, RuntimeError):
                    break
                if frame is None:
                    continue
                if frame == StreamEmitter.END_FRAME:
                    stream_ability_count -= 1
                    continue
                messages.append(frame)
            if messages:
                return dict(stream=messages)

        node_session = NodeSession(sub_workflow_session, self._end_comp_id)
        output_key = self._end_comp_id
        fallback_outputs = node_session.state().get_outputs(output_key)
        return fallback_outputs
    finally:
        await asyncio.shield(sub_workflow_session.close())
        await asyncio.shield(self._internal.reset())


def _find_conversation_history_in_state(state_root):
    """递归扫 io_state 树找 conversationHistory（list 类型，含 role/content 的 dict）。"""
    if isinstance(state_root, dict):
        for key, value in state_root.items():
            if key == "conversationHistory" and isinstance(value, list) and value:
                return value
            if isinstance(value, dict):
                found = _find_conversation_history_in_state(value)
                if found:
                    return found
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        found = _find_conversation_history_in_state(item)
                        if found:
                            return found
    return None


def apply_workflow_sub_stream_patch() -> bool:
    """Monkey-patch Workflow sub-stream helpers and CompiledGraph._invoke once per process."""
    global _PATCH_APPLIED
    if _PATCH_APPLIED:
        return False

    from openjiuwen.core.graph.graph import CompiledGraph
    from openjiuwen.core.workflow.workflow import Workflow

    CompiledGraph._invoke = _patched_compiled_invoke
    Workflow._sub_stream = _patched_sub_stream
    Workflow._sub_invoke = _patched_sub_invoke

    # 修复：loop body 里 QA 拿不到对话历史导致 LLM 提取不到字段。
    # 不通过 LoopComponent.invoke 传 context（会跟同事的并行数据隔离 fix 冲突），
    # 改为 patch QuestionerDirectReplyHandler._get_latest_chat_history，让 QA 在
    # context=None 时从 session 的 io_state 读 conversationHistory（Start 节点写入的）。
    # pylint: disable=protected-access
    try:
        from agent_runtime.extension.workflow_node.questioner import QuestionerDirectReplyHandler
        from agent_runtime.common.session_state_access import get_state_info
        from openjiuwen.core.foundation.llm import UserMessage, AssistantMessage

        async def _patched_get_chat_history(self, context):
            result = list()
            if self._config.with_chat_history and context is not None:
                dialogue_round = (
                    self._config.chat_history_max_rounds
                    if self._config.chat_history_max_rounds > 0
                    else None
                )
                context_window = await context.get_context_window(
                    dialogue_round=dialogue_round
                )
                if context_window is not None:
                    result = context_window.get_messages()

            # context=None 或读不到时，沿 session 父链找 conversationHistory
            # 仅在 with_chat_history=True 时触发——with_chat_history=False 的 QA
            # 故意不要历史，不应注入 session 里的 conversationHistory
            # Start 节点的输出里 conversationHistory 路径不固定——
            # 可能在 io_state.global_variables.sys.conversationHistory（首次执行）
            # 或 io_state.<node_id>.systemFields.sys.conversationHistory（Vertex 输出）
            # 递归扫整棵 io_state 树找 conversationHistory 最可靠
            need_fallback = not result or (
                result and result[-1].role in ["assistant"]
            )
            if self._config.with_chat_history and need_fallback:
                try:
                    session = self._session
                    inner = getattr(session, "_inner", session)
                    conv_history = None
                    while inner is not None:
                        try:
                            io_state = get_state_info(inner, "io_state") or {}
                            conv_history = _find_conversation_history_in_state(io_state)
                            if conv_history:
                                break
                        except Exception as e:
                            workflow_logger.warning(
                                f"Failed to read io_state from session: {e}"
                            )
                        inner = inner.parent() if hasattr(inner, "parent") else None

                    if conv_history:
                        result = []
                        for msg in conv_history:
                            role = msg.get("role", "user")
                            content = msg.get("content", "")
                            if role == "user":
                                result.append(UserMessage(role="user", content=content))
                            else:
                                result.append(AssistantMessage(role="assistant", content=content))
                except Exception as e:
                    workflow_logger.warning(
                        f"Failed to search conversation history from session chain: {e}"
                    )

            # 兜底：当前用户输入
            if not result or result[-1].role in ["assistant"]:
                content = self._query
                if isinstance(content, dict):
                    content = [content]
                result.append(UserMessage(role="user", content=content))
            return result

        QuestionerDirectReplyHandler._get_latest_chat_history = _patched_get_chat_history
    except Exception as e:
        workflow_logger.warning(f"Failed to patch QuestionerDirectReplyHandler._get_latest_chat_history: {e}")

    _PATCH_APPLIED = True
    return True

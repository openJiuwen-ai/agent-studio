"""WorkflowRunner — 编排存储读取 + ir_runner 执行工作流."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import uuid
from contextlib import contextmanager
from enum import Enum
from typing import AsyncGenerator

import anyio

from agent_runtime.common.ir_exceptions import IRBuildException
from agent_runtime.common.ir_interfaces import ModelConfigProvider
from agent_runtime.common.model_providers import (
    EnvVarModelConfigProvider,
    IRModelConfigProvider,
)
from redis_spi import accessor
from redis_spi.types import Duration
from agent_runtime.runner.context import create_conversation_context
from agent_runtime.runner.memory_extraction_context import MemoryExtractionContext
from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from agent_runtime.schemas.orchestration_mgr import (
    ComponentDebugRequest,
    ConversationHistoryMessage,
    ExecutionRequest,
)
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.serve.controllers.execution.open_utils import async_ir_load
from jiuwen.serve.controllers.execution.workflow_instance_cache import (
    aget_or_create_workflow_instance,
)
from jiuwen.common.exception.base import JiuWenBaseException
from jiuwen.extension.workflow_node.start import Start
from jiuwen.extension.workflow_node.utils import WorkflowAbortException
from openjiuwen.core.common.exception.errors import ExecutionError, Termination, BaseError
from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.common.logging import performance_logger
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerFactory
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.stream import BaseStreamMode
from agent_runtime.common.trace_compat import create_workflow_session_with_trace
from agent_runtime.error_contract.factory import is_plugin_response_format_error

try:
    from opentelemetry import context as otel_context
    from opentelemetry import trace as otel_trace
    from agent_runtime.observability.otel_trace_context import (
        record_effective_trace_id_hex,
        reset_request_derived_trace_id,
        set_request_derived_trace_id,
    )
    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False


def _to_otel_trace_id(trace_id_str: str) -> int:
    """Convert a string to a valid OTel 128-bit trace_id.

    OTel trace_id must be 32 hex chars (128-bit). If the input is already
    32 hex, use it directly; otherwise hash with md5 to get 32 hex chars.
    """
    _HEX_CHARS = set("0123456789abcdefABCDEF")
    if len(trace_id_str) == 32 and all(ch in _HEX_CHARS for ch in trace_id_str):
        val = int(trace_id_str, 16)
        if val != 0:
            return val
    return int(hashlib.md5(trace_id_str.encode()).hexdigest(), 16)


@contextmanager
def _resume_trace_scope(trace_id: int | None):
    """Override only the ID for new roots; leave the active OTel span alone."""
    if trace_id is None:
        yield
        return
    token = set_request_derived_trace_id(trace_id)
    try:
        yield
    finally:
        reset_request_derived_trace_id(token)


class _ResumeTraceStream:
    """Drive a QA stream without holding the Studio trace token between pulls."""

    def __init__(self, iterator, trace_id: int):
        self._iterator = iterator
        self._trace_id = trace_id
        self._restore_ambient = None
        self._workflow_ambient = None

    @contextmanager
    def _trace_scope(self):
        with _resume_trace_scope(self._trace_id):
            if self._restore_ambient is None:
                self._restore_ambient = not otel_trace.get_current_span().get_span_context().is_valid
                if self._restore_ambient:
                    self._workflow_ambient = otel_context.get_current()
            if not self._restore_ambient:
                yield
                return

            # Keep the Core span visible across pulls without leaving it in the caller
            # (e.g. run_blocking) or reusing a token from another task's Context.
            token = otel_context.attach(self._workflow_ambient)
            try:
                yield
            finally:
                self._workflow_ambient = otel_context.get_current()
                otel_context.detach(token)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._iterator is None:
            raise StopAsyncIteration
        try:
            with self._trace_scope():
                return await anext(self._iterator)
        except StopAsyncIteration:
            self._iterator = None
            self._workflow_ambient = None
            raise

    async def aclose(self):
        close = getattr(self._iterator, "aclose", None)
        self._iterator = None
        try:
            if close is not None:
                # Keep closing in the current task, even after AnyIO cancellation.
                with anyio.CancelScope(shield=True), self._trace_scope():
                    try:
                        await close()
                    except asyncio.CancelledError:
                        # A cancelled Future inside aclose() is a cleanup failure, not
                        # necessarily cancellation of the request task driving the flow.
                        task = asyncio.current_task()
                        if task is None or task.cancelling():
                            raise
                        workflow_logger.warning("Failed to close the QA resume workflow stream", exc_info=True)
                    except Exception:
                        workflow_logger.warning("Failed to close the QA resume workflow stream", exc_info=True)
        finally:
            self._workflow_ambient = None


from agent_runtime.common.logging_context import apply_template_masking_patch

apply_template_masking_patch()

GENERAL_ERROR = 101040


class ExecutionIdStore:
    """execution_id 的 Redis 存储管理，用于工作流中断恢复时保持 execution_id 一致"""

    KEY_PREFIX = "agentBuilder:execution_id"
    DEFAULT_TTL = 86400  # 24小时

    @classmethod
    def _build_key(cls, workflow_id: str, session_id: str) -> str:
        """构建 Redis key: workflow_id + session_id"""
        return f"{cls.KEY_PREFIX}:{workflow_id}:{session_id}"

    @classmethod
    async def save(
        cls, workflow_id: str, session_id: str, exec_id: str, ttl: int = None
    ) -> bool:
        """保存 execution_id 到 Redis

        Args:
            workflow_id: 工作流 ID
            session_id: 会话 ID
            exec_id: execution_id
            ttl: 过期时间（秒），默认 24 小时

        Returns:
            bool: 是否保存成功
        """
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            expire = ttl if ttl is not None else cls.DEFAULT_TTL
            await redis_client.set(key, exec_id, duration=Duration.seconds(expire))
            workflow_logger.debug("Saved execution_id: key={}, exec_id={}", key, exec_id)
            return True
        except Exception as e:
            workflow_logger.warning("Failed to save execution_id to Redis: {}", e)
            return False

    @classmethod
    async def get(cls, workflow_id: str, session_id: str) -> str | None:
        """从 Redis 获取之前保存的 execution_id

        Args:
            workflow_id: 工作流 ID
            session_id: 会话 ID

        Returns:
            str | None: 保存的 execution_id，不存在或失败时返回 None
        """
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            result = await redis_client.get(key)
            if result is not None:
                exec_id = (
                    result.decode("utf-8") if isinstance(result, bytes) else str(result)
                )
                workflow_logger.debug("Retrieved execution_id: key={}, exec_id={}", key, exec_id)
                return exec_id
            return None
        except Exception as e:
            workflow_logger.warning("Failed to get execution_id from Redis: {}", e)
            return None

    @classmethod
    async def delete(cls, workflow_id: str, session_id: str) -> bool:
        """删除 Redis 中保存的 execution_id

        Args:
            workflow_id: 工作流 ID
            session_id: 会话 ID

        Returns:
            bool: 是否删除成功
        """
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            await redis_client.delete(key)
            workflow_logger.debug("Deleted execution_id: key={}", key)
            return True
        except Exception as e:
            workflow_logger.warning("Failed to delete execution_id from Redis: {}", e)
            return False




class TraceIdStore:
    """trace_id 的 Redis 存储管理，用于工作流中断恢复时保持 trace_id 一致

    与 ExecutionIdStore 配合使用：工作流因 QA 节点中断时，保存当次的
    trace_id；恢复执行时复用同一个 trace_id，使 OTel span 继续挂在同
    一条 trace 上，从而保持 openjiuwen.trace.id 与 OTel trace_id 一致。
    """

    KEY_PREFIX = "agentBuilder:trace_id"
    DEFAULT_TTL = 86400  # 24 hours

    @classmethod
    def _build_key(cls, workflow_id: str, session_id: str) -> str:
        return f"{cls.KEY_PREFIX}:{workflow_id}:{session_id}"

    @classmethod
    async def save(
        cls, workflow_id: str, session_id: str, trace_id: str, ttl: int = None
    ) -> bool:
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            expire = ttl if ttl is not None else cls.DEFAULT_TTL
            await redis_client.set(key, trace_id, duration=Duration.seconds(expire))
            workflow_logger.debug("Saved trace_id: key={}, trace_id={}", key, trace_id)
            return True
        except Exception as e:
            workflow_logger.warning("Failed to save trace_id to Redis: {}", e)
            return False

    @classmethod
    async def get(cls, workflow_id: str, session_id: str) -> str | None:
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            trace_id = await redis_client.get(key)
            if trace_id:
                # Redis client uses decode_responses=False, so get() returns bytes.
                if isinstance(trace_id, bytes):
                    trace_id = trace_id.decode("utf-8")
                workflow_logger.debug("Got saved trace_id: key={}, trace_id={}", key, trace_id)
                return trace_id
            return None
        except Exception as e:
            workflow_logger.warning("Failed to get trace_id from Redis: {}", e)
            return None

    @classmethod
    async def delete(cls, workflow_id: str, session_id: str) -> bool:
        try:
            redis_client = accessor.get_redis()
            key = cls._build_key(workflow_id, session_id)
            await redis_client.delete(key)
            workflow_logger.debug("Deleted trace_id: key={}", key)
            return True
        except Exception as e:
            workflow_logger.warning("Failed to delete trace_id from Redis: {}", e)
            return False

class ModelConfigStrategy(Enum):
    """模型配置来源策略"""

    ENV = "env"
    IR = "ir"
    OBS = "obs"


class WorkflowRunner:
    """编排对象存储 + ir_runner 执行 IR 工作流的 Runner"""

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
        model_strategy: ModelConfigStrategy = ModelConfigStrategy.IR,
    ):
        self._api_key = api_key or os.environ.get("API_KEY", "")
        if not self._api_key:
            workflow_logger.warning(
                "API_KEY is not configured; workflow execution will fail"
            )
        _default_api_base = "https://" + "api." + "deepseek.com"
        self._api_base = api_base or os.environ.get("API_BASE", _default_api_base)
        self._model_strategy = model_strategy
        workflow_logger.info("WorkflowRunner: model_config_strategy=%s", model_strategy.value)
        self._ir_converter = IRConverter()

        # 将策略感知的 ModelConfigProvider 工厂注入 IRConverter，
        # 使 IRConverter 内部的 _register_agent_core_llm_model 使用正确的 Provider
        from jiuwen.serve.controllers.execution.ir_converter import set_model_config_provider_factory
        set_model_config_provider_factory(self._create_model_provider)

    def _create_model_provider(self) -> ModelConfigProvider:
        match self._model_strategy:
            case ModelConfigStrategy.ENV:
                return EnvVarModelConfigProvider()
            case ModelConfigStrategy.IR:
                return IRModelConfigProvider()
            case ModelConfigStrategy.OBS:
                from agent_runtime.common.model_providers import OBSModelConfigProvider
                return OBSModelConfigProvider()

    async def _is_session_interrupted(self, session_id: str) -> bool:
        """检查指定 session 是否存在已保存的 checkpoint（即处于中断状态）"""
        checkpointer = CheckpointerFactory.get_checkpointer()
        return await checkpointer.session_exists(session_id)

    async def _is_session_cancelled(self, conversation_id: str) -> bool:
        """查询协作式取消标记（终止接口置位；键名与 serve/execution_registry.py 保持一致）

        直读 Redis，不 import serve 层（依赖方向：runner 不依赖 serve）。
        Redis 客户端 decode_responses=False，值为 bytes，按 bytes 语义比较。
        """
        value = await accessor.get_redis().get(f"cancel:{conversation_id}")
        if isinstance(value, bytes):
            return value == b"true"
        return value == "true"

    async def _clear_session_cancelled(self, conversation_id: str) -> None:
        """清除协作式取消标记（检测到取消后调用，键名与 serve/execution_registry.py 保持一致）"""
        await accessor.get_redis().delete(f"cancel:{conversation_id}")

    async def run_streaming(
        self,
        req: ExecutionRequest,
        execution_id: str | None = None,
        env_scope: dict | None = None,
    ) -> AsyncGenerator[dict, None]:
        """执行 IR 工作流并流式返回 OutputSchema

        Args:
            req: 执行请求
            execution_id: 请求级执行 ID，用于 SSE 事件追踪；若未提供则使用 conversation_id
        """
        perf_start = time.perf_counter()

        # 1. 确定 session_id 和 execution_id
        session_id = req.conversation_id
        exec_id = execution_id or session_id

        # 2. 从存储读取 IR
        ir_path = req.ir_path
        try:
            ir_json = await async_ir_load(ir_path)
        except Exception as e:
            workflow_logger.error(
                f"Failed to load IR from {ir_path}: {e}", exc_info=True
            )
            error_code = _resolve_error_code_from_exception(e)
            if error_code == -1:
                error_code = GENERAL_ERROR
                raw_msg = "Failed to load workflow configuration"
            else:
                raw_msg = getattr(e, "message", None) or "Failed to load workflow configuration"
            yield {
                "event": "error",
                "data": {
                    "code": error_code,
                    "message": _format_error_message(error_code, raw_msg),
                },
                "executionId": exec_id,
                "index": 0,
                "createdTime": int(time.time() * 1000),
            }
            return

        # 3. 构建工作流（纯 dict → workflow，无存储）, 构建node_id与node_name映射
        t_node_map = time.perf_counter()
        node_defs = await IRConverter.extract_node_defs(ir_json)
        performance_logger.info(
            f"node_id_mapping|{round((time.perf_counter() - t_node_map) * 1000)}"
        )

        t_convert_start = time.perf_counter()
        try:
            # 显式传 cust_headers/project_id 到 workflow 构建链
            from agent_runtime.context.request_context import _request_ctx
            _ctx = _request_ctx.get()
            _cust_headers = _ctx.customer_headers if _ctx else {}
            _project_id = _ctx.project_id if _ctx else ""
            workflow = await aget_or_create_workflow_instance(
                ir_path,
                ir_json,
                build=self._ir_converter.async_ir_to_workflow,
                build_kwargs={
                    "cust_headers": _cust_headers,
                    "project_id": _project_id,
                },
            )
            performance_logger.info(
                f"ir_convert|{round((time.perf_counter() - t_convert_start) * 1000)}"
            )
        except IRBuildException as e:
            workflow_logger.error(f"Failed to build workflow: {e}", exc_info=True)
            yield {
                "event": "error",
                "data": {"response": "Failed to build workflow"},
                "executionId": exec_id,
                "index": 0,
                "createdTime": int(time.time() * 1000),
            }
            return

        # 3. 创建对话上下文
        t_context = time.perf_counter()
        # 追加当轮 query 到历史末尾：试运行 resume 时 conversation_history(body.messages)
        # 末条是上轮 assistant 问话，当轮用户输入在 req.resume_input/req.query 而非 history →
        # 提问器 _get_latest_chat_history 读 context 末条是 assistant，回退 self._query（首轮输入）
        # → trace 三轮都写首轮内容、字段提取取错轮。与 workflow_instance_layer.astream
        # 的 _current_query 追加对齐（controller 路径），此处覆盖试运行(workflow-self)路径。
        # 用 req.resume_input or req.query，与 app_run.py 构建 resume 输入一致
        # （resume 请求可能把当轮输入放 resumeInput 而 query 为空/旧值）。
        _history = list(req.params.conversation_history or [])
        # 用 is not None 区分"未提供"(None→回退 query) vs "空字符串"(""→不追加)，
        # 避免 resumeInput="" 时 or 回退到旧 query。
        _cur_query = req.resume_input if req.resume_input is not None else (req.query or "")
        if _cur_query:
            _last = _history[-1] if _history else None
            _last_role = getattr(_last, "role", None)
            _last_content = getattr(_last, "content", None)
            if not (_last_role == "user" and _last_content == _cur_query):
                _history.append(ConversationHistoryMessage(role="user", content=str(_cur_query)))
        context = create_conversation_context(
            context_id=req.ir_path,
            session_id=req.conversation_id,
            history=_history,
        )
        performance_logger.info(
            f"context_creation|{round((time.perf_counter() - t_context) * 1000)}"
        )

        # 4. 检查会话是否处于中断状态，构建 inputs
        t_checkpoint = time.perf_counter()
        is_interrupted = await self._is_session_interrupted(session_id)
        # 取消标记检测（终止接口）：中断节点挂起期间被取消 → 不恢复中断态，
        # 从入口重新执行（同会话 ID 再次输入从智能体入口重跑，US3）。
        # 顺序约定：先清 checkpoint、成功后才清取消标记——清理失败时保留标记，
        # 本次入口重跑撞 CHECKPOINTER_PRE_WORKFLOW_EXECUTION_ERROR 显性报错且下次
        # 重发仍走入口重跑（取消意图不丢失），而非标记已丢、静默恢复旧中断态
        if is_interrupted and await self._is_session_cancelled(session_id):
            is_interrupted = False
            checkpoint_cleared = False
            # 丢弃中断态 checkpoint：从入口重跑=旧状态作废；否则 pre_workflow_execute
            # 撞 workflow-state-exists 错误（CHECKPOINTER_PRE_WORKFLOW_EXECUTION_ERROR）
            try:
                checkpointer = CheckpointerFactory.get_checkpointer()
                clear_checkpoint = getattr(
                    checkpointer, "_clear_checkpoint_and_sentinel", None
                )
                if clear_checkpoint:
                    await clear_checkpoint(
                        # session 此时尚未创建（0996eb84 merge 后创建点后移到本块
                        # 之后的 try/finally 内），传 None：FastRedisCheckpointer
                        # 精确删除主路径（ns 索引 SMEMBERS + batch_delete + SREM）
                        # 不依赖 session，仅精确删除失败时的 delegate 兜底降级为
                        # 告警（同 release_workflow 传 None 先例）
                        session_id, ir_json.get("workflowId", ""), None
                    )
                    checkpoint_cleared = True
                else:
                    # 非 fast checkpointer（如 FAST_CHECKPOINTER_ENABLED=false 时的底层
                    # 实现）无该清理方法：保留取消标记，入口重跑将撞显性报错。可开
                    # _force_del_workflow_state 开关让 pre_workflow_execute 删旧 state
                    # 继续执行（openjiuwen persistence 层支持），恢复 US3 语义
                    workflow_logger.warning(
                        "Checkpointer lacks _clear_checkpoint_and_sentinel (non-fast "
                        "checkpointer?): restart-from-entry will hit "
                        "CHECKPOINTER_PRE_WORKFLOW_EXECUTION_ERROR unless "
                        "_force_del_workflow_state is enabled, conv=%s",
                        session_id,
                    )
            except Exception as clear_err:
                workflow_logger.warning(
                    "Failed to clear interrupted checkpoint after cancel "
                    "(cancel flag kept for retry): conv=%s, %s",
                    session_id,
                    clear_err,
                )
            if checkpoint_cleared:
                await self._clear_session_cancelled(session_id)
                workflow_logger.info(
                    "Session cancelled before resume: conv=%s, restart from entry",
                    session_id,
                )
            else:
                workflow_logger.warning(
                    "Cancel flag kept: checkpoint not cleared, restart-from-entry "
                    "will fail loudly and retry stays on restart path, conv=%s",
                    session_id,
                )
        elif not is_interrupted:
            # 全新执行（非恢复）开始即清残留取消标记：上次取消遗留的 true 若不清，
            # 本执行一旦进入中断节点挂起，下次 resume 会被误判为已取消、误清本执行
            # 的合法 checkpoint（检视意见②）。DEL 不存在键为 no-op；US3 的恢复分支
            # （is_interrupted=true）不受影响。防御性清理：失败不阻断执行主流程
            # （残留标记经 TTL 过期兜底）。旧 suspend 快照的清理在 stream_response
            # 的 register 之前执行（此处已晚于 register 重写，不能再清）
            try:
                await self._clear_session_cancelled(session_id)
            except Exception as stale_clear_err:  # noqa: BLE001
                workflow_logger.warning(
                    "Failed to clear stale cancel flag on new execution: conv=%s, %s",
                    session_id,
                    stale_clear_err,
                )
        performance_logger.info(
            f"checkpoint_check|{round((time.perf_counter() - t_checkpoint) * 1000)}"
        )

        workflow_id = ir_json.get("workflowId", "")

        # 5. 创建 session，中断恢复时复用上一轮的 trace_id
        t_session = time.perf_counter()
        resume_trace_id = None
        resume_stream = None
        try:
            # 恢复段 exec_id：建 session 前读取一次，inputs 构建时复用
            saved_exec_id = None
            if is_interrupted:
                # QA resume: reuse the trace_id from the first execution of this
                # round so the OTel handler keeps the cached root context.
                saved_trace_id = await TraceIdStore.get(workflow_id, session_id)
                # 恢复段复用首段的 exec_id，保证同一次执行的 execution_id 一致
                t_redis_get = time.perf_counter()
                saved_exec_id = await ExecutionIdStore.get(workflow_id, session_id)
                performance_logger.info(
                    f"redis_get_exec_id|{round((time.perf_counter() - t_redis_get) * 1000)}"
                )
                if saved_trace_id:
                    if _HAS_OTEL:
                        resume_trace_id = _to_otel_trace_id(saved_trace_id)
                        # Prefetch reaches here before returning the response headers.
                        record_effective_trace_id_hex(format(resume_trace_id, "032x"))
                    with _resume_trace_scope(resume_trace_id):
                        session = create_workflow_session_with_trace(
                            session_id=session_id, trace_id=saved_trace_id,
                            execution_id=saved_exec_id or exec_id,
                            **(env_scope or {}),
                        )
                else:
                    session = create_workflow_session_with_trace(
                        session_id=session_id, execution_id=saved_exec_id or exec_id,
                        **(env_scope or {}))
            else:
                session = create_workflow_session_with_trace(
                    session_id=session_id, execution_id=exec_id, **(env_scope or {}))
            performance_logger.info(
                f"session_creation|{round((time.perf_counter() - t_session) * 1000)}"
            )

            t_inputs_build = time.perf_counter()
            if is_interrupted:
                # 恢复执行：使用 InteractiveInput(raw_inputs) 恢复 checkpoint
                # exec_id 已在上方建 session 前读取一次，这里直接复用
                if saved_exec_id:
                    exec_id = saved_exec_id
                # resume_input 为本次恢复的用户输入
                resume_input = req.resume_input or req.query
                inputs = InteractiveInput(raw_inputs=resume_input)
                is_resuming = True
            else:
                # 首次执行：使用普通 query 输入
                start_field_defaults = self._extract_start_user_field_defaults(ir_json)
                inputs = {
                    "query": req.query or "",
                    **self._build_global_state_params(
                        req.params.model_dump(),
                        node_defs,
                        start_field_defaults=start_field_defaults,
                    ),
                }
                # 保存 exec_id 和 trace_id 到 Redis，以便中断恢复时使用
                t_redis_save = time.perf_counter()
                await ExecutionIdStore.save(workflow_id, session_id, exec_id)
                # Save the current trace_id so QA resume reuses the same OTel trace
                current_trace_id = session.get_trace_id() if hasattr(session, "get_trace_id") else None
                if current_trace_id:
                    await TraceIdStore.save(workflow_id, session_id, current_trace_id)
                performance_logger.info(
                    f"redis_save_exec_id|{round((time.perf_counter() - t_redis_save) * 1000)}"
                )
                is_resuming = False
            performance_logger.info(
                f"inputs_build|{round((time.perf_counter() - t_inputs_build) * 1000)}"
            )

            # 5.1 记忆检索：在工作流执行前检索相关记忆
            if not is_resuming:
                enable_memory_retrieve = inputs.get("enable_memory_retrieve", False)
                # Prefer memory_repo_id from inputs (multi-agent injects its own
                # repo id so sub-workflows use the multi-agent's memory repo),
                # fall back to IR's configs.memory.memory_repo_id.
                memory_config = (ir_json.get("configs") or {}).get("memory") or {}
                memory_repo_id = inputs.get("memory_repo_id", "") or memory_config.get("memory_repo_id", "")
                if enable_memory_retrieve and req.user_id and memory_repo_id:
                    memory_message = await self._retrieve_memory(
                        user_id=req.user_id,
                        scope_id=memory_repo_id,
                        query=req.query or "",
                        memory_config=memory_config,
                    )
                    if memory_message is not None:
                        inputs["memory_message"] = getattr(
                            memory_message, "content", memory_message
                        )

            performance_logger.info(
                f"pre_exec_total|{round((time.perf_counter() - perf_start) * 1000)}"
            )

            # 6. 发送工作流开始帧（首次执行时）
            yield {
                "event": "start",
                "data": {},
                "index": 0,
                "executionId": exec_id,
                "createdTime": int(time.time() * 1000),
            }

            wf_start_time = int(time.time() * 1000)
            if not is_resuming:
                yield {
                    "event": "workflow_start",
                    "data": {
                        "workflow_id": workflow_id,
                        "workflow_name": ir_json.get("workflowName", ""),
                    },
                    "index": 0,
                    "executionId": exec_id,
                    "createdTime": wf_start_time,
                }

            # 7. 执行工作流
            t_stream_start = time.perf_counter()
            workflow_wrapper = None
            # Collect assistant response for memory extraction
            memory_response_parts: list[str] = []
            try:
                is_debug = req.params.is_debug
                stream_modes = [BaseStreamMode.OUTPUT, BaseStreamMode.CUSTOM]
                if is_debug:
                    stream_modes.append(BaseStreamMode.TRACE)

                workflow_wrapper = WorkflowStreamDataWrapper(
                    execution_id=exec_id,
                    is_debug=is_debug,
                    conversation_id=req.conversation_id,
                    node_id_to_name=node_defs,
                    history=req.params.conversation_history,
                    query=req.query or "",
                    is_resuming=is_resuming,
                    start_time=wf_start_time,
                )

                t_compile_invoke_start = time.perf_counter()
                chunk_count = 0
                with _resume_trace_scope(resume_trace_id):
                    workflow_stream = workflow.stream(
                        inputs, session, context=context, stream_modes=stream_modes
                    )
                    if resume_trace_id is not None:
                        resume_stream = _ResumeTraceStream(aiter(workflow_stream), resume_trace_id)
                        workflow_stream = resume_stream
                async for chunk in workflow_stream:
                    if chunk_count == 0:
                        performance_logger.info(
                            f"first_chunk_latency|{round((time.perf_counter() - t_compile_invoke_start) * 1000)}"
                        )
                    chunk_count += 1
                    for event in workflow_wrapper.wrap_stream_data(
                        chunk, is_resuming=is_resuming
                    ):
                        # Collect response text for memory extraction
                        evt_type = event.get("event", "")
                        if evt_type in ("message", "done"):
                            answer = event.get("data", {}).get("answer", "")
                            if answer:
                                memory_response_parts.append(str(answer))
                        yield event
                performance_logger.info(
                    f"workflow_stream|{round((time.perf_counter() - t_stream_start) * 1000)}"
                )
                performance_logger.info(f"total_chunks|{chunk_count}")

                # Trigger memory extraction after successful workflow execution
                with _resume_trace_scope(resume_trace_id):
                    await self._trigger_memory_extraction(
                        MemoryExtractionContext(
                            ir_json=ir_json,
                            user_id=req.user_id,
                            conversation_id=req.conversation_id,
                            user_query=req.query or "",
                            assistant_response="".join(memory_response_parts),
                            enable_memory_extract=bool(req.params.enable_memory_extract),
                        )
                    )
            except Termination:
                raise
            except ExecutionError as e:
                if resume_stream is not None:
                    await resume_stream.aclose()
                last_node = workflow_wrapper.get_last_node()
                node_id = last_node.get("node_id", "")
                node_type = last_node.get("node_type", "")
                node_name = _resolve_node_name(node_defs, workflow_id, node_id)
                # WorkflowAbortException（异常结束节点）已通过流发出 exception 事件，
                # 不再重复发送 error 事件，避免前端弹窗。
                # 同时使用异常节点信息作为 done 事件的 node_id/node_name/node_type，
                # 确保前端能正确识别异常终止的节点。
                if isinstance(e, WorkflowAbortException):
                    if e.node_id:
                        node_id = e.node_id
                    if e.node_name:
                        node_name = e.node_name
                    if e.node_type:
                        node_type = e.node_type
                else:
                    # P5-R3a: openjiuwen 引擎(vertex)在节点能力执行期把
                    # JiuWenBaseException(105015)(Exception 子类,非 BaseError)
                    # 包成 ExecutionError(cause=原异常)。包装路径同样不得
                    # yield 裸 105015 error event——re-raise 传播到 catch 端
                    # (from_plugin_exception 认 __cause__ 链)→ canonical 12100006。
                    if is_plugin_response_format_error(e):
                        raise
                    error_code = _resolve_error_code_from_exception(e)
                    error_msg = _format_error_message(error_code, e.message)
                    yield {
                        "event": "error",
                        "data": {
                            "code": error_code,
                            "message": error_msg,
                            "node_id": node_id,
                            "node_name": node_name,
                            "node_type": node_type,
                            "workflow_id": workflow_id,
                            "workflow_name": ir_json.get("workflowName", ""),
                        },
                        "executionId": exec_id,
                        "index": 0,
                        "createdTime": int(time.time() * 1000),
                    }
                yield {
                    "event": "done",
                    "data": {
                        "node_id": node_id,
                        "node_name": node_name,
                        "node_type": node_type,
                    },
                    "executionId": exec_id,
                    "index": 0,
                    "createdTime": int(time.time() * 1000),
                }
                # 异常结束节点终止后，清除 Redis 中保存的 execution_id，
                # 确保下次运行不会被误判为中断恢复
                if isinstance(e, WorkflowAbortException):
                    await ExecutionIdStore.delete(workflow_id, session_id)
                    await TraceIdStore.delete(workflow_id, session_id)

            except BaseError as e:
                if resume_stream is not None:
                    await resume_stream.aclose()
                last_node = workflow_wrapper.get_last_node() if workflow_wrapper else {}
                node_id = last_node.get("node_id", "")
                node_type = last_node.get("node_type", "")
                node_name = _resolve_node_name(node_defs, workflow_id, node_id)
                # P5-R3a: 同 except ExecutionError——引擎包装路径的 105015
                # 不得 yield 裸码,re-raise 传播到 catch 端 → canonical 12100006。
                if is_plugin_response_format_error(e):
                    raise
                error_code = _resolve_error_code_from_exception(e)
                error_msg = _format_error_message(error_code, e.message)
                workflow_logger.error(f"Workflow execution failed: {e}, type={type(e).__name__}")
                yield {
                    "event": "error",
                    "data": {
                        "code": error_code,
                        "message": error_msg,
                        "node_id": node_id,
                        "node_name": node_name,
                        "node_type": node_type,
                        "workflow_id": workflow_id,
                        "workflow_name": ir_json.get("workflowName", ""),
                    },
                    "executionId": exec_id,
                    "index": 0,
                    "createdTime": int(time.time() * 1000),
                }
                yield {
                    "event": "done",
                    "data": {
                        "node_id": node_id,
                        "node_name": node_name,
                        "node_type": node_type,
                    },
                    "executionId": exec_id,
                    "index": 0,
                    "createdTime": int(time.time() * 1000),
                }
            except Exception as e:
                if resume_stream is not None:
                    await resume_stream.aclose()
                # SYNC-01 P5-R3 Phase 5 决策 A: 105015(PLUGIN_RESPONSE_FORMAT_ERROR,
                # 未发布)不在此 yield raw error event（会外露 105015 + str(exc)含哨兵）;
                # re-raise 让其传播到 stream_response except(流式 from_plugin_exception
                # → 12100006 SSE)/ run_blocking → ir_execute → middleware → server.py
                # JiuWen handler(非流式 12100006)。其余异常仍 yield error event(保语义)。
                # P5-R3a: 改用 is_plugin_response_format_error(覆盖直接 + __cause__
                # 链)——下方 cause 遍历原本会把 cause 链中的 105015 yield 成裸码。
                if is_plugin_response_format_error(e):
                    raise
                workflow_logger.error(f"Workflow execution failed: {e}, type={type(e).__name__}", exc_info=True)
                last_node = workflow_wrapper.get_last_node() if workflow_wrapper else {}
                node_id = last_node.get("node_id", "")
                node_type = last_node.get("node_type", "")
                node_name = _resolve_node_name(node_defs, workflow_id, node_id)
                # 检查异常链：如果原始异常是 JiuWenBaseException（如变量校验错误），用原始错误码
                raw_error_code = getattr(e, 'error_code', None)
                cause = e.__cause__
                while cause is not None and raw_error_code is None:
                    raw_error_code = getattr(cause, 'error_code', None)
                    if raw_error_code is not None:
                        error_msg = str(cause)
                        break
                    cause = getattr(cause, '__cause__', None)
                if raw_error_code is not None:
                    error_code = str(raw_error_code)
                    if 'error_msg' not in dir():
                        error_msg = str(e)
                else:
                    error_code = GENERAL_ERROR
                    error_msg = _format_error_message(error_code, "Workflow execution failed")
                yield {
                    "event": "error",
                    "data": {
                        "code": error_code,
                        "message": error_msg,
                        "node_id": node_id,
                        "node_name": node_name,
                        "node_type": node_type,
                        "workflow_id": workflow_id,
                        "workflow_name": ir_json.get("workflowName", ""),
                    },
                    "executionId": exec_id,
                    "index": 0,
                    "createdTime": int(time.time() * 1000),
                }
        finally:
            if resume_stream is not None:
                await resume_stream.aclose()

    async def run_blocking(
        self, req: ExecutionRequest, execution_id: str | None = None,
        env_scope: dict | None = None,
    ) -> str:
        """执行 IR 工作流并返回完整结果"""
        result_parts = []
        async for chunk in self.run_streaming(req, execution_id, env_scope=env_scope):
            event = chunk.get("event", "")
            data = chunk.get("data", {})
            if event in ("message", "done"):
                text = data.get("answer", "") or data.get("output", "")
                if text:
                    result_parts.append(str(text))
        return "".join(result_parts)

    async def run_debug_streaming(
        self,
        req: ComponentDebugRequest,
        component_id: str,
        execution_id: str | None = None,
    ) -> AsyncGenerator[dict, None]:
        """单组件调试：直接执行 IR 中指定组件，绕过 Workflow 引擎。

        使用 IRConverter.create_single_component() + SingleComponentDebugWrapper
        直接调用组件的 on_invoke/on_stream，不走 workflow.stream()。
        """
        import uuid
        from jiuwen.extension.wrapper.single_component_debug_wrapper import (
            SingleComponentDebugWrapper,
        )
        from agent_runtime.runner.debug_formatter import DebugStreamFormatter

        exec_id = execution_id or str(uuid.uuid4())

        # 1. 从存储读取 IR
        ir_path = req.ir_path
        try:
            ir_json = await async_ir_load(ir_path)
        except Exception as e:
            workflow_logger.error(
                f"Failed to load IR from {ir_path}: {e}", exc_info=True
            )
            error_code = _resolve_error_code_from_exception(e)
            if error_code == -1:
                error_code = GENERAL_ERROR
                raw_msg = "Failed to load workflow configuration"
            else:
                raw_msg = getattr(e, "message", None) or "Failed to load workflow configuration"
            yield {
                "event": "error",
                "data": {
                    "code": error_code,
                    "message": _format_error_message(error_code, raw_msg),
                },
                "executionId": exec_id,
                "index": 0,
                "createdTime": int(time.time() * 1000),
            }
            return

        # 2. 创建单组件实例
        try:
            component_info = await IRConverter.create_single_component(
                ir_json, component_id
            )
        except Exception as e:
            workflow_logger.error(f"Failed to create component: {e}", exc_info=True)
            error_code = _resolve_error_code_from_exception(e)
            if error_code == -1:
                error_code = GENERAL_ERROR
                raw_msg = f"Failed to create component: {e}"
            else:
                raw_msg = getattr(e, "message", None) or f"Failed to create component: {e}"
            yield {
                "event": "error",
                "data": {
                    "code": error_code,
                    "message": _format_error_message(error_code, raw_msg),
                },
                "executionId": exec_id,
                "index": 0,
                "createdTime": int(time.time() * 1000),
            }
            return

        # 3. 创建 DebugStreamFormatter
        agent_id = ir_json.get("workflowId", "")
        formatter = DebugStreamFormatter(
            execution_id=exec_id,
            component_id=component_id,
            component_name=component_info.node_name,
            component_type=component_info.node_type,
            agent_id=agent_id,
            inputs=req.inputs,
        )

        # 4. 执行组件并格式化输出
        # session_id 用于中断恢复时保存/恢复状态（通过 conversationId 关联）
        wrapper = SingleComponentDebugWrapper(
            component_info=component_info,
            execution_id=exec_id,
            session_id=req.conversation_id,
        )

        try:
            async for stream_data in wrapper.astream(
                inputs=req.inputs, execution_id=exec_id
            ):
                for event in formatter.format(stream_data):
                    yield event
        except Exception as e:
            # P5-R3a: 组件调试期 105015（直接 JiuWenBaseException 或引擎包装）
            # 同样不 yield 裸码——re-raise 传播到 debug 端点 catch（debug_stream
            # 无 SseTerminalGuard/首帧预取，StreamingResponse 已 commit 后由
            # server.py generic handler 兜底 from_plugin_exception→12100006；
            # debug SSE error frame 优雅化属 COM-03 §3 debug 端点完整化后续）。
            if is_plugin_response_format_error(e):
                raise
            workflow_logger.error(
                f"Debug component execution failed: {e}", exc_info=True
            )
            error_code = _resolve_error_code_from_exception(e)
            if error_code == -1:
                error_code = GENERAL_ERROR
                raw_msg = f"Debug component execution failed: {e}"
            else:
                raw_msg = (
                    getattr(e, "message", None)
                    or f"Debug component execution failed: {e}"
                )
            yield {
                "event": "error",
                "data": {
                    "code": error_code,
                    "message": _format_error_message(error_code, raw_msg),
                },
                "executionId": exec_id,
                "index": 0,
                "createdTime": int(time.time() * 1000),
            }
            return

        # 5. 补发遗漏事件（如流正常结束但未收到 FINISH）
        for event in formatter.finalize():
            yield event

    def _build_global_state_params(
        self, params: dict, node_defs: dict, start_field_defaults: dict = None
    ) -> dict:
        """构建需要通过 inputs → commit_user_inputs 写入 global_state 的参数。

        这些参数同时存在于 envs（由 _build_envs 生成），但 envs 不被 checkpoint 保存。
        通过 commit_user_inputs() 写入 global_state 后，checkpoint 会保存这些值，
        中断恢复时自动恢复，组件通过 get_workflow_param() 读取时拿到的是最新值。
        """
        result = {}

        if "global_variables" in params:
            excluded_keys = {"conversationId", "sys", "conversationHistory"}
            result["_request"] = {
                k: v
                for k, v in params["global_variables"].items()
                if k not in excluded_keys
            }
            if start_field_defaults:
                for k, v in start_field_defaults.items():
                    if result["_request"].get(k) is None:
                        result["_request"][k] = v
            result["global_variables"] = params["global_variables"]
            # RemoteAgent: extract gateway URL and tenant ID from global_variables
            for rk in ("remote_agent_gateway_url", "rdc_tenant_id"):
                if rk in params["global_variables"]:
                    result[rk] = params["global_variables"][rk]

        runtime_keys = [
            "memory_variables",
            "CONTROLLER_MODE_JUMP",
            "CONTROLLER_MODE_SWITCH",
            "plugin_configs",
            "llm_extra_configs",
            "app_id",
            "global_intents",
            "environment_variables",
            "mem_map",
            "enable_memory_retrieve",
            "enable_memory_extract",
            "memory_config",
        ]
        for key in runtime_keys:
            if key in params:
                result[key] = params[key]

        # IR 中使用 ${_env.xxx} 引用环境变量，openjiuwen 的 get_by_schema 按 dot-path 从 io_state 取值，
        # 因此需要以 "_env" 为键写入
        if "environment_variables" in params:
            result["_env"] = params["environment_variables"]

        return result

    @staticmethod
    def _extract_start_user_field_defaults(ir_json: dict) -> dict:
        """Extract Start node user field default values from IR.

        ${_request.xxx} resolves against the io_state _request dict, which is
        built from global_variables. Start node user fields (e.g. optional
        parameters with default_value) are defined in the IR, not in the
        request. Without merging defaults, ${_request.test} resolves to None
        when the user does not pass the field, causing End node output filtering
        (v is not None) to drop it entirely.

        所有类型字段都注入默认值,默认值按声明类型归一(空默认:object -> {},
        array -> [],integer -> 0,number -> 0.0,boolean -> False,string -> '');
        直接注入 '' 会让 Start 输出 userFields 通过不了 openjiuwen IR 输出校验
        (json.loads('')/int('') 失败,报 Incorrect type for key)。
        """
        defaults = {}
        for comp in ir_json.get("components") or []:
            if comp.get("type") != "jiuwen.start":
                continue
            user_fields = (comp.get("configs") or {}).get("userFields", {}) or {}
            for field in user_fields.get("inputs") or []:
                field_id = field.get("id")
                if field_id and field_id not in defaults:
                    converted = Start.convert_user_field_default(
                        (field.get("type") or "").lower(),
                        field.get("default_value", ""),
                        field.get("schema"),
                    )
                    if converted is not None:
                        defaults[field_id] = converted
            break
        return defaults

    async def _retrieve_memory(
        self,
        user_id: str,
        scope_id: str,
        query: str,
        *,
        memory_config: dict | None = None,
    ):
        """Retrieve relevant memories and return a formatted HumanMessage.

        Branch dispatch: EXTERNAL → ExternalMemoryClient (agent-memory HTTP API);
        BUILTIN → existing get_ltm() path (unchanged, built-in zero-intrusion).

        Returns a HumanMessage containing formatted memory content, or None if
        no memories were found or retrieval failed.
        """
        # Branch dispatch: EXTERNAL uses ExternalMemoryClient; BUILTIN uses get_ltm() unchanged
        backend_type = (memory_config or {}).get("memory_backend_type", "BUILTIN")
        if backend_type.upper() == "EXTERNAL":
            return await self._retrieve_memory_external(
                user_id, scope_id, query, memory_config or {},
            )

        try:
            from agent_runtime.memory.adapter.ltm_manager import get_ltm
            from jiuwen.common.llm_service.messages import HumanMessage
            from jiuwen.context.memory_engine.prompt.memory_usage import MEMORY_USAGE_PROMPT

            ltm = get_ltm()
            if ltm is None:
                workflow_logger.warning("LTM not initialized, skipping memory retrieval")
                return None

            has_mem = False
            memory_content = ""

            search_mems = await ltm.search_user_mem(
                query=query, num=20, user_id=user_id.lower(), scope_id=scope_id
            )
            for mem in search_mems:
                if mem is None:
                    continue
                mem_content = (
                    mem.mem_info.content
                    if hasattr(mem, "mem_info")
                    else mem.get("mem", "")
                )
                if mem_content:
                    memory_content += f"<mem>{mem_content}</mem>\n"
                    has_mem = True

            search_summary_mems = await ltm.search_user_history_summary(
                query=query, num=5, user_id=user_id.lower(), scope_id=scope_id
            )
            for mem in search_summary_mems:
                if mem is None:
                    continue
                mem_content = (
                    mem.mem_info.content
                    if hasattr(mem, "mem_info")
                    else mem.get("mem", "")
                )
                if mem_content:
                    memory_content += (
                        f"<history_summary>{mem_content}</history_summary>\n"
                    )
                    has_mem = True

            if not has_mem:
                workflow_logger.info(
                    "No memory found for user=%s, scope=%s, query=%s",
                    user_id,
                    scope_id,
                    query[:50],
                )
                return None

            msg = MEMORY_USAGE_PROMPT.replace("MEMORY_CONTENT", memory_content)
            workflow_logger.info(
                "Memory retrieved for user=%s, scope=%s, mem_count=%d",
                user_id,
                scope_id,
                sum(1 for m in search_mems if m is not None)
                + sum(1 for m in search_summary_mems if m is not None),
            )
            return HumanMessage(content=msg)

        except Exception as e:
            workflow_logger.warning(
                "Failed to retrieve memory: %s", e, exc_info=True
            )
            return None

    async def _retrieve_memory_external(
        self,
        user_id: str,
        scope_id: str,
        query: str,
        memory_config: dict,
    ):
        """EXTERNAL branch: retrieve memory via ExternalMemoryClient.

        Uses the same MEMORY_USAGE_PROMPT template as BUILTIN for consistent
        prompt formatting. Degrades gracefully on instance unreachability.
        """
        try:
            from jiuwen.common.llm_service.messages import HumanMessage
            from jiuwen.context.memory_engine.prompt.memory_usage import MEMORY_USAGE_PROMPT
            from agent_runtime.memory.backend.external_memory_client import (
                get_external_client,
            )

            instance_id = memory_config.get("instance_id", "")
            base_url = memory_config.get("instance_base_url", "")
            if not instance_id or not base_url:
                workflow_logger.warning(
                    "EXTERNAL memory config missing instance_id or base_url, "
                    "skipping retrieval for scope=%s",
                    scope_id,
                )
                return None

            client = await get_external_client(instance_id, base_url)
            if client is None:
                workflow_logger.warning(
                    "Failed to create ExternalMemoryClient for instance %s, skipping retrieval",
                    instance_id,
                )
                return None

            uid = user_id.lower()
            has_mem = False
            memory_content = ""

            search_mems = await client.search_memory(
                query=query, num=20, user_id=uid, scope_id=scope_id,
            )
            for mem in search_mems or []:
                if mem is None:
                    continue
                mem_content = (
                    mem.get("content") or mem.get("mem", "")
                    if isinstance(mem, dict)
                    else ""
                )
                if mem_content:
                    memory_content += f"<mem>{mem_content}</mem>\n"
                    has_mem = True

            search_summary_mems = await client.search_user_history_summary(
                query=query, num=5, user_id=uid, scope_id=scope_id,
            )
            for mem in search_summary_mems or []:
                if mem is None:
                    continue
                mem_content = (
                    mem.get("content") or mem.get("mem", "")
                    if isinstance(mem, dict)
                    else ""
                )
                if mem_content:
                    memory_content += f"<history_summary>{mem_content}</history_summary>\n"
                    has_mem = True

            if not has_mem:
                workflow_logger.info(
                    "No external memory found for user=%s, scope=%s, query=%s",
                    user_id, scope_id, query[:50],
                )
                return None

            msg = MEMORY_USAGE_PROMPT.replace("MEMORY_CONTENT", memory_content)
            workflow_logger.info(
                "External memory retrieved for user=%s, scope=%s",
                user_id, scope_id,
            )
            return HumanMessage(content=msg)

        except Exception as e:
            workflow_logger.warning(
                "Failed to retrieve external memory: %s", e, exc_info=True
            )
            return None

    async def _trigger_memory_extraction(
        self,
        ctx: MemoryExtractionContext,
    ) -> None:
        """Trigger memory extraction after workflow execution if memory is configured.

        Checks if the IR has memory config with memory_repo_id and strategies,
        and if so, calls the UserProfileMemoryExtractor to cache the conversation
        turn for later extraction (based on conversation_round / time_span triggers).

        Skipped when ``ctx.enable_memory_extract`` is False (the "对话中存储记忆"
        switch is off).
        """
        try:
            if not ctx.enable_memory_extract:
                return

            configs = ctx.ir_json.get("configs") or {}
            memory_config = configs.get("memory") or {}
            memory_repo_id = memory_config.get("memory_repo_id")
            strategies = memory_config.get("strategies") or []

            if not memory_repo_id:
                return

            if not ctx.user_query and not ctx.assistant_response:
                return

            from openjiuwen.core.foundation.llm import UserMessage, AssistantMessage
            from agent_runtime.memory.storage.memory_extractor import get_instance

            messages = []
            if ctx.user_query:
                messages.append(UserMessage(content=ctx.user_query))
            if ctx.assistant_response:
                messages.append(AssistantMessage(content=ctx.assistant_response))

            if not messages:
                return

            extractor = get_instance()
            await extractor.async_add_chat_turn(
                user_id=ctx.user_id,
                memory_repo_id=memory_repo_id,
                conversation_id=ctx.conversation_id,
                ir_data=ctx.ir_json,
                messages=messages,
            )
            workflow_logger.info(
                "Memory extraction triggered for repo=%s, user=%s, conversation=%s",
                memory_repo_id,
                ctx.user_id,
                ctx.conversation_id,
            )
        except Exception as e:
            workflow_logger.warning(
                "Failed to trigger memory extraction: %s", e, exc_info=True
            )


def _resolve_node_name(node_defs: dict, workflow_id: str, node_id: str) -> str:
    if not node_defs or not node_id:
        return node_id
    wf_defs = node_defs.get(workflow_id, {})
    node_info = wf_defs.get(node_id, {})
    return node_info.get("node_name", node_id) if isinstance(node_info, dict) else node_id


_BRACKET_CODE_PATTERN = re.compile(r"\[(\d+)\]")


def _resolve_error_code_from_exception(e: Exception) -> int:
    """从异常对象及其因果链中提取原始错误码。

    openjiuwen graph 引擎在捕获 JiuWenBaseException(105001) 后，
    可能将其转换为 ExecutionError(code=-1)，原始错误码保留在
    __cause__ 链或 str(e) 的 "[105001]..." 前缀中。
    """
    error_code = getattr(e, "error_code", None)
    if error_code is not None and error_code != -1:
        return error_code
    cause = e.__cause__
    while cause is not None:
        cause_code = getattr(cause, "error_code", None)
        if cause_code is not None and cause_code != -1:
            return cause_code
        cause = getattr(cause, "__cause__", None)
    match = _BRACKET_CODE_PATTERN.search(str(e))
    if match:
        return int(match.group(1))
    return getattr(e, "code", -1)


def _format_error_message(code: int, raw_message: str) -> str:
    from jiuwen.orchestration.flow.constant import WORKFLOW_UNIFIED_ERROR_INFORMATION_UNSAFE
    return WORKFLOW_UNIFIED_ERROR_INFORMATION_UNSAFE.format(code, raw_message)

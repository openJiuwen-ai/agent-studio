"""ControllerRunner — HierarchicalAgentGroup execution with full SSE event flow."""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Mapping
from typing import AsyncGenerator, Any

from agent_runtime.observability import setup_otel_tracer
from agent_runtime.runner.controller_stream_data_adapter import (
    ControllerStreamDataAdapter,
)
from agent_runtime.schemas.orchestration_mgr import ExecutionRequest
from agent_runtime.runner.memory_extraction_context import MemoryExtractionContext
from jiuwen.serve.controllers.execution.enum import IRType
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from jiuwen.serve.controllers.execution.open_utils import async_ir_load
from jiuwen.serve.controllers.execution.manager import AsyncStateManager
from jiuwen.serve.controllers.execution.types import ExecutionData
from jiuwen.serve.controllers.execution.utils import (
    build_agent_input,
    post_process_agent_group_streaming_output,
)
from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.common.logging import performance_logger
from openjiuwen.core.session.agent import Session, create_agent_session
from opentelemetry import context as otel_context
from opentelemetry import trace as otel_trace
from opentelemetry.trace import Status, StatusCode
from agent_runtime.common.trace_compat import create_agent_session_with_trace
from agent_runtime.common.background_task import (
    await_pending,
    backgrounding_enabled,
    run_in_background_tracked,
)


def _register_controller_root_trace(span, session_id: str, execution_id: str) -> None:
    """Controller 根 Span 在首帧前已建立，同步登记供 HTTP 层读取。"""
    if span is None or not session_id:
        return
    span_ctx = span.get_span_context()
    if span_ctx is None or not span_ctx.is_valid:
        return
    from agent_runtime.common.otel_trace_context import (
        get_business_trace_id,
        register_session_trace,
        set_otel_trace_context,
    )

    trace_hex = format(span_ctx.trace_id, "032x")
    span_hex = format(span_ctx.span_id, "016x")
    correlation_id = get_business_trace_id()
    set_otel_trace_context(trace_hex, span_hex, correlation_id)
    register_session_trace(
        str(session_id), trace_hex, span_hex, correlation_id, str(execution_id or "")
    )


def _bind_request_span(span, ir_json: dict) -> None:
    """把 IR 的智能体身份写到请求级根 span 上（span 名随后更新）。"""
    if span is None or not isinstance(ir_json, dict):
        return
    agent_name = str(ir_json.get("agentName") or "")
    agent_id = str(ir_json.get("agentId") or "")
    try:
        if agent_name:
            span.update_name(f"invoke_agent {agent_name}")
            span.set_attribute("gen_ai.agent.name", agent_name)
        if agent_id:
            span.set_attribute("gen_ai.agent.id", agent_id)
    except Exception as exc:
        workflow_logger.debug("Failed to bind request span: %s", exc)


def _mark_span_error(span, message: str, error_state: dict | None = None) -> None:
    """按调用方实际收到的错误标记根 span（早退分支也覆盖）。"""
    if error_state is not None:
        error_state["has_error"] = True
    if span is None:
        return
    try:
        span.set_status(Status(StatusCode.ERROR, str(message)[:256]))
    except Exception as exc:
        workflow_logger.debug("Failed to mark span error: %s", exc)


def _parse_controller_stream_chunk(chunk) -> dict | None:
    """把 run_streaming 的 chunk 规范化为 dict。

    Controller 正常流产出 SSE bytes("data: {...}\\n\\n");错误流(adapt_error)产出 dict。
    严格 UTF-8 解码——本进程自生成流,坏帧应抛错由调用方逐帧记录,不静默丢字节。
    """
    if isinstance(chunk, (bytes, bytearray)):
        chunk = bytes(chunk).decode("utf-8")
    if isinstance(chunk, str):
        if not chunk.startswith("data: "):
            return None
        try:
            chunk = json.loads(chunk[6:].strip())
        except json.JSONDecodeError:
            return None
    if not isinstance(chunk, Mapping):
        return None
    return dict(chunk)


class ControllerRunner:
    """Execute IRType.Agent (Controller mode) via HierarchicalAgentGroup path.

    Produces full SSE event flow matching commercial JiuWen:
    start → task_start → intent → workflow_start → message(s) → workflow_end → done → task_end
    """

    def __init__(self, api_key: str | None = None, api_base: str | None = None):
        self._api_key = api_key or os.environ.get("API_KEY", "")
        _default_api_base = "https://" + "api." + "deepseek.com"
        self._api_base = api_base or os.environ.get("API_BASE", _default_api_base)
        if self._api_key:
            os.environ["IR_LLM_API_KEY"] = self._api_key
        if self._api_base:
            os.environ["IR_LLM_API_BASE"] = self._api_base

    async def run_streaming(
        self,
        req: ExecutionRequest,
        execution_id: str | None = None,
        env_scope: dict | None = None,
    ) -> AsyncGenerator[Any]:
        """Execute Controller mode IR and yield SSE bytes (request-root span).

        请求级根 span 必须在 ``_run_streaming`` 之前创建并 attach：多智能体的
        后台消息循环在 ``IRConverter.ir_to_agent_group`` 内 ``create_task``，
        只继承创建时的上下文；没有活动 span 时成员会各自成为新 trace 的根。
        上游带 traceparent 时（middleware 已 attach），这里创建的 span 自动
        挂在上游下；不带时它就是本次调用的真实根 span。
        """
        try:
            tracer = setup_otel_tracer()
        except Exception as exc:
            workflow_logger.debug("Failed to setup OTel tracer: %s", exc)
            tracer = None
        span = None
        token = None
        error_state = {"has_error": False}
        if tracer is not None:
            try:
                span = tracer.start_span("invoke_agent")
                span.set_attribute("gen_ai.operation.name", "invoke_agent")
                span.set_attribute(
                    "openjiuwen.session.id", str(req.conversation_id or "")
                )
                for _attr, _key in (
                    ("openjiuwen.workspace.id", "workspace_id"),
                    ("openjiuwen.environment.id", "environment_id"),
                    ("openjiuwen.project.id", "project_id"),
                ):
                    _value = (env_scope or {}).get(_key) or ""
                    if _value:
                        span.set_attribute(_attr, str(_value))
                token = otel_context.attach(otel_trace.set_span_in_context(span))
                _register_controller_root_trace(
                    span, req.conversation_id or "", execution_id or ""
                )
            except Exception as exc:
                workflow_logger.debug("Failed to start request root span: %s", exc)
                span = None
                token = None
        try:
            from openjiuwen.agent_teams.context import set_env_scope as _set_team_env_scope

            if env_scope:
                _set_team_env_scope(env_scope)
        except Exception as exc:  # noqa: BLE001
            workflow_logger.warning(
                "agent_teams env scope unavailable, team spans will lack "
                "workspace/environment/project attributes: %s: %s",
                type(exc).__name__, exc)
        try:
            async for chunk in self._run_streaming(
                req, execution_id, span, error_state, env_scope
            ):
                yield chunk
            if span is not None and not error_state["has_error"]:
                span.set_status(Status(StatusCode.OK))
        except Exception as exc:
            _mark_span_error(span, f"{type(exc).__name__}: {exc}", error_state)
            raise
        finally:
            if token is not None:
                otel_context.detach(token)
            if span is not None:
                span.end()

    async def _run_streaming(
        self,
        req: ExecutionRequest,
        execution_id: str | None = None,
        span=None,
        error_state: dict | None = None,
        env_scope: dict | None = None,
    ) -> AsyncGenerator[Any]:
        session_id = req.conversation_id
        exec_id = execution_id or session_id or str(uuid.uuid4())
        adapter = ControllerStreamDataAdapter(execution_id=exec_id)

        # 1. Load IR from storage
        try:
            ir_json = await async_ir_load(req.ir_path)
            _bind_request_span(span, ir_json)
        except Exception as e:
            workflow_logger.error(
                f"Failed to load IR from {req.ir_path}: {e}", exc_info=True
            )
            _mark_span_error(span, f"IR load failed: {e}", error_state)
            yield adapter.adapt_error(
                f"Failed to load workflow configuration: {e}", exec_id
            )
            return

        # 2. Build PlanRuntimeContext (reuse commercial logic)
        try:
            t_build_input = time.perf_counter()
            insight_client, runtime_context, tracer = await build_agent_input(req)
            performance_logger.info(f"build_agent_input|{round((time.perf_counter() - t_build_input) * 1000)}")

            # Inject the multi-agent's memory_repo_id and user_id into the
            # runtime_context's workflow_req_params so that sub-workflows use
            # the multi-agent's memory repo (not the sub-workflow's own) for
            # memory retrieval, and can resolve the user_id needed to query it.
            # This ensures memory extraction and retrieval share the same repo.
            controller_memory_config = (
                (ir_json.get("configs") or {}).get("memory") or {}
            )
            controller_memory_repo_id = controller_memory_config.get("memory_repo_id", "")
            # OTel workflow handler 按执行隔离状态：Controller 内嵌工作流由
            # WorkflowWrapper 自建 session；请求上下文里的 executionId 作为
            # 兜底（主链路经 AgentGroup 参数显式下传），不受记忆配置影响。
            from jiuwen.serve.common.context import request_json
            request_json.set({
                **(request_json.get() or {}),
                "executionId": exec_id,
            })
            # Controller 成员在后台任务中执行，ContextVar 不可依赖；把请求级
            # executionId 挂在显式传递的 runtime_context 上，供成员任务下传
            # 到内嵌 workflow session，保证 OTel handler 按执行隔离。
            runtime_context.agent_workflow_context["execution_id"] = exec_id
            if controller_memory_repo_id:
                from jiuwen.controller.common.constants import WorkflowConstants
                req_params = runtime_context.agent_workflow_context.get(
                    WorkflowConstants.WORKFLOW_REQ_PARAMS_KEY, {}
                )
                req_params["memory_repo_id"] = controller_memory_repo_id
                # Inject the full memory_config (backend_type/instance_id/
                # instance_base_url) so the multi-agent LLM node can dispatch
                # EXTERNAL retrieval to ExternalMemoryClient instead of
                # silently falling back to BUILTIN get_ltm() (which finds
                # nothing for external repos).
                req_params["memory_config"] = controller_memory_config
                # ContextManager.prepare_execution reads params["app_id"] as the
                # memory scope id (memory_app_id); ExecutionParams has no app_id
                # field so it is always "" and get_memory_message returns None.
                # The memory repo id IS the scope id in this runtime.
                req_params["app_id"] = controller_memory_repo_id
                # Ensure user_id reaches sub-workflow global_variables; the
                # multi-agent request's global_variables.userId is often empty
                # even though req.user_id is set (e.g. "testUser").
                if req.user_id:
                    gv = dict(req_params.get("global_variables") or {})
                    if not gv.get("userId"):
                        gv["userId"] = req.user_id
                    req_params["global_variables"] = gv
                # jiuwen reads the request_json contextvar for userId/agentId
                # (ContextManager.get_memory_message, workflow_handler sub-workflow
                # retrieval). Nothing in this runtime ever sets it, so userId
                # resolves to "" and retrieval is silently skipped. Storage
                # lowercases user_id (memory_extractor), so inject lowercase.
                request_json.set({
                    **(request_json.get() or {}),
                    "userId": (req.user_id or "").lower(),
                    "agentId": str(ir_json.get("agentId", "") or ""),
                    "conversationId": req.conversation_id or "",
                })
                runtime_context.agent_workflow_context[
                    WorkflowConstants.WORKFLOW_REQ_PARAMS_KEY
                ] = req_params
        except Exception as e:
            workflow_logger.error(f"Failed to build agent input: {e}", exc_info=True)
            _mark_span_error(span, f"build_agent_input failed: {e}", error_state)
            yield adapter.adapt_error(f"Failed to build runtime context: {e}", exec_id)
            return

        # 3. Create Agent Group instance
        try:
            t_agent_group = time.perf_counter()
            # 显式传 cust_headers/project_id 到 agent group 构建链
            from agent_runtime.context.request_context import _request_ctx
            _ctx = _request_ctx.get()
            _cust_headers = _ctx.customer_headers if _ctx else {}
            _project_id = _ctx.project_id if _ctx else ""
            agent_group = await IRConverter.ir_to_agent_group(
                ir_json, session_id,
                cust_headers=_cust_headers,
                project_id=_project_id,
            )
            performance_logger.info(f"ir_to_agent_group|{round((time.perf_counter() - t_agent_group) * 1000)}")
        except Exception as e:
            workflow_logger.error(
                f"Failed to create agent group from IR: {e}", exc_info=True
            )
            _mark_span_error(span, f"agent group creation failed: {e}", error_state)
            yield adapter.adapt_error(f"Failed to create agent group: {e}", exec_id)
            return

        # 4. Setup insight queue for debug mode
        is_debug = (
            os.environ.get("INSIGHT_EI_DEBUG_INFO_ENABLE", "true").lower() == "true"
        )
        insight_queue = insight_client.data_queue if is_debug else None

        # 5. Create ExecutionData for post_process_agent_group_streaming_output
        execution_data = ExecutionData(
            instance=agent_group,
            instance_type=IRType.Agent,
            updated_time=int(time.time() * 1000),
            collector=None,
        )

        # 6. Execute agent group streaming using post_process_agent_group_streaming_output
        # Collect assistant response for memory extraction
        memory_response_parts: list[str] = []
        session: Session | None = None
        # 本次运行是否以「等待用户输入」收尾（workflow_blocked/agent_interrupted），
        # 供 finally 决定 post_run 是否可后台化（中断态落库是恢复链的前提）。
        awaiting_user_input = False
        try:
            t_stream_start = time.perf_counter()
            workflow_logger.info(f"Starting agent_group.astream for query: {req.query}")

            session_id = req.conversation_id or "default_session"
            session_inputs = {
                "query": req.query or "",
                "conversation_id": req.conversation_id,
                "user_id": req.user_id,
            }
            setup_otel_tracer()
            # 跨轮顺序性（检视意见 2）：与 react 侧同理——ir_execute
            # 流式/非流式（run_blocking）等直连入口不经过
            # _load_conversation_data 的 join 点，session 创建（recover）
            # 前统一做有界等待（conversation_id 为空时 no-op）。
            await await_pending(req.conversation_id)
            # 会话事实源头：user_id 经 source_metadata 随 session 携带
            # （core OtelRail 与装饰器路径 identity 兜底的同一取值口径），
            # 供 llm span 供给 gen_ai.user.id。缺数据不注入：user_id 为空时
            # 传 None（恢复已有 session 也不落空键覆盖上一轮播种的值）。
            _source_metadata = dict(env_scope or {})
            if req.user_id:
                _source_metadata["user_id"] = req.user_id
            session = create_agent_session_with_trace(
                session_id=session_id,
                card=agent_group.card,
                source_metadata=_source_metadata or None,
                # OTel 执行级隔离：executionId 随 AgentSession 继承到内嵌工作流
                execution_id=exec_id,
            )
            await session.pre_run(inputs=session_inputs)

            streaming_output = agent_group.astream(
                req.query,
                stream=True,
                runtime_context=runtime_context,
                tool_switch_dict=getattr(req.params, "tool_switch_dict", None),
                trace_handlers=tracer,
                session=session,
                execution_id=exec_id,
            )

            async for chunk in post_process_agent_group_streaming_output(
                conversation_id=session_id,
                origin_output=streaming_output,
                execution_data=execution_data,
                insight_queue=insight_queue,
                is_debug=is_debug,
            ):
                # Collect response text for memory extraction
                try:
                    chunk_str = chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
                    if chunk_str.startswith("data: "):
                        import json as _json
                        evt_data = _json.loads(chunk_str[6:])
                        evt_type = evt_data.get("event", "")
                        # waiting_user_input：当前真实映射（utils.py 的
                        # item_code_to_conversation_event_type）不产出该名，
                        # StreamCode 8000 亦无发出点（ControllerStreamDataAdapter
                        # 的同名映射是死代码）；防御性纳入——未来 8000 被接入
                        # 或枚举漂移时，误判为中断仅使该轮回退同步落库（恒
                        # 安全），漏判才会后台化中断轮 post_run（检视意见1）。
                        if evt_type in (
                            "workflow_blocked",
                            "agent_interrupted",
                            "waiting_user_input",
                        ):
                            awaiting_user_input = True
                        if evt_type in ("message", "done"):
                            answer = evt_data.get("data", {}).get("answer", "")
                            if answer:
                                memory_response_parts.append(str(answer))
                except Exception as _e:
                    # Non-critical: SSE chunk parsing failure must not break the stream.
                    # Logged at debug level since this is best-effort collection for
                    # memory extraction, not essential for the response flow.
                    workflow_logger.debug(
                        "Failed to parse SSE chunk for memory extraction: %s", _e
                    )
                yield adapter.adapt_execution_id(chunk)

            performance_logger.info(f"agent_group_stream|{round((time.perf_counter() - t_stream_start) * 1000)}")

            # Trigger memory extraction after successful agent group execution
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
        except Exception as e:
            workflow_logger.error(
                f"Agent group streaming failed with exception: {e}", exc_info=True
            )
            import traceback

            tb_str = traceback.format_exc()
            workflow_logger.error(f"Exception traceback: {tb_str}")
            _mark_span_error(span, f"agent execution failed: {e}", error_state)
            yield adapter.adapt_error(f"Agent execution failed: {e}\n{tb_str}", exec_id)
            await AsyncStateManager().delete_state(session_id)
            return
        finally:
            if session is not None:
                if awaiting_user_input or not backgrounding_enabled():
                    # 中断等待用户输入：保持同步保存，确保下一轮恢复链能读到
                    # 本次 agent 会话状态（pre_agent_execute recover）。中断轮
                    # 的问题文本已随消息事件先行到达，同步落库不产生新的
                    # 用户可感延迟。
                    # PERSIST_BACKGROUND_ENABLE=false 时正常完成轮同样同步
                    # 保存（平台级回滚开关，行为与后台化之前一致）。
                    await session.post_run()
                else:
                    # 正常完成：agent 会话状态保存移出流收尾关键路径后台
                    # 执行，避免阻塞终态事件（终态 end 事件在 EventHandler
                    # 层注入，不再等待此处落库）。track_key 登记在飞任务
                    # （进程内注册表 + 跨进程 Redis 计数）：下一轮入口
                    # await_pending 会等它完成，避免 recover 读旧状态。
                    await run_in_background_tracked(
                        session.post_run(),
                        name=f"controller-post-run-{req.conversation_id}",
                        track_key=req.conversation_id,
                    )

    async def _trigger_memory_extraction(
        self,
        ctx: MemoryExtractionContext,
    ) -> None:
        """Trigger memory extraction after agent group execution if memory is configured.

        Checks if the IR has memory config with memory_repo_id,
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

    async def run_blocking(
        self, req: ExecutionRequest, execution_id: str | None = None,
        env_scope: dict | None = None,
    ) -> str:
        """Execute Controller mode IR and return complete result.

        run_streaming 正常流产 SSE bytes、错误流产 dict;_parse_controller_stream_chunk
        统一成 dict。裁决:完整终态(workflow_end/message_end)优先,delta(message)仅兜底,
        保证答案恰好一份(不重复、不空)。
        """
        message_parts: list[str] = []
        message_end_answer = ""
        workflow_end_answer = ""
        async for chunk in self.run_streaming(req, execution_id, env_scope=env_scope):
            if chunk is None:
                continue
            try:
                payload = _parse_controller_stream_chunk(chunk)
                if payload is None:
                    continue
                event = payload.get("event", "")
                data = payload.get("data") or {}
                answer = data.get("answer", "") or data.get("output", "")
                if not answer:
                    continue
                if event == "message":
                    message_parts.append(str(answer))
                elif event == "message_end":
                    message_end_answer = str(answer)
                elif event == "workflow_end":
                    workflow_end_answer = str(answer)
                # done / 其他事件:忽略
            except Exception as e:
                workflow_logger.error(
                    f"Agent group blocking failed with exception: {e}", exc_info=True
                )
        # 出口 join（检视意见）：run_streaming 的 finally 把 post_run 后台化，
        # blocking 调用方拿到响应时 checkpoint 可能仍在飞——「响应返回即已
        # 持久化」契约在非流式路径回归。有界等待（超时放行记 error），恢复
        # 后台化前的 blocking 语义；流式路径不受影响（终态不等 post_run）。
        await await_pending(req.conversation_id)
        return workflow_end_answer or message_end_answer or "".join(message_parts)

"""
Orchestration API — MVP implementation of /v1/orchestration/ir/execute
"""

import json
import os
import asyncio
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass
from typing import Optional, Union

import anyio

from agent_runtime.common.config import settings, ModelConfigStrategyType
from agent_runtime.common.ir_exceptions import IRBuildException
from agent_runtime.common.ir_interfaces import (
    StorageConfigError,
    StorageReadError,
)
from agent_runtime.context.request_context import _request_ctx
from agent_runtime.common.otel_trace_context import (
    build_otel_trace_headers_for,
    clear_session_trace,
    get_session_trace,
)
from agent_runtime.serve.execution_events import ExecutionEventStream, copy_json_event, execution_json_default
from agent_runtime.serve.sse_framing import sse_headers, with_event_ids
from agent_runtime.runner.controller_runner import ControllerRunner
from agent_runtime.runner.react_agent_runner import ReActAgentRunner
from agent_runtime.runner.workflow_runner import WorkflowRunner, ModelConfigStrategy
from agent_runtime.schemas.orchestration_mgr import (
    ComponentDebugRequest,
    ExecutionRequest,
    ResponseMode,
    DeleteExecutionInstanceRequest,
)
from agent_runtime.schemas.additional_questions import (
    AdditionalQuestionsContext,
    AdditionalQuestionsRequest,
    AdditionalQuestionsResponse,
)
from agent_runtime.additional_questions.service import (
    AdditionalQuestionsService,
)
from agent_runtime.moderation.stream_moderation import (
    apply_stream_moderation,
    block_event_generator,
    init_moderation_from_ir,
)
from common_utils.customer_header import get_config

from storage import get_storage_provider
from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse, PlainTextResponse
from jiuwen.common.exception import JiuWenBaseException
from jiuwen.common.exception.status_code import StatusCode
from jiuwen.serve.controllers.execution.manager import AsyncStateManager
from jiuwen.serve.controllers.execution.open_utils import async_ir_load, cache_workflow_queue
from jiuwen.serve.controllers.execution.workflow_instance_cache import (
    evict_workflow_instances_by_path,
)
from openjiuwen.core.common.logging import workflow_logger
from pydantic import ValidationError

from agent_runtime.serve.execution_registry import RegistrationInfo, get_execution_registry
from agent_runtime.serve.apis.run_check import (
    _CODE_AGENT_PERMISSION,
    _CODE_WORKFLOW_PERMISSION,
    _build_error_response,
)
# 注：N2L chat 端点已随 agent_builder 抽离到 studio-builder 镜像（agent_builder/serve/apis/n2l_api.py），
# runtime 不再 import agent_builder.nl_to_agent.nl2（避免 runtime→agent_builder 耦合）。

# 工作流根 Span 在首帧之后才登记；最多缓冲到登记出现。智能体路径不会登记，
# 延长预取只会把首包压到模型首 token 之后，故保持 1 帧。
_PREFETCH_MAX_EVENTS = 8
_AGENT_PREFETCH_EVENTS = 1
_AGENT_IR_MODES = frozenset({"ReAct", "Controller", "PlanExecute"})


def _prefetch_max_events(mode: str) -> int:
    """工作流等待根 Span 登记；ReAct/Controller 只预取首帧。"""
    if mode in _AGENT_IR_MODES:
        return _AGENT_PREFETCH_EVENTS
    return _PREFETCH_MAX_EVENTS


#  全局安全修复：body header 默认不参与可信构造
# 保留/客户 header 出现在 body → 400（拒绝，非忽略）
def _build_runtime_execution_headers(
    platform_headers: dict,
    customer_headers: dict,
) -> dict:
    """构建运行时执行 header — 平台 header + 客户 header 合并"""
    result = {}
    for key, value in (platform_headers or {}).items():
        if value:
            result[key.lower()] = value
    for key, value in (customer_headers or {}).items():
        if value:
            result[key.lower()] = value
    return result



execution_app = APIRouter(tags=["execution_app"])

# Shared runner singletons; created lazily so env vars are loaded.
_workflow_runner: WorkflowRunner | None = None
_react_runner: ReActAgentRunner | None = None
_controller_runner: ControllerRunner | None = None
_DEFAULT = "default"


def _get_workflow_runner() -> WorkflowRunner:
    global _workflow_runner
    if _workflow_runner is None:
        strategy_env = settings.llm.model_config_strategy
        strategy_map = {
            ModelConfigStrategyType.ENV: ModelConfigStrategy.ENV,
            ModelConfigStrategyType.IR: ModelConfigStrategy.IR,
            ModelConfigStrategyType.OBS: ModelConfigStrategy.OBS,
        }
        _workflow_runner = WorkflowRunner(
            api_key=os.environ.get("API_KEY"),
            api_base=os.environ.get("API_BASE"),
            model_strategy=strategy_map.get(strategy_env, ModelConfigStrategy.IR),
        )
    return _workflow_runner


def _get_react_runner() -> ReActAgentRunner:
    global _react_runner
    if _react_runner is None:
        # 确保 model config provider factory 已初始化
        _get_workflow_runner()
        _react_runner = ReActAgentRunner(
            api_key=os.environ.get("API_KEY"),
            api_base=os.environ.get("API_BASE"),
        )
    return _react_runner


def _get_controller_runner() -> ControllerRunner:
    global _controller_runner
    if _controller_runner is None:
        # 确保 model config provider factory 已初始化
        _get_workflow_runner()
        _controller_runner = ControllerRunner(
            api_key=os.environ.get("API_KEY"),
            api_base=os.environ.get("API_BASE"),
        )
    return _controller_runner


def _get_runner_by_type(agent_type: str):
    """根据agent_type返回对应的runner"""
    if agent_type == "ReAct":
        return _get_react_runner()
    if agent_type in ("Controller", "PlanExecute"):
        return _get_controller_runner()
    return _get_workflow_runner()


@execution_app.get("/v1/health", response_class=PlainTextResponse, summary="健康检查")
async def health():
    """Restful API for server health."""
    return (
        settings.health_check.custom_rsp
        if settings.health_check.custom_rsp
        else "the health is good"
    )


@execution_app.post(
    "/v1/orchestration/ir/execute",
    summary="IR 执行（流式/非流式）",
    responses={
        400: {
            "description": "请求体校验失败返回 openjiuwen.12100001 五字段 canonical 错误体",
        }
    },
)
async def ir_execute(req: ExecutionRequest, request: Request):
    """Public IR endpoint: retain the existing SSE/JSON response contract."""
    return await _execute_ir(req, request)


async def execute_ir_events(req: ExecutionRequest, request: Request):
    """Private app_run entry; carries structured events only within this process."""
    return await _execute_ir(req, request, structured_output=True)


async def _execute_ir(req: ExecutionRequest, request: Request, *, structured_output: bool = False):
    """Shared preparation, moderation, prefetch and error handling for both entries."""
    workflow_logger.debug(
        "IR Execute Request - URL: %s %s", request.method, request.url
    )
    workflow_logger.debug(
        "IR Execute Request - Header keys: %s",
        list(request.headers.keys()),
    )
    workflow_logger.debug(
        "IR Execute Request - Query Params: %s",
        json.dumps(dict(request.query_params), ensure_ascii=False),
    )
    workflow_logger.debug(
        "IR Execute Request - Body: %s",
        json.dumps(req.model_dump(mode="json", by_alias=True), ensure_ascii=False),
    )

    # 全局安全修复：禁止 body 覆盖服务器认证/平台协议 Header——
    # 以中间件捕获的服务器 headers（platform + customer）整体覆盖 req.headers，body 携带的 headers 不参与合并
    request_ctx = _request_ctx.get()
    # COM-03 §3.3/§4: entry 点读取 request_id + locale，供异常路径（async_ir_load/首帧前失败）使用
    _entry_rid = request_ctx.request_id or None
    _entry_lang = (
        request_ctx.headers.get("x-language", "zh-cn") if request_ctx.headers else "zh-cn"
    )
    req.headers = _build_runtime_execution_headers(
        platform_headers=request_ctx.platform_headers,
        customer_headers=request_ctx.customer_headers,
    )
    # Profile 启用时服务器覆盖 effective userId（防 body 伪造）
    cfg = get_config()
    if cfg.enabled:
        req.user_id = request_ctx.user_id
    req.params = prepare_params(req)
    req.params.global_variables = {
        "sys": {
            "conversationHistory": req.params.conversation_history,
            "conversationId": req.conversation_id,
            "userId": req.user_id,
            "dialogueCount": req.dialogue_count,
            "currentTime": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "conversationId": req.conversation_id,
        "userId": req.user_id,
    } | req.params.global_variables
    req.params.is_debug = req.headers.get("x-invoke-mode", "").lower() == "debug"

    # 请求级 execution_id：middleware 在 header 缺失/非法时已生成替代值并写入
    # request.state（见 RequestContextMiddleware）；优先取它，保证流式/非流式、
    # 日志与 span 使用同一执行 ID，header/uuid 仅作兜底。
    execution_id = (
        getattr(request.state, "execution_id", None)
        or req.headers.get("x-execution-id", "")
        or str(uuid.uuid4())
    )

    # 只读一次 IR（避免重复读取）
    exec_id = execution_id
    ir_path = req.ir_path
    try:
        ir_json = await async_ir_load(ir_path)
    except Exception as e:
        workflow_logger.error(f"Failed to load IR from {ir_path}: {e}", exc_info=True)
        from agent_runtime.error_contract import factory as _ef
        return _ef.build_json_response(
            _ef.from_internal(e, _entry_rid), _entry_lang)

    mode = (ir_json.get("configs") or {}).get("mode", "workflow")

    # 内容审核：初始化引擎 + 输入审核
    moderation_engine = init_moderation_from_ir(ir_json)
    if moderation_engine:
        is_safe, result = moderation_engine.check_input_query(req.query)
        if not is_safe:
            workflow_logger.info("Input moderation blocked query for execution_id=%s", execution_id)
            return StreamingResponse(
                content=with_event_ids(block_event_generator(result, mode, execution_id)),
                media_type="text/event-stream",
                headers=sse_headers(),
            )

    runner = _get_runner_by_type(mode)

    if req.response_mode == ResponseMode.STREAMING:
        entry_id = getattr(request.state, "instance_id", "")
        # entry_id=执行入口，由 app_run 两个执行端点写入 request.state.instance_id
        # （workflow 执行=workflow_id / agent 执行=agent_id），连同 entry_type
        # （"agent"/"workflow"）经本函数 → stream_response → ExecutionRegistry.register
        # 落 exec/suspend 快照，供终止接口归属校验与回显。单节点/组件调试走
        # component_debug_execute → debug_stream_response，不经注册链路（cancel 对
        # 其无感知）。绕过 app_run 直调 ir_execute 时为空串：归属校验静默退化，
        # 记 warning 保证可观测（检视意见：入口校验依赖 instance_id 注入）。
        if not entry_id:
            workflow_logger.warning(
                "ir_execute without entry_id: request.state.instance_id not set "
                "(bypassed app_run endpoints?), cancel with entry query "
                "(agent_id/workflow_id) will be rejected 403 as no entry to "
                "compare, conv=%s",
                req.conversation_id,
            )
        # COM-03 §3: 首帧预取——在 HTTP commit 前确认 runner 能产出首事件。
        # 预取失败→HTTP error;成功→组合首事件+剩余流交 StreamingResponse。
        from agent_runtime.error_contract import factory as error_factory

        gen = stream_response(
            req, execution_id, runner, moderation_engine,
            env_scope=_env_scope_of(request),
            entry=StreamEntryContext(
                entry_id=entry_id,
                project_id=getattr(request.state, "project_id", ""),
                entry_type=getattr(request.state, "entry_type", ""),
            ),
            structured_output=structured_output,
        )
        # issue 1754：仅工作流路径延长预取，等待层根 Span 登记后再提交响应头。
        # ReAct/Controller 不会走该登记（Controller 根 Span 在 runner 启动时自行登记），
        # 固定 1 帧，避免把 start/chain 帧压到模型首 token 之后。
        _first_events = []
        _prefetch_limit = _prefetch_max_events(mode)
        try:
            for _ in range(_prefetch_limit):
                _first_events.append(await anext(gen))
                # 根 Span 建立前的帧无法带 trace_id；登记出现即停止预取
                if get_session_trace(req.conversation_id, execution_id):
                    break
        except StopAsyncIteration:
            # 生成器未产出任何事件——空成功流
            if not _first_events:
                return StreamingResponse(content=iter([]), media_type="text/event-stream")
        except Exception as e:
            # COM-03 §3: 首帧前失败 → 标准 HTTP error（HTTP 尚未 commit）
            # P5-R3 Phase 3 决策 A: from_plugin_exception(105015→12100006, 其余→12100004)
            workflow_logger.error(
                f"Pre-fetch first event failed: {type(e).__name__}: {e}", exc_info=True)
            descriptor = error_factory.from_plugin_exception(e, _entry_rid)
            return error_factory.build_json_response(descriptor, _entry_lang)

        prefetched = _prefetched_stream(_first_events, gen)
        # issue 1754：根 Span 在 runner 任务内建立（ContextVar 不跨 task），
        # 按 conversation_id 从进程级登记读取真实 OTel trace_id（头 + SSE 字段）
        conv_id = req.conversation_id
        otel_headers = build_otel_trace_headers_for(conv_id, execution_id)
        if structured_output:
            return ExecutionEventStream(
                _inject_otel_ids(prefetched, conv_id, execution_id), headers=otel_headers
            )
        return StreamingResponse(
            content=with_event_ids(_inject_otel_ids(prefetched, conv_id, execution_id)),
            media_type="text/event-stream",
            headers=sse_headers(otel_headers),
        )
    else:
        _blocking_scope = _env_scope_of(request)
        if _supports_kwarg(runner.run_blocking, "env_scope"):
            full_text = await runner.run_blocking(
                req, execution_id, env_scope=_blocking_scope
            )
        else:
            full_text = await runner.run_blocking(req, execution_id)
        now_ms = int(time.time() * 1000)
        conv_id = req.conversation_id
        otel_trace = get_session_trace(conv_id, execution_id)
        trace_id, span_id = (otel_trace[0], otel_trace[1]) if otel_trace else ("", "")
        # 头必须先取：非流式无后续迭代，取完即清理登记（与流式 finally 对称）
        otel_headers = build_otel_trace_headers_for(conv_id, execution_id)
        if conv_id:
            clear_session_trace(conv_id, execution_id)
        return JSONResponse(
            content={
                "event": "done",
                "createdTime": now_ms,
                "executionId": execution_id,
                "otel_trace_id": trace_id,
                "otel_span_id": span_id,
                "data": {"text": full_text},
            },
            headers=otel_headers,
        )


def _resolve_execution_id(request, req) -> str:
    """请求级执行 ID 的唯一来源（issue 1754 复审）。

    中间件已按入站头规范化（非法/缺失则生成）并写入 request.state.execution_id，
    此处以其为准；绕过中间件直接调用时回退入站头，最后兜底生成。同一个值贯穿
    登记、响应头、SSE 帧与清理，避免无 X-Execution-Id 的并发直连出现
    “登记侧用新生成 ID、读取/清理侧用空 ID”而串 trace 或误清他人条目。
    """
    return (
        getattr(request.state, "execution_id", "")
        or req.headers.get("x-execution-id", "")
        or str(uuid.uuid4())
    )


async def _inject_otel_ids(chunks, session_id: str = "", execution_id: str = ""):
    """给 SSE 事件补真实 OTel trace_id/span_id（与响应头同源，issue 1754）。

    首帧预取时根 Span 可能尚未建立，按帧实时读取登记表，出现即补；
    流结束（含异常/取消）在 finally 清理登记，避免进程级表残留。
    """
    try:
        async for chunk in chunks:
            otel_trace = get_session_trace(session_id, execution_id) if session_id else None
            trace_id, span_id = (otel_trace[0], otel_trace[1]) if otel_trace else ("", "")
            if not trace_id:
                yield chunk
                continue
            if isinstance(chunk, dict):
                if "event" in chunk or "data" in chunk:
                    chunk.setdefault("otel_trace_id", trace_id)
                    chunk.setdefault("otel_span_id", span_id)
                yield chunk
                continue
            if isinstance(chunk, (bytes, bytearray)):
                try:
                    text = bytes(chunk).decode("utf-8")
                    if text.startswith("data: "):
                        payload = json.loads(text[6:].strip())
                        if isinstance(payload, dict):
                            payload.setdefault("otel_trace_id", trace_id)
                            payload.setdefault("otel_span_id", span_id)
                            frame = json.dumps(payload, ensure_ascii=False)
                            yield ("data: " + frame + chr(10) + chr(10)).encode("utf-8")
                            continue
                except Exception:  # noqa: BLE001 - 非 JSON 帧原样透传
                    pass
            yield chunk
    finally:
        if session_id:
            clear_session_trace(session_id, execution_id)


def _supports_kwarg(func, name: str) -> bool:
    """目标可调用是否接收指定关键字（含 **kwargs）。

    issue 1755 复审：runner 可能是测试替身或第三方实现，未必同步新增
    env_scope 形参；按能力传参可避免 TypeError 把整条流打成 error 帧。
    """
    import inspect as _inspect

    target = getattr(func, "__func__", func)
    try:
        params = _inspect.signature(target).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(p.kind is _inspect.Parameter.VAR_KEYWORD for p in params.values())


def _env_scope_of(request) -> dict:
    """请求级环境作用域（issue 1755）：request.state 优先，ContextVar 兜底。

    runner 可能在独立 task/线程内创建 tracer 会话，ContextVar 不一定可见，
    故 app_run 入口同时写 request.state；空值不返回（不写占位属性）。
    """
    ctx = _request_ctx.get()
    scope = {}
    for key in ("workspace_id", "environment_id", "project_id"):
        value = getattr(getattr(request, "state", None), key, "") or getattr(ctx, key, "")
        if value:
            scope[key] = str(value)
    # 显式播种到执行上下文：装饰器/会话创建在 runner task 内可直接读取
    from agent_runtime.common.trace_compat import bind_request_env_scope

    bind_request_env_scope(scope)
    return scope


def _stream_event_of(chunk) -> str:
    """识别 SSE chunk 的事件类型，供 stream_response 拦截终态 done(R-20)。

    接受 bytes(SSE 'data: {...}\\n\\n')与 dict(错误流 / 其他 runner)；其他类型或
    解码/解析失败返回 ''(保守不识别 → 该帧按普通帧透传，最坏退化为现状行为)。
    仅读取 event 字段，不重写 chunk。
    """
    if isinstance(chunk, dict):
        return chunk.get("event", "")
    if isinstance(chunk, (bytes, bytearray)):
        try:
            text = bytes(chunk).decode("utf-8")
        except UnicodeDecodeError:
            return ""
        if not text.startswith("data: "):
            return ""
        try:
            payload = json.loads(text[6:].strip())
        except json.JSONDecodeError:
            return ""
        return payload.get("event", "") if isinstance(payload, dict) else ""
    return ""


def _serialize_stream_chunk(chunk):
    """保持 bytes/bytearray 原样输出，dict 序列化为 SSE 帧；不重写非 done 的普通帧。"""
    if isinstance(chunk, (bytes, bytearray)):
        return bytes(chunk)
    return f"data: {json.dumps(chunk, ensure_ascii=False, default=execution_json_default)}\n\n"


def _fallback_terminal_payload(execution_id: str) -> dict:
    """Construct the fallback terminal event without choosing a transport."""
    return {
        "event": "done",
        "data": {},
        "index": 0,
        "executionId": execution_id,
        "createdTime": int(time.time() * 1000),
    }


def _fallback_terminal_done(execution_id: str) -> str:
    """Keep the public SSE fallback format unchanged."""
    return _serialize_stream_chunk(_fallback_terminal_payload(execution_id))


async def _prefetched_stream(_first, _gen):
    """COM-03 §3: 预取包装生成器——先输出已预取事件,再透传剩余。

    finally 中安全关闭原生成器,防止客户端取消/发送失败时泄漏。
    """
    try:
        if isinstance(_first, (list, tuple)):
            for _item in _first:
                yield _item
        else:
            yield _first
        async for chunk in _gen:
            yield chunk
    finally:
        with anyio.CancelScope(shield=True):
            try:
                await _gen.aclose()
            except Exception:
                workflow_logger.warning("Failed to close a prefetched execution stream", exc_info=True)


@dataclass
class StreamEntryContext:
    """执行入口上下文（ir_execute 从 request.state 注入，注册归属数据源）。

    entry_id：执行智能体时=agent_id、执行工作流时=workflow_id（request.state.instance_id）；
    project_id：执行端点路径 project（request.state.project_id，与 cancel 校验同口径）；
    entry_type：入口类型 "agent"/"workflow"（request.state.entry_type，注册随快照
    落 Redis，cancel 响应按此选择回显 key）。
    """

    entry_id: str = ""
    project_id: str = ""
    entry_type: str = ""


async def stream_response(
    req: ExecutionRequest,
    execution_id: str,
    runner,
    moderation_engine=None,
    entry: Optional[StreamEntryContext] = None,
    *,
    structured_output: bool = False,
    env_scope: Optional[dict] = None,
):
    """
    透传 OutputSchema 格式
    输出格式: data: {"type": "end node stream", "index": 0, "payload": {"response": "text"}}\n\n

    审核层：在 dict 层插入 apply_stream_moderation()，对 message/message_end 事件的
    think/answer 做内容审核。事件包装层（未来）将作为另一个 generator wrapper 插入。

    终态 done 幂等(R-20，策略 A)：Controller 的 run_streaming 正常流产 SSE bytes，且自发一个
    带答案的 done#1(位于 task_end 之前，非末尾)。本方法吸收 runner 的 done，延迟到整个流结束
    时发送唯一一个 done，保证"唯一 + 末尾"。必须原样保留 runner done 的 payload——studio-runtime
    的 processOnControllerDoneMessage 消费 done.data.answer 写入会话消息(getMessages →
    updateConversation)，清空会导致本轮助手答案不入会话历史、第二轮上下文缺失；故仅当 runner
    未发 done 时才构造空兜底。

    执行注册（终止接口数据源）：开头注册 current_task + 归属四元组到 ExecutionRegistry
    （agent_id=entry.entry_id、project 优先 entry.project_id，均由 ir_execute 从
    request.state 注入：执行智能体时 entry_id=agent_id、执行工作流时=workflow_id）；
    finally 关闭所属迭代器并注销，自然结束/异常/被取消三路径均无残留。
    运行中被取消时本生成器被 task.cancel() 掐断，末尾无 done（无 done 即中止约定）。
    """
    execution_id = execution_id or str(uuid.uuid4())
    registry = get_execution_registry()
    entry_task = asyncio.current_task()
    entry = entry or StreamEntryContext()
    # COM-03 §6.2: 流中异常 → SSE error 帧（经统一 builder + guard 唯一终态控制）
    from agent_runtime.error_contract.factory import build_sse_error_event
    from agent_runtime.error_contract.stream_state import SseTerminalGuard
    _sse_guard = SseTerminalGuard()
    _sse_guard.begin_streaming()
    _stream_started = False
    raw_gen = moderated_gen = None
    try:
        _ctx = _request_ctx.get()
    except LookupError:
        _ctx = None
    # COM-03 §3.2: request_id 从 COM-05 已校验的请求上下文读取,不用 execution_id 兜底
    _request_id = (_ctx.request_id if _ctx else "") or "unknown"
    _locale = (_ctx.headers.get("x-language", "zh-cn") if _ctx and _ctx.headers else "zh-cn")
    try:
        # 新执行开始：先清旧挂起归属快照（必须在 register 重写之前——否则清掉的是
        # 本次刚写的；旧快照残留会使会话结束后的 cancel 按过期归属误置位）
        try:
            await registry.clear_suspension(req.conversation_id)
        except Exception as clear_susp_err:  # noqa: BLE001 防御性清理，失败不阻断
            workflow_logger.warning(
                "Failed to clear stale suspension snapshot before register: conv=%s, %s",
                req.conversation_id,
                clear_susp_err,
            )
        # 注册 project 优先取执行端点注入的路径 project_id（ir_execute 从
        # request.state 传入，与 cancel 的路径校验同口径）；无注入时回退 token 解析值
        register_project_id = entry.project_id or (
            _ctx.project_id if _ctx is not None else ""
        )
        await registry.register(
            req.conversation_id,
            entry_task,
            execution_id,
            info=RegistrationInfo(
                project_id=register_project_id,
                agent_id=entry.entry_id,
                user_id=(_ctx.user_id if _ctx is not None else ""),
                entry_type=entry.entry_type,
            ),
        )
        pending_done = None  # 暂存 runner 自发的首个 done(Controller done#1 / 异常 except done)

        if _supports_kwarg(runner.run_streaming, "env_scope"):
            raw_gen = runner.run_streaming(req, execution_id, env_scope=env_scope)
        else:
            raw_gen = runner.run_streaming(req, execution_id)
        moderated_gen = apply_stream_moderation(raw_gen, moderation_engine) if moderation_engine else raw_gen

        async for chunk in moderated_gen:
            if chunk is None:
                continue
            if _stream_event_of(chunk) == "done":
                # 拦截 runner 的 done，延迟到流末尾发送(出现多个 done 时保留第一个)
                if pending_done is None:
                    pending_done = chunk
                continue
            # 非 done 事件原样透传：bytes/bytearray 不重写，dict 序列化
            # COM-03 §3.3: _stream_started 只在对外 yield 前置 True（pending done 不算对外开始）
            _stream_started = True
            if structured_output and isinstance(chunk, dict):
                yield copy_json_event(chunk)
            else:
                yield _serialize_stream_chunk(chunk)

        # 流末尾：发送唯一一个终态 done —— 有 runner done 则原样保留其 payload，否则空兜底
        if pending_done is not None:
            yield (copy_json_event(pending_done)
                   if structured_output and isinstance(pending_done, dict)
                   else _serialize_stream_chunk(pending_done))
        else:
            yield (_fallback_terminal_payload(execution_id)
                   if structured_output else _fallback_terminal_done(execution_id))
    except Exception as e:
        # COM-03 §3.2: 流中异常 → SSE error 帧（guard 原子抢占终态,只有赢家产出）
        if _stream_started:
            # 首帧后失败——只记一次完整栈,发 SSE error
            workflow_logger.error(
                f"Stream failure: {type(e).__name__}: {e}", exc_info=True)
            error_event = build_sse_error_event(
                _request_id, e, _locale, _sse_guard)
            if error_event:
                yield error_event
            return  # error 是唯一终态——不再 yield done
        else:
            # 首帧前失败——不记日志,由 endpoint 首帧预取的 except 统一记录 + HTTP error
            raise
    finally:
        # Closing an outer response must also close the owned runner generators.
        # Cancellation can enter here while awaiting the runner, before the
        # outer EventHandler can shield its own aclose(). Protect this boundary too.
        with anyio.CancelScope(shield=True):
            try:
                for iterator in (moderated_gen, raw_gen if raw_gen is not moderated_gen else None):
                    close = getattr(iterator, "aclose", None)
                    if close is not None:
                        try:
                            await close()
                        except Exception:
                            workflow_logger.warning("Failed to close an execution iterator", exc_info=True)
            finally:
                await registry.unregister(req.conversation_id, task=entry_task)


@dataclass
class CancelCheckContext:
    """cancel 归属校验上下文：路径 project + 可选入口 query（G.FNM.03 参数封装）。"""

    project_id: str
    agent_id: str = ""
    workflow_id: str = ""


def _permission_code_of(snapshot: dict, ctx: CancelCheckContext) -> str:
    """403 码表按被取消执行的实际入口类型选，与执行侧 run_check 的 is_agent 同口径。

    旧快照 entry_type 为空（execution_registry 里的兼容窗口）时按调用方入参兜底，
    此时行为与分入口前的旧实现一致。
    """
    entry_type = (snapshot or {}).get("entry_type", "")
    if entry_type == "workflow":
        return _CODE_WORKFLOW_PERMISSION
    if entry_type == "agent":
        return _CODE_AGENT_PERMISSION
    return _CODE_AGENT_PERMISSION if ctx.agent_id else _CODE_WORKFLOW_PERMISSION


def _entry_mismatch(snapshot: dict, ctx: CancelCheckContext) -> bool:
    """调用方带了入口参数时，与快照里的入口 ID 比对（不带则不校验）。"""
    provided_entry = ctx.agent_id or ctx.workflow_id
    return bool(provided_entry) and snapshot.get("agent_id") != provided_entry


async def _check_before_cancel(
    registration: dict,
    ctx: CancelCheckContext,
    language: str,
):
    """终止接口运行时归属校验（与执行接口 run_check"项目匹配 403"同规格）。

    路径 project_id 强校验恒在；可选 query agent_id/workflow_id 提供任一则做入口级
    校验（与 exec:{conv} 注册记录的 agent_id 字段比对）。不匹配返回 403 ErrorRsp
    （403 时取消标记不置位——本函数只读不写）；无在飞注册记录幂等放行返回 None。
    403 错误码按快照的 entry_type 选（agent→02101016、workflow→02201020）；
    旧快照未标注类型时按调用方入参兜底。

    registration 由调用方读取后传入（只读一次复用，消除校验后重读的 TOCTOU 窗口）。
    """
    if not registration:
        return None  # 无在飞记录：幂等放行（US9）；是否置位由调用方按挂起态决定
    project_mismatch = registration.get("project_id") != ctx.project_id
    if project_mismatch or _entry_mismatch(registration, ctx):
        workflow_logger.info(
            "Cancel forbidden: provided_entry=%s registered_project=%s",
            ctx.agent_id or ctx.workflow_id,
            registration.get("project_id"),
        )
        return _build_error_response(403, _permission_code_of(registration, ctx), language)
    return None


def _entry_echo_field(
    snapshot: dict, agent_id: str = "", workflow_id: str = ""
) -> dict:
    """cancel 响应的入口资源回显字段（契约 v0.7，按类型互斥单 key）。

    有快照（exec 注册或 suspend 快照）时按快照 entry_type 选 key：
    workflow → {"workflow_id": 入口ID}；agent/无标注（旧快照兼容窗口 ≤1h，
    退回 v0.6 单字段行为）→ {"agent_id": 入口ID}。无快照（无痕）时按调用方
    携带的入口参数回显对应 key（带 workflow_id→workflow_id；带 agent_id 或
    都不带→agent_id）。快照 hash 存储字段名仍为 agent_id（存入口 ID），仅展示
    层按类型换 key，归属校验逻辑不受影响。
    """
    if snapshot:
        entry_id = snapshot.get("agent_id") or agent_id or workflow_id
        if snapshot.get("entry_type") == "workflow":
            return {"workflow_id": entry_id}
        return {"agent_id": entry_id}
    if workflow_id and not agent_id:
        return {"workflow_id": workflow_id}
    return {"agent_id": agent_id or workflow_id}


@execution_app.post("/v1/{project_id}/conversations/{conversation_id}/cancel")
async def cancel_execution(
    request: Request,
    project_id: str,
    conversation_id: str,
    agent_id: str = "",
    workflow_id: str = "",
):
    """执行终止端点（工作流/多智能体/单智能体三类合并 1 接口，定位主键 conversation_id）。

    归属校验（_check_before_cancel）→ 置协作式取消标记（所有实例可见，幂等 TTL）
    + runtime:cancel 频道广播（持有实例本地 task.cancel 尽力即时）→ 200 五字段
    （入口字段按执行类型互斥单 key 回显，契约 v0.7：工作流执行→workflow_id、
    智能体执行→agent_id、无痕时按调用方携带的入口参数回显）。
    cancelled=取消标记真实置位时 true；会话无任何痕迹（从未执行/打错会话 ID/
    快照过期）时 false 且 message 明示，防调用方把"打错 ID"误判为终止成功；
    running=调用时是否检测到在飞执行（仅参考，false 覆盖无在飞/已挂起/已结束，
    不视为失败）。
    运行中被终止的原 SSE 流末尾无 done（无 done 即中止，零改动约定）。
    """
    language = request.headers.get("x-language", "zh-cn")
    registry = get_execution_registry()

    # registration 只读一次：校验与回显/置位复用同一份，消除"校验后再读"的
    # TOCTOU 窗口（两次读取间注册被替换时会绕过已完成的归属校验）
    registration = await registry.get_registration(conversation_id)
    forbidden_response = await _check_before_cancel(
        registration,
        CancelCheckContext(project_id=project_id, agent_id=agent_id, workflow_id=workflow_id),
        language,
    )
    if forbidden_response is not None:
        return forbidden_response

    running = bool(registration)  # 是否检测到在飞执行（仅参考信息）
    suspension = {}
    if not running:
        # 无在飞注册（从未执行/已结束/已挂起注销）：凭挂起归属快照 suspend:{conv}
        # 校验归属后才置位。仅靠"知道 conversation_id"不得跨项目终止他人挂起会话
        # （suspend 快照在 register 时写入、不随注销删除，覆盖 workflow 与 agent
        # 两类挂起；新执行开始时顺带清理并随 register 重写）
        suspension = await registry.get_suspension(conversation_id)
        if not suspension:
            # 无快照=从未执行或已彻底结束（打错会话 ID 也在此列）：幂等放行但绝不写
            # 标记（无意义取消不留痕）。cancelled=false + message 明示"会话不存在，
            # 未做任何终止"——防止调用方把打错 ID 的 200 误判为终止成功（cancelled=true
            # 仅在标记真实置位时返回，三分语义：置位生效 / 无事发生 / 403 无权限）
            workflow_logger.info(
                "Cancel accepted as no-op: no in-flight registration and no "
                "suspension snapshot, conv=%s",
                conversation_id,
            )
            return JSONResponse(
                status_code=200,
                content={
                    **_entry_echo_field({}, agent_id, workflow_id),
                    "conversation_id": conversation_id,
                    "cancelled": False,
                    "running": False,
                    "message": "conversation not found, nothing cancelled",
                },
            )
        # 挂起态归属校验（与在飞校验同规格）：路径 project 强校验 + 可选入口级校验
        suspension_ctx = CancelCheckContext(
            project_id=project_id, agent_id=agent_id, workflow_id=workflow_id
        )
        project_mismatch = suspension.get("project_id") != project_id
        if project_mismatch or _entry_mismatch(suspension, suspension_ctx):
            workflow_logger.info(
                "Cancel forbidden on suspended session: conv=%s caller_project=%s "
                "suspended_project=%s provided_entry=%s suspended_entry=%s",
                conversation_id,
                project_id,
                suspension.get("project_id"),
                agent_id or workflow_id,
                suspension.get("agent_id"),
            )
            return _build_error_response(
                403, _permission_code_of(suspension, suspension_ctx), language
            )
    await registry.mark_cancelled(conversation_id)
    # 入口回显源：在飞取 exec 注册；无在飞（挂起/已结束≤1h）取 suspend 快照——
    # 此前仅读 registration，挂起/已结束场景入口 ID 丢失回显为空串（缺陷修复）
    echo_snapshot = registration if running else suspension
    return JSONResponse(
        status_code=200,
        content={
            **_entry_echo_field(echo_snapshot, agent_id, workflow_id),
            "conversation_id": conversation_id,
            "cancelled": True,
            "running": running,
            "message": "cancel signal accepted",
        },
    )


@execution_app.post("/v1/orchestration/ir/component/{component_id}/execute", summary="单组件调试执行")
async def component_debug_execute(component_id: str, req_json: dict, request: Request):
    """单组件调试端点（：与普通执行一致 — body 安全 + effective userId 服务器覆盖）"""
    try:
        req = ComponentDebugRequest.model_validate(req_json)
        # 禁止 body 覆盖服务器认证/平台协议 Header（与 ir_execute 同规则：服务器 headers 整体覆盖）
        request_ctx = _request_ctx.get()
        req.headers = _build_runtime_execution_headers(
            platform_headers=request_ctx.platform_headers,
            customer_headers=request_ctx.customer_headers,
        )
        # Profile 启用时服务器覆盖 effective userId（防 body 伪造）
        cfg = get_config()
        if cfg.enabled:
            req.user_id = request_ctx.user_id
        req.params = prepare_params(req)
        req.params.global_variables = {
            "sys": {
                "conversationHistory": req.params.conversation_history,
                "conversationId": req.conversation_id,
                "userId": req.user_id,
            },
            "conversationId": req.conversation_id,
            "userId": req.user_id,
        } | req.params.global_variables
    except ValidationError as e:
        return JSONResponse(
            status_code=400,
            content={"error": "validation_failed", "details": str(e)},
        )

    execution_id = getattr(request.state, "execution_id", None) or str(uuid.uuid4())
    runner = _get_workflow_runner()

    return StreamingResponse(
        content=with_event_ids(
            debug_stream_response(req, component_id, execution_id, runner)
        ),
        media_type="text/event-stream",
        headers=sse_headers(),
    )


async def debug_stream_response(
    req: ComponentDebugRequest,
    component_id: str,
    execution_id: str,
    runner: WorkflowRunner,
):
    """单组件调试 SSE 流"""
    async for chunk in runner.run_debug_streaming(req, component_id, execution_id):
        yield _serialize_stream_chunk(chunk)


def prepare_params(req: Union[ExecutionRequest, ComponentDebugRequest]):
    """
    格式化请求参数并将请求头中的信息添加到参数中。

    此函数用于处理请求参数，特别是插件配置部分。它将请求头中的信息合并到插件配置中，并返回处理后的参数。

    Args:
        req (Union[ExecutionRequest, ComponentDebugRequest]): 执行请求或组件执行请求对象，包含请求参数和请求头。

    Returns:
        ExecutionParams 或 ComponentParams: 处理后的请求参数，包含更新后的插件配置。

    Raises:
        无特定异常抛出。

    Notes:
        - 函数首先创建请求参数的深拷贝以避免修改原始参数。
        - 将请求头中的信息转换为小写，并合并到每个插件配置中。
        - 如果请求中没有插件配置，则至少为默认配置添加请求头信息。
    """
    params = deepcopy(req.params)

    # 处理插件鉴权信息，需要将请求头中所带的信息加入params
    headers_dict = {key.lower(): value for key, value in dict(req.headers).items()}
    prepared_plugin_configs = {}
    if req.params.plugin_configs:
        for plugin_config in req.params.plugin_configs:
            prepared_plugin_configs[plugin_config.plugin_id] = {
                **headers_dict,
                **plugin_config.config,
            }
    prepared_plugin_configs[_DEFAULT] = {**headers_dict}
    params.plugin_configs = prepared_plugin_configs

    return params


async def _load_ir_json(ir_path: str) -> dict:
    """从对象存储读取 IR JSON，返回解析后的 dict

    ir_runner 只做 dict → workflow；存储读取由 Runner 编排。
    """
    provider = get_storage_provider()
    try:
        ir_json_str = await provider.get_content(ir_path)
    except (StorageConfigError, StorageReadError) as e:
        workflow_logger.error(f"Failed to read IR file from storage: {ir_path}, {e}")
        raise IRBuildException(
            f"Failed to read IR file from storage: {ir_path}, {e}"
        ) from e

    try:
        return json.loads(ir_json_str)
    except json.JSONDecodeError as e:
        workflow_logger.error(f"IR file JSON format error: {ir_path}, {e}")
        raise IRBuildException(f"IR file JSON format error: {ir_path}, {e}") from e


@execution_app.delete("/v1/orchestration/ir/execute", summary="删除执行实例")
async def delete_ir_execution_instance(req: DeleteExecutionInstanceRequest):
    """
    Restful API for delete Agent instance and Workflow instance by conversationId.
    """
    try:
        await AsyncStateManager().delete_state(key=req.conversation_id)
        # 清除 WorkFlow spec缓存 + 静态图实例缓存（内存卫生，非正确性需要）
        if req.ir_path:
            await cache_workflow_queue.apop(req.ir_path)
            await evict_workflow_instances_by_path(req.ir_path)
    except JiuWenBaseException:
        raise
    except Exception as e:
        workflow_logger.error("delete state failed: %s", e, exc_info=True)
        raise JiuWenBaseException(
            error_code=StatusCode.WORKFLOW_EXECUTE_ERROR.code,
            message=f"delete state error: {e}",
        ) from e
    return {
        "code": StatusCode.SUCCESS.code,
        "message": StatusCode.SUCCESS.errmsg,
    }


# 注：N2L chat 端点（/v1/{project_id}/{agent_type}/generator/conversations/{cid}/chat）
# 已随 agent_builder 抽离到 studio-builder 镜像（agent_builder/serve/apis/n2l_api.py）。


# ── Additional Questions (追问) ──────────────────────────────────────
_additional_questions_service: AdditionalQuestionsService | None = None


def _get_additional_questions_service() -> AdditionalQuestionsService:
    global _additional_questions_service
    if _additional_questions_service is None:
        _additional_questions_service = AdditionalQuestionsService()
    return _additional_questions_service


@execution_app.post(
    "/v1/{project_id}/agents/{agent_id}/conversations/{conversation_id}/additional-questions",
    summary="生成追问（智能体场景）",
    response_model=AdditionalQuestionsResponse,
)
async def agent_additional_questions(
    project_id: str,
    agent_id: str,
    conversation_id: str,
    workspace_id: str = Query(...),
    req: AdditionalQuestionsRequest = Body(...),
):
    """自动生成追问（Agent 场景）。"""
    ctx = AdditionalQuestionsContext(
        resource_type="agent",
        resource_id=agent_id,
        project_id=project_id,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
    )
    return await _handle_additional_questions(ctx=ctx, req=req)


@execution_app.post(
    "/v1/{project_id}/workflows/{workflow_id}/conversations/{conversation_id}/additional-questions",
    summary="生成追问（工作流场景）",
    response_model=AdditionalQuestionsResponse,
)
async def workflow_additional_questions(
    project_id: str,
    workflow_id: str,
    conversation_id: str,
    workspace_id: str = Query(...),
    req: AdditionalQuestionsRequest = Body(...),
):
    """自动生成追问（Workflow 场景）。"""
    ctx = AdditionalQuestionsContext(
        resource_type="workflow",
        resource_id=workflow_id,
        project_id=project_id,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
    )
    return await _handle_additional_questions(ctx=ctx, req=req)


async def _handle_additional_questions(
    ctx: AdditionalQuestionsContext,
    req: AdditionalQuestionsRequest,
):
    """追问接口统一处理入口 — 解析请求、调用 Service、返回响应。"""
    workflow_logger.debug(
        "Additional questions request: resource_type=%s, resource_id=%s, "
        "conversation_id=%s, workspace_id=%s",
        ctx.resource_type, ctx.resource_id, ctx.conversation_id, ctx.workspace_id,
    )
    service = _get_additional_questions_service()
    try:
        from agent_runtime.context.request_context import _request_ctx
        req_ctx = _request_ctx.get()
        headers = req_ctx.headers if req_ctx else {}
        result = await service.generate(
            ctx=ctx,
            request=req,
            headers=headers,
        )
        return result
    except JiuWenBaseException as e:
        workflow_logger.error(
            "Additional questions error: code=%s, message=%s",
            e.error_code, e.message,
        )
        return JSONResponse(
            status_code=400,
            content={"code": e.error_code, "message": e.message},
        )
    except Exception as e:
        workflow_logger.error(
            "Unexpected error in additional questions: %s", e, exc_info=True,
        )
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "details": str(e)},
        )


# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
A2A JSON-RPC service face — exposes low-code published agents/workflows
to high-code callers via the A2A (Agent-to-Agent) protocol.

Endpoints:
  POST /a2a                           — JSON-RPC entry point (SendMessage / SendStreamingMessage)
  GET  /.well-known/agent-card.json   — Agent Card (reads from Redis)
  GET  /a2a/agents/{agent_id}/card    — Per-agent card

This module performs **protocol translation only** — it does NOT modify
the IR execution chain or node semantics.
"""

import hmac
import json
import logging
import os
import uuid

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from openjiuwen.core.common.logging import workflow_logger
from redis_spi import accessor

from agent_runtime.serve.a2a.error_codes import make_rpc_error, A2aErrorCode
from agent_runtime.serve.a2a.context_mapper import resolve_conversation_id
from agent_runtime.serve.a2a.event_mapper import A2aEventMapper
from agent_runtime.serve.apis.orchestration import execute_ir_events
from agent_runtime.serve.apis.app_run import (
    _load_conversation_data,
    _resolve_env_scope,
    build_agent_ir_path,
    build_workflow_ir_path,
)
from agent_runtime.serve.apis.run_check import (
    RunCheckContext,
    check_before_agent_run,
    check_before_workflow_run,
)
from agent_runtime.common.env_variables_loader import _SECRET_ENV_KEYS_KEY, load_environment_variables
from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache
from agent_runtime.serve.execution_events import ExecutionEventStream
from agent_runtime.schemas.orchestration_mgr import (
    ExecutionRequest,
    ExecutionParams,
    ResponseMode,
)
from agent_runtime.context.request_context import _request_ctx

a2a_app = APIRouter(tags=["a2a"])

# 模块级 logger：走 root handler，直接输出到 stdout（runtime_py.log 可见）
_logger = logging.getLogger(__name__)

A2A_ENDPOINT = "/a2a"
WELL_KNOWN_PATH = "/.well-known/agent-card.json"

# 工作流形态的 appType（chat/task 为工作流子类型，IR 同样存放在 workflow/ir 下）
_WORKFLOW_APP_TYPES = frozenset({"WORKFLOW", "workflow", "CHAT", "chat", "TASK", "task"})
_AGENT_CARD_KEY_PREFIX = "a2a:agent-card:"
_A2A_AUTH_TOKEN = os.getenv("A2A_AUTH_TOKEN", "").strip()


def _validate_a2a_auth(request: Request) -> bool:
    """Validate A2A auth token. Fail closed when token not configured."""
    if not _A2A_AUTH_TOKEN:
        return False  # fail closed — A2A_AUTH_TOKEN must be set when A2A is enabled
    # 网关转发时不透传 Authorization，而是改名为 x-origin-authorization（FEAT-100 L2 §2.6）；
    # 两个头任一携带合法 Bearer token 即通过，避免中间层注入的非 A2A Authorization 遮蔽改名头
    for name in ("Authorization", "x-origin-authorization"):
        auth_header = request.headers.get(name, "")
        if auth_header.startswith("Bearer "):
            # 常量时间比较，避免普通字符串比较的时序侧信道
            if hmac.compare_digest(auth_header[7:].encode("utf-8"), _A2A_AUTH_TOKEN.encode("utf-8")):
                return True
    return False


def _resolve_caller_id(params: dict, request: Request) -> str:
    """解析调用方自声明身份：用于日志，并作为无可信身份来源时的会话命名空间兜底。

    A2A 当前使用单一共享 Token 鉴权，自声明身份无法校验，仅在网关未注入用户、也没有
    平台登录态时用作 owner_id 隔离命名空间（与基线行为一致），不作鉴权依据。
    优先级：params.metadata.callerId / caller_id / userId / user_id → 请求头 X-A2A-Caller-Id。
    未声明时返回 "anonymous"。
    """
    meta = params.get("metadata") if isinstance(params, dict) else None
    if isinstance(meta, dict):
        for key in ("callerId", "caller_id", "userId", "user_id"):
            value = meta.get(key)
            if isinstance(value, (str, int)) and str(value).strip():
                return str(value).strip()
    header_value = request.headers.get("x-a2a-caller-id", "")
    if header_value.strip():
        return header_value.strip()
    return "anonymous"


def _resolve_owner_id(params: dict, request: Request) -> str:
    """解析会话（contextId）归属 owner_id，只接受可归因的身份来源。

    不能直接使用 _request_ctx.get().user_id：RequestContextMiddleware 对 POST 请求在
    没有 X-Auth-Token / AGENT_SID 时会把 user_id 兜底为请求体顶层 userId 或 DEFAULT_USER
    （testUser），二者都不是可信身份——前者调用方可控，后者让所有调用方共享同一命名空间。
    优先级：
      1. 网关注入的 x-user-id（网关已鉴权；降级模式下为未校验值，与共享 Token 模型等价）
      2. X-Auth-Token / AGENT_SID cookie 中的 userId（平台登录态，格式 userId|projectId）
      3. 调用方自声明 metadata.callerId（见 _resolve_caller_id）
    都没有时返回 "anonymous"。
    """
    gateway_user = request.headers.get("x-user-id", "").strip()
    if gateway_user:
        return gateway_user
    auth_token = request.headers.get("x-auth-token", "").strip()
    if not auth_token:
        for cookie_part in request.headers.get("cookie", "").split(";"):
            cookie_part = cookie_part.strip()
            if cookie_part.startswith("AGENT_SID="):
                auth_token = cookie_part.split("=", 1)[1].strip()
                break
    if auth_token and "|" in auth_token:
        user = auth_token.split("|", 1)[0].strip()
        if user:
            return user
    return _resolve_caller_id(params, request)


def _frame_artifact_text(frame: dict) -> str:
    """取帧 artifact.parts 中的全部文本（MESSAGE 帧携带的是增量分片）。"""
    payload = frame.get("result") or frame.get("params") or {}
    artifact = payload.get("artifact") or {}
    return "".join(
        p["text"] for p in (artifact.get("parts") or []) if isinstance(p, dict) and p.get("text")
    )


def _merge_terminal_text(accumulated: str, terminal_text: str) -> str:
    """终态帧自带文本时与已累加的中间分片对账，避免丢字或重复。"""
    if not accumulated or not terminal_text:
        return accumulated or terminal_text
    if accumulated in terminal_text:
        return terminal_text  # done 携带完整答案
    if accumulated.endswith(terminal_text):
        return accumulated  # done 重复携带最后一个分片
    return accumulated + terminal_text  # done 携带新的尾部分片


def _reconcile_terminal_frame(frame: dict, accumulated: str) -> dict:
    """COMPLETED 终态帧的 artifact 文本与中间累加文本对账（原地修改并返回）。"""
    if not accumulated or "id" not in frame:
        return frame
    payload = frame.get("result") or frame.get("params") or {}
    if payload.get("error") is not None:
        return frame
    status = payload.get("status")
    if isinstance(status, dict):
        status = status.get("state")
    if status is not None and str(status).lower() != "completed":
        return frame
    artifact = payload.get("artifact") or {}
    for part in artifact.get("parts") or []:
        if isinstance(part, dict) and part.get("text"):
            part["text"] = _merge_terminal_text(accumulated, part["text"])
            break
    return frame


def _parse_stream_event(chunk) -> dict | None:
    """将 ExecutionEventStream 产出的事件统一解析为 dict。

    runner 可能产出 dict（结构化事件/错误流），也可能产出 SSE bytes/str
    （ControllerRunner 多智能体路径经 structured_output 透传的是 SSE 帧），
    后者需解码并剥去 SSE 帧头后按 JSON 解析；无法解析的帧返回 None（跳过）。
    """
    if isinstance(chunk, dict):
        return chunk
    if isinstance(chunk, (bytes, bytearray)):
        try:
            text = bytes(chunk).decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(chunk, str):
        text = chunk
    else:
        return None
    if text.startswith("data:"):
        text = text[5:].lstrip()
    try:
        event = json.loads(text.strip())
    except json.JSONDecodeError:
        return None
    return event if isinstance(event, dict) else None


# ── JSON-RPC entry point ──────────────────────────────────────────────

@a2a_app.post(A2A_ENDPOINT)
async def handle_a2a(
    request: Request,
    agent_id: str = Query(default=None, description="目标智能体/工作流ID"),
):
    """A2A JSON-RPC 2.0 entry point.

    Supports methods:
      - SendMessage          → sync JSON-RPC response
      - SendStreamingMessage → SSE stream of JSON-RPC frames
    """
    # 1. Parse JSON-RPC body
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            make_rpc_error(A2aErrorCode.INVALID_PARAMS, "Invalid JSON body", None)
        )

    if not isinstance(body, dict):
        return JSONResponse(
            make_rpc_error(A2aErrorCode.INVALID_PARAMS, "Request body must be a JSON object", None)
        )

    request_id = body.get("id")
    method = body.get("method", "")

    # Auth check（fail-closed：未配置 A2A_AUTH_TOKEN 或校验不通过一律拒绝）
    if not _validate_a2a_auth(request):
        return JSONResponse(
            make_rpc_error(A2aErrorCode.UNAUTHORIZED, "Unauthorized: invalid or missing auth token", request_id)
        )

    # 2. Validate method
    if method not in ("SendMessage", "SendStreamingMessage"):
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.METHOD_NOT_FOUND,
                f"Method not supported: {method}",
                request_id,
            )
        )

    # 3. Extract params and message
    params = body.get("params", {})
    if not isinstance(params, dict):
        params = {}
    message = params.get("message", {})
    if not isinstance(message, dict) or not message:
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INVALID_PARAMS,
                "Missing 'message' in params",
                request_id,
            )
        )

    # 4. Resolve agent_id (query param → params.agentId → params.metadata.agentId → error)
    #     三处声明必须一致：不一致时拒绝，避免静默按优先级取值导致路由到非预期应用
    metadata = params.get("metadata", {})
    if not isinstance(metadata, dict):
        metadata = {}
    declared_agent_ids = {
        str(value).strip()
        for value in (agent_id, params.get("agentId"), metadata.get("agentId"))
        if isinstance(value, (str, int)) and str(value).strip()
    }
    if len(declared_agent_ids) > 1:
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INVALID_PARAMS,
                "Conflicting agent_id across query/params/metadata",
                request_id,
            )
        )
    resolved_agent_id = next(iter(declared_agent_ids), "")
    if not resolved_agent_id:
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INVALID_PARAMS,
                "Missing agent_id (provide ?agent_id= query param)",
                request_id,
            )
        )

    # 5. Extract user message text from params.message.parts[].text
    parts = message.get("parts") or []
    if not isinstance(parts, list):
        return JSONResponse(
            make_rpc_error(A2aErrorCode.INVALID_PARAMS, "'parts' must be a list", request_id)
        )
    text_parts = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        # A2A 规范字段为 kind，兼容历史调用方使用的 type
        if (part.get("kind") or part.get("type")) == "text" and part.get("text"):
            if isinstance(part["text"], str):
                text_parts.append(part["text"])
    user_text = " ".join(text_parts)

    # 入口日志：输出到 stdout，便于在 runtime 控制台/日志中直接看到调用
    _logger.info(
        "A2A incoming: rpc_id=%s, message_id=%s, agent_id=%s, method=%s, text_len=%d",
        request_id,
        message.get("messageId"),
        resolved_agent_id,
        method,
        len(user_text),
    )

    # 6. Resolve metadata (single fetch — reused by context resolution + IR path)
    try:
        metadata = await PublishVersionCache.get_publish_metadata(resolved_agent_id)
    except Exception as e:
        workflow_logger.error(f"A2A metadata resolution failed: {e}", exc_info=True)
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INTERNAL_ERROR,
                "Failed to resolve agent metadata",
                request_id,
            )
        )

    if metadata is None:
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.TASK_NOT_FOUND,
                f"Agent not found or not published: {resolved_agent_id}",
                request_id,
            )
        )

    # 7. Extract contextId → resolve conversation_id (reuse pre-fetched metadata)
    context_id = message.get("contextId", "")
    # 会话归属只接受可归因身份（网关 x-user-id / 平台登录态 / 自声明 callerId），
    # 不使用 _request_ctx.user_id——中间件会把它兜底为请求体 userId 或 testUser；
    # 映射键包含 owner_id，contextId 仅在同一 owner 内复用，知道他人 contextId 也读不到他人历史
    owner_id = _resolve_owner_id(params, request)
    try:
        if context_id:
            conv_id = await resolve_conversation_id(
                context_id, resolved_agent_id, metadata, owner_id
            )
        else:
            conv_id = str(uuid.uuid4())
    except Exception as e:
        workflow_logger.error(f"A2A context resolution failed: {e}", exc_info=True)
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INTERNAL_ERROR,
                "Failed to resolve conversation",
                request_id,
            )
        )

    version = metadata.version_id
    app_type = (metadata.app_type or "").strip()
    is_workflow = app_type in _WORKFLOW_APP_TYPES

    if is_workflow:
        ir_path = build_workflow_ir_path(resolved_agent_id, version)
        entry_type = "workflow"
    else:
        ir_path = build_agent_ir_path(resolved_agent_id, version)
        entry_type = "agent"

    # 调用方自声明身份仅用于日志排查（不可信，不参与会话归属）
    caller_id = _resolve_caller_id(params, request)
    workflow_logger.info(
        f"A2A request: agent_id={resolved_agent_id}, method={method}, "
        f"app_type={app_type}, ir_path={ir_path}, conv_id={conv_id}, "
        f"owner={owner_id}, caller={caller_id}"
    )

    # 8. Set request.state for execution chain (same as app_run.py)
    req_ctx = _request_ctx.get()
    user_id = req_ctx.user_id or "anonymous"
    # 与 app_run 对齐：加载环境变量供 ${_env.*} 占位符与环境密钥解析（A2A 调用取应用的默认环境作用域）
    try:
        environment_id, workspace_id = await _resolve_env_scope(
            metadata.project_id or "", None, None, ir_path
        )
        env_vars = await load_environment_variables(environment_id, workspace_id)
    except Exception as e:
        workflow_logger.error(f"A2A environment variables loading failed: {e}", exc_info=True)
        env_vars = {}
    # 与 app_run 对齐：先摘除 _SECRET_ENV_KEYS_KEY 标记再传入环境变量，标志位交给 secret_env_keys，
    # 供日志脱敏与节点输出掩码使用；否则加密环境变量（如模型 API Key）可能明文进入日志与返回结果
    secret_env_keys = env_vars.pop(_SECRET_ENV_KEYS_KEY, []) if env_vars else []
    req_ctx.env_variables = env_vars
    req_ctx.secret_env_keys = secret_env_keys

    # 同一 contextId 的多轮调用需携带会话历史：复用 app_run 的会话数据加载通道
    # （含对上一轮终态落库的有界等待），否则 runner 拿到的 conversation_history 为空
    conversation_history: list = []
    # sys.dialogueCount 对工作流节点可见：app_run 各入口首轮均为 1，A2A 保持一致
    dialogue_count = 1
    if not is_workflow:
        conversation_history, dialogue_count = await _load_conversation_data(
            conv_id, resolved_agent_id, user_id, version
        )

    request.state.instance_id = resolved_agent_id
    request.state.entry_type = entry_type
    request.state.project_id = metadata.project_id or ""
    request.state.user_id = user_id
    request.state.version_id = version or ""
    request.state.enable_history = True

    # 与 app_run 对齐：执行前做 query 长度上限、chat/agent query 必填等校验，避免超大/空输入直达 runner
    check_ctx = RunCheckContext(
        query=user_text,
        project_id=metadata.project_id or "",
        ir_path=ir_path,
        body_version=None,
        has_published_version=True,
        request=request,
    )
    try:
        check_error = (
            await check_before_workflow_run(check_ctx)
            if is_workflow
            else await check_before_agent_run(check_ctx)
        )
    except Exception as e:
        workflow_logger.error(f"A2A pre-run check failed: {e}", exc_info=True)
        return JSONResponse(
            make_rpc_error(A2aErrorCode.INTERNAL_ERROR, "Pre-run check failed", request_id)
        )
    if check_error is not None:
        try:
            error_body = json.loads(check_error.body)
        except Exception:
            error_body = {}
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INVALID_PARAMS,
                error_body.get("error_msg") or "Invalid params",
                request_id,
            )
        )

    # 9. Construct ExecutionRequest
    if is_workflow:
        # WORKFLOW: map parts to global_variables (structured inputs)
        # ExecutionParams 未开启 populate_by_name，必须按别名 globalVariables 传参，
        # 否则该参数会被 pydantic 静默丢弃
        exec_params = ExecutionParams(
            globalVariables={"query": user_text}, environmentVariables=env_vars
        )
    else:
        # AGENT/MULTI_AGENTS: message text → query，并携带同一 contextId 的会话历史
        # ExecutionParams 未开启 populate_by_name，必须按别名传参
        exec_params = ExecutionParams(
            conversationHistory=conversation_history, environmentVariables=env_vars
        )

    # dialogueCount 定义在 ExecutionRequest 上（而非 ExecutionParams），传错位置会被 pydantic 静默丢弃
    request_model = ExecutionRequest(
        conversationId=conv_id,
        userId=user_id,
        irPath=ir_path,
        query=user_text,
        responseMode=ResponseMode.STREAMING,
        dialogueCount=dialogue_count,
        params=exec_params,
    )

    # 10. Execute via private structured-event entry
    try:
        response = await execute_ir_events(request_model, request)
    except Exception as e:
        workflow_logger.error(f"A2A execution failed: {e}", exc_info=True)
        return JSONResponse(
            make_rpc_error(
                A2aErrorCode.INTERNAL_ERROR,
                f"Execution failed: {e}",
                request_id,
            )
        )

    # 11. Map events to A2A frames
    task_id = str(uuid.uuid4())
    mapper = A2aEventMapper(task_id)

    if method == "SendMessage":
        return await _handle_sync_response(response, mapper, request_id)
    else:
        return StreamingResponse(
            _handle_streaming_response(response, mapper, request_id),
            media_type="text/event-stream",
        )


# ── Sync / streaming event consumers ──────────────────────────────────

async def _handle_sync_response(
    response,
    mapper: A2aEventMapper,
    request_id,
) -> JSONResponse:
    """Consume ExecutionEventStream and return final JSON-RPC response."""
    final_frame = None
    last_artifact_text = ""

    try:
        if isinstance(response, ExecutionEventStream):
            async for event_data in response.body_iterator:
                # 兼容 dict 与 SSE bytes/str（多智能体 ControllerRunner 透传 bytes）
                event_dict = _parse_stream_event(event_data)
                if event_dict is None:
                    continue
                frame = mapper.map_event(event_dict, request_id)
                if frame:
                    if "id" in frame:
                        # 终态帧自带文本时与中间累加文本对账（如 done 仅携带最后一个分片）
                        frame = _reconcile_terminal_frame(frame, last_artifact_text)
                    else:
                        # MESSAGE 事件携带的是增量分片（前端同样是 += 累加），DONE 事件本身不带文本
                        last_artifact_text += _frame_artifact_text(frame)
                    final_frame = frame
        elif isinstance(response, JSONResponse):
            # Error response from _execute_ir (IR load failure, pre-fetch failure)
            try:
                content = (
                    json.loads(response.body.decode("utf-8"))
                    if isinstance(response.body, bytes)
                    else response.body
                )
            except Exception:
                content = {}
            error_msg = content.get("detail", content.get("message", str(content)))
            return JSONResponse(
                make_rpc_error(
                    A2aErrorCode.INTERNAL_ERROR,
                    f"Execution error: {error_msg}",
                    request_id,
                )
            )
        elif isinstance(response, StreamingResponse):
            # Moderation block or other streaming response — consume bytes
            async for chunk in response.body_iterator:
                text = (
                    chunk.decode("utf-8")
                    if isinstance(chunk, (bytes, bytearray))
                    else str(chunk)
                )
                if text.startswith("data: "):
                    try:
                        event_data = json.loads(text[6:].strip())
                        frame = mapper.map_event(event_data, request_id)
                        if frame:
                            if "id" in frame:
                                frame = _reconcile_terminal_frame(frame, last_artifact_text)
                            else:
                                last_artifact_text += _frame_artifact_text(frame)
                            final_frame = frame
                    except json.JSONDecodeError:
                        pass
    except Exception as e:
        workflow_logger.error(f"A2A sync event consumption failed: {e}", exc_info=True)
        return JSONResponse(
            make_rpc_error(A2aErrorCode.INTERNAL_ERROR, f"Event consumption failed: {e}", request_id)
        )

    # If no terminal frame was produced, synthesize one
    if final_frame is None:
        if mapper.is_terminal() or last_artifact_text:
            # 终态已到达但未产出终态帧（空 DONE/end），或仅有中间文本——按成功合成 COMPLETED
            final_frame = mapper.make_completed_frame(last_artifact_text, request_id)
        else:
            final_frame = mapper.make_failed_frame(
                "No valid response from workflow execution", request_id
            )
    elif "method" in final_frame:
        # Last frame was an intermediate notification — upgrade to completed
        final_frame = mapper.make_completed_frame(last_artifact_text, request_id)

    return JSONResponse(content=final_frame)


async def _handle_streaming_response(
    response,
    mapper: A2aEventMapper,
    request_id,
):
    """Consume ExecutionEventStream and yield SSE frames."""
    last_artifact_text = ""
    terminal_frame_yielded = False
    try:
        if isinstance(response, ExecutionEventStream):
            async for event_data in response.body_iterator:
                # 兼容 dict 与 SSE bytes/str（多智能体 ControllerRunner 透传 bytes）
                event_dict = _parse_stream_event(event_data)
                if event_dict is None:
                    continue
                frame = mapper.map_event(event_dict, request_id)
                if frame:
                    if "id" in frame:
                        frame = _reconcile_terminal_frame(frame, last_artifact_text)
                        terminal_frame_yielded = True
                    else:
                        last_artifact_text += _frame_artifact_text(frame)
                    yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"
        elif isinstance(response, JSONResponse):
            # Error — yield as failed frame
            try:
                content = (
                    json.loads(response.body.decode("utf-8"))
                    if isinstance(response.body, bytes)
                    else response.body
                )
            except Exception:
                content = {}
            error_msg = content.get("detail", content.get("message", str(content)))
            frame = mapper.make_failed_frame(f"Execution error: {error_msg}", request_id)
            yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"
            terminal_frame_yielded = True
        elif isinstance(response, StreamingResponse):
            # Moderation block — consume bytes and map
            async for chunk in response.body_iterator:
                text = (
                    chunk.decode("utf-8")
                    if isinstance(chunk, (bytes, bytearray))
                    else str(chunk)
                )
                if text.startswith("data: "):
                    try:
                        event_data = json.loads(text[6:].strip())
                        frame = mapper.map_event(event_data, request_id)
                        if frame:
                            if "id" in frame:
                                frame = _reconcile_terminal_frame(frame, last_artifact_text)
                                terminal_frame_yielded = True
                            else:
                                last_artifact_text += _frame_artifact_text(frame)
                            yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"
                    except json.JSONDecodeError:
                        pass

        # If no terminal frame was produced, synthesize one
        if not mapper.is_terminal():
            frame = mapper.make_failed_frame(
                "No valid response from workflow execution", request_id
            )
            yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"
        elif not terminal_frame_yielded:
            # 终态由空 DONE/end 标记但未产出终态帧——合成 COMPLETED（无中间文本则为空文本），
            # 与同步分支语义一致，保证调用方总能收到终态帧
            frame = mapper.make_completed_frame(last_artifact_text, request_id)
            yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"
    except Exception as e:
        workflow_logger.error(f"A2A streaming error: {e}", exc_info=True)
        if not mapper.is_terminal():
            frame = mapper.make_failed_frame(str(e), request_id)
            yield f"event:jsonrpc\ndata:{json.dumps(frame, ensure_ascii=False)}\n\n"


# ── Agent Card endpoints ──────────────────────────────────────────────

def _runtime_agent_card(request: Request) -> dict:
    """runtime 级最小 Agent Card：未鉴权探活（无 agent_id）时返回，证明 runtime 可提供 A2A 服务。"""
    base_url = str(request.base_url).rstrip("/")
    return {
        "name": "agent-studio-runtime",
        "url": f"{base_url}{A2A_ENDPOINT}",
        "version": "1.0",
        "capabilities": {"streaming": True},
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [],
    }


@a2a_app.get(WELL_KNOWN_PATH)
async def get_agent_card(
    request: Request,
    agent_id: str = Query(default=None, description="智能体ID"),
):
    """Agent Card endpoint — reads card JSON from Redis.

    RDC 按 A2A 约定匿名 GET /.well-known/agent-card.json（无凭据、无 agent_id）做存活探活，
    以 2xx 判定服务可用；因此该形态返回 runtime 级最小卡片（200），
    读取指定应用的卡片仍需鉴权。
    """
    authorized = _validate_a2a_auth(request)
    if not authorized and not agent_id:
        return JSONResponse(content=_runtime_agent_card(request))
    if not authorized:
        return JSONResponse(
            status_code=401,
            content={"error": "Unauthorized: invalid or missing auth token"},
        )
    if not agent_id:
        return JSONResponse(
            status_code=400,
            content={"error": "agent_id query parameter is required"},
        )
    card = await _read_agent_card(agent_id)
    if card is None:
        return JSONResponse(
            status_code=404,
            content={"error": f"Agent card not found for agent_id={agent_id}"},
        )
    return JSONResponse(content=card)


@a2a_app.get("/a2a/agents/{agent_id}/card")
async def get_agent_card_by_id(agent_id: str, request: Request):
    """Per-agent card endpoint — reads card JSON from Redis."""
    if not _validate_a2a_auth(request):
        return JSONResponse(
            status_code=401,
            content={"error": "Unauthorized: invalid or missing auth token"},
        )
    card = await _read_agent_card(agent_id)
    if card is None:
        return JSONResponse(
            status_code=404,
            content={"error": f"Agent card not found for agent_id={agent_id}"},
        )
    return JSONResponse(content=card)


async def _read_agent_card(agent_id: str) -> dict | None:
    """Read agent card JSON from Redis key 'a2a:agent-card:{agentId}'."""
    try:
        if not accessor.is_initialized():
            workflow_logger.warning("Redis not initialized, cannot read agent card")
            return None
        redis = accessor.get_redis()
        key = f"{_AGENT_CARD_KEY_PREFIX}{agent_id}"
        raw = await redis.get(key)
        if not raw:
            return None
        data = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        card = json.loads(data)
        # 兼容写入侧把卡片按 JSON 字符串字面量再编码一层的情况（非 StringCodec 的 Redis 客户端）：
        # 解析一次得到 str 时再解析一层；非对象视为损坏数据
        if isinstance(card, str):
            card = json.loads(card)
        return card if isinstance(card, dict) else None
    except Exception as e:
        workflow_logger.error(f"Failed to read agent card from Redis: {e}", exc_info=True)
        return None

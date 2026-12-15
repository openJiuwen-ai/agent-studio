#  Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""
FlowRemoteAgent - Remote Agent (A2A) 调用组件

通过 JSON-RPC + SSE 协议调用远端 A2A (Agent-to-Agent) Agent。
支持两种寻址模式：
- direct：直接连接远端 Agent endpoint
- rdc_card：经 RDC 网关路由到目标 Agent

支持两种会话策略：
- follow_lowcode：contextId 跟随低代码 session_id（首次创建后复用）
- always_new：每次调用创建新 contextId

设计说明：
- 继承 WorkflowComponent（openjiuwen 标准组件基类）
- 使用 httpx 作为 HTTP 客户端，支持 SSE 流式解析
- 错误码覆盖鉴权失败、目标不存在、限流、超时、需要输入等场景
"""

import asyncio
import json
import time
import uuid
from enum import Enum
from typing import AsyncIterator, Optional

import httpx

from jiuwen.common.utils.utils import illegal_url
from jiuwen.extension.workflow.execution_session_ctx import (
    get_stream_final_output,
    set_stream_final_output,
)
from jiuwen.extension.workflow_node.utils import (
    JiuWenBaseException,
    WorkflowMetadata,
    get_workflow_param,
)
from openjiuwen.core.common.logging import workflow_logger, LogEventType
from openjiuwen.core.context_engine import ModelContext
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.session.node import Session
from openjiuwen.core.workflow.components.component import WorkflowComponent

USER_FIELDS = "userFields"
TAG = " === FLOW_REMOTE_AGENT === "

# Addressing mode constants
_ADDRESSING_DIRECT = "direct"
_ADDRESSING_RDC_CARD = "rdc_card"

# Session strategy constants
_SESSION_STRATEGY_FOLLOW = "follow_lowcode"
_SESSION_STRATEGY_NEW = "always_new"

# JSON-RPC method constants
# solution 网关白名单与 runtime 分派表使用同一组方法名，直连与选卡模式均按此发送
_METHOD_SEND = "SendMessage"
_METHOD_STREAM = "SendStreamingMessage"

# solution runtime 产出的流式帧类型（result.kind）
_KIND_ARTIFACT_UPDATE = "artifact-update"
_KIND_STATUS_UPDATE = "status-update"

# 终答产物标记：solution runtime 给终答产物的 metadata 打此标记，
# 带标记的产物优先作为节点结果，未打标时拼接全部产物
_TERMINAL_RESULT_META_KEY = "_agentcore_terminal"

# Default timeout (seconds)
_DEFAULT_TIMEOUT = 60

# Context ID storage key prefix in global state（实际键名按节点隔离）
_CONTEXT_ID_KEY_PREFIX = "remote_agent_context_id"


class FlowRemoteAgentErrorCode(Enum):
    """FlowRemoteAgent 组件专用错误码"""

    EXECUTE_ERROR = (102000, "Remote agent execute error: {detail}")
    TARGET_NOT_FOUND = (102001, "Remote agent target not found: {detail}")
    AUTH_FAILED = (102002, "Remote agent authentication failed: {detail}")
    TIMEOUT = (102003, "Remote agent request timed out after {timeout}s")
    RATE_LIMITED = (102004, "Remote agent rate limited: {detail}")
    INPUT_REQUIRED = (102005, "Remote agent requires additional input: {detail}")
    CONFIG_ERROR = (102006, "Remote agent config error: {detail}")


def _build_error(
    code: FlowRemoteAgentErrorCode,
    **kwargs,
) -> JiuWenBaseException:
    """构建 FlowRemoteAgent 组件异常

    Args:
        code: 错误码枚举
        **kwargs: 消息格式化参数

    Returns:
        JiuWenBaseException 实例
    """
    return JiuWenBaseException(
        error_code=code.value[0],
        message=code.value[1].format(**kwargs),
    )


class FlowRemoteAgent(WorkflowComponent):
    """Remote Agent (A2A) 调用组件

    通过 JSON-RPC + SSE 调用远端 A2A Agent，支持非流式 (invoke) 和流式 (stream) 两种方式。

    Args:
        conf: 组件配置字典
    """

    def __init__(self, conf: dict = None, **kwargs):
        super().__init__()
        self._conf: dict = {}
        self._workflow_metadata: Optional[WorkflowMetadata] = None
        if conf:
            self.init(conf, **kwargs)

    def init(self, conf: dict, **kwargs):
        """初始化组件配置

        Args:
            conf: 组件配置字典
            **kwargs: 可选参数，支持 metadata 等
        """
        self._conf = conf
        self._workflow_metadata = kwargs.get("metadata")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def invoke(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """非流式调用远端 A2A Agent

        使用 JSON-RPC SendMessage 方法，等待完整响应后返回。
        输入参数的所有字段值作为 message parts 发送给远端 Agent。

        Args:
            inputs: 输入数据，格式: {"userFields": {"query": "...", ...}}
            session: 工作流会话
            context: 模型上下文

        Returns:
            Output: 输出数据，格式: {"userFields": {"result": "...", "taskId": "..."}}
        """
        start_time = time.perf_counter()
        workflow_logger.info(
            "FlowRemoteAgent invoke started",
            event_type=LogEventType.WORKFLOW_COMPONENT_START,
            component_type_str="FlowRemoteAgent",
        )

        try:
            inputs_data = inputs.get(USER_FIELDS, {}) or {}
            parts = self._inputs_to_parts(inputs_data)

            target_url, headers = self._resolve_target(session, streaming=False)
            context_id = self._resolve_context_id(session)
            body = self._build_jsonrpc_body(
                method=_METHOD_SEND,
                parts=parts,
                context_id=context_id,
                session=session,
            )
            timeout = self._get_timeout()

            result_text, task_id = await self._send_non_streaming(
                target_url, headers, body, timeout
            )

            duration = round((time.perf_counter() - start_time) * 1000)
            workflow_logger.info(
                "FlowRemoteAgent invoke completed",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="FlowRemoteAgent",
                metadata={"duration_ms": duration},
            )

            return {USER_FIELDS: self._build_output(result_text, task_id)}

        except Exception as e:
            if isinstance(e, JiuWenBaseException):
                # 组件自身抛出的异常已带错误码，原样抛出
                raise
            workflow_logger.error(
                "FlowRemoteAgent invoke error: %s: %s",
                type(e).__name__,
                e,
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="FlowRemoteAgent",
            )
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=f"{type(e).__name__}: {e}",
            ) from e

    async def stream(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> AsyncIterator[Output]:
        """流式调用远端 A2A Agent

        使用 JSON-RPC SendStreamingMessage 方法，通过 SSE 接收增量响应。

        Args:
            inputs: 输入数据，格式: {"userFields": {"query": "..."}}
            session: 工作流会话
            context: 模型上下文

        Yields:
            dict: {userFields: {...}, "__stream_metadata__": {...}} 流式帧，末帧 messages_type=finish
        """
        start_time = time.perf_counter()
        workflow_logger.info(
            "FlowRemoteAgent stream started",
            event_type=LogEventType.WORKFLOW_COMPONENT_START,
            component_type_str="FlowRemoteAgent",
        )

        # 末帧通道复位：上一执行的末帧不得串入本次
        set_stream_final_output(None)

        try:
            inputs_data = inputs.get(USER_FIELDS, {}) or {}
            parts = self._inputs_to_parts(inputs_data)

            target_url, headers = self._resolve_target(session, streaming=True)
            context_id = self._resolve_context_id(session)
            body = self._build_jsonrpc_body(
                method=_METHOD_STREAM,
                parts=parts,
                context_id=context_id,
                session=session,
            )
            timeout = self._get_timeout()

            # artifactId -> (该产物累计文本, 是否终答)
            # A2A append 语义：append=false 表示本帧是该 artifactId 的全量快照（覆盖），
            # append=true 或缺省表示增量（追加）。缺省按增量处理，兼容不分片回传 append 的流式对端。
            artifacts: dict[str, tuple[str, bool]] = {}
            answer_text = ""  # 带终答标记的产物文本（节点结果）
            full_text = ""  # 非终答产物的累计文本（过程内容）
            task_id = ""
            index = 0
            # 与 FlowApi 等流式源组件一致：产出 {userFields, __stream_metadata__} 字典帧，
            # 由引擎统一转为 message 帧；末帧 messages_type=finish
            streaming_meta = {
                "node_id": self._workflow_metadata.node_id if self._workflow_metadata else "",
                "node_type": self._workflow_metadata.node_type if self._workflow_metadata else "",
                "messages_type": "streaming",
            }

            async for event in self._iter_sse_events(
                target_url, headers, body, timeout
            ):
                result = event.get("result")
                error = event.get("error")

                if error:
                    raise _build_error(
                        FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                        detail=error.get("message", "unknown RPC error"),
                    )

                if not isinstance(result, dict):
                    continue

                kind = result.get("kind", "")
                # 状态/产物事件带 taskId，首个 Task 帧带 id
                task_id = result.get("taskId") or result.get("id") or ""

                if kind == _KIND_ARTIFACT_UPDATE:
                    artifact = result.get("artifact") or {}
                    text, is_terminal = self._artifact_text(artifact)
                    if not text:
                        continue
                    artifact_id = str(artifact.get("artifactId") or "")
                    prev = artifacts.get(artifact_id) if artifact_id else None
                    if prev and artifact.get("append") is not False:
                        # 增量：累计值只用于计算最终结果
                        artifacts[artifact_id] = (prev[0] + text, is_terminal)
                        delta_text = text
                    else:
                        # 全量快照：累计值整体覆盖；流式帧只发相对上一快照新增的部分
                        artifacts[artifact_id or f"_{index}"] = (text, is_terminal)
                        delta_text = (
                            text[len(prev[0]):] if prev and text.startswith(prev[0]) else text
                        )
                    answer_text = "".join(
                        t for t, terminal in artifacts.values() if terminal
                    )
                    full_text = "".join(
                        t for t, terminal in artifacts.values() if not terminal
                    )
                    # 仓库约定：中间帧为增量文本，仅 finish 末帧为聚合结果（End 节点丢弃末帧）
                    if not delta_text:
                        continue
                    yield {
                        USER_FIELDS: self._build_output(delta_text, ""),
                        "__stream_metadata__": streaming_meta,
                    }
                    index += 1

                elif kind == _KIND_STATUS_UPDATE:
                    status = result.get("status") or {}
                    # 状态值形如 TASK_STATE_COMPLETED，按结尾匹配
                    state = str(status.get("state") or "")
                    status_text = self._extract_text_from_parts(
                        (status.get("message") or {}).get("parts", [])
                    )

                    if state.endswith("COMPLETED"):
                        # 终答优先级：带标记的终答产物 > 随终态下发的正文 > 过程内容累计
                        final_text = answer_text or status_text or full_text
                        final_payload = {
                            USER_FIELDS: self._build_output(final_text, task_id)
                        }
                        set_stream_final_output(final_payload)
                        yield {
                            **final_payload,
                            "__stream_metadata__": {
                                **streaming_meta,
                                "messages_type": "finish",
                            },
                        }
                        index += 1

                    elif state.endswith("INPUT_REQUIRED"):
                        workflow_logger.warning(
                            "%s INPUT_REQUIRED status received, degrading to final answer",
                            TAG,
                            component_type_str="FlowRemoteAgent",
                            metadata={"error_code": FlowRemoteAgentErrorCode.INPUT_REQUIRED.value[0]},
                        )
                        final_payload = {
                            USER_FIELDS: self._build_output(
                                status_text or answer_text or full_text, task_id
                            )
                        }
                        set_stream_final_output(final_payload)
                        yield {
                            **final_payload,
                            "__stream_metadata__": {
                                **streaming_meta,
                                "messages_type": "finish",
                            },
                        }
                        return

                    elif state.endswith(("FAILED", "REJECTED", "CANCELED")):
                        raise _build_error(
                            FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                            detail=f"remote task failed: {task_id or state}",
                        )

            # 远端未下发终态帧即关闭流：兜底设置末帧输出（不追加输出帧，避免正文重复输出）
            if get_stream_final_output() is None:
                final_payload = {
                    USER_FIELDS: self._build_output(answer_text or full_text, task_id)
                }
                set_stream_final_output(final_payload)

            duration = round((time.perf_counter() - start_time) * 1000)
            workflow_logger.info(
                "FlowRemoteAgent stream completed",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="FlowRemoteAgent",
                metadata={"duration_ms": duration},
            )

        except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=self._get_timeout(),
            ) from exc
        except Exception as e:
            if isinstance(e, JiuWenBaseException):
                # 组件自身抛出的异常已带错误码，原样抛出
                raise
            workflow_logger.error(
                "FlowRemoteAgent stream error: %s: %s",
                type(e).__name__,
                e,
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="FlowRemoteAgent",
            )
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=f"{type(e).__name__}: {e}",
            ) from e

    def get_stream_output(self) -> Optional[dict]:
        """流式结束后将最终输出写入 io_state，供非流式下游节点引用。

        Returns:
            dict: {USER_FIELDS: {output_id: value}}，或 None
        """
        return get_stream_final_output()

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def _resolve_target(self, session: Session, streaming: bool = False) -> tuple:
        """根据寻址模式解析目标 URL 和请求头

        Args:
            session: 工作流会话
            streaming: 是否为流式请求，决定 Accept 头

        Returns:
            tuple: (target_url, headers_dict)
        """
        addressing_mode = self._conf.get("addressing_mode", _ADDRESSING_DIRECT)
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if streaming else "application/json",
            "X-Trace-Id": str(uuid.uuid4()),
            "X-Link-Hop": "1",
        }

        if addressing_mode == _ADDRESSING_DIRECT:
            return self._resolve_direct_target(session, headers)
        elif addressing_mode == _ADDRESSING_RDC_CARD:
            return self._resolve_rdc_card_target(session, headers)
        else:
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail=f"unsupported addressing_mode: {addressing_mode}",
            )

    def _resolve_direct_target(
        self, session: Session, headers: dict
    ) -> tuple:
        """直连模式：从 configs.direct 获取 endpoint 和 auth"""
        direct_conf = self._conf.get("direct", {})
        endpoint = (direct_conf.get("endpoint", "") or "").strip()
        if not endpoint:
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail="direct.endpoint is not configured",
            )
        # 直连地址来自用户配置，运行时与插件 HTTP 请求同口径做 SSRF 校验（内网地址拦截/白名单）
        if illegal_url(endpoint):
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail="direct.endpoint is not allowed (SSRF check failed)",
            )

        auth = direct_conf.get("auth", {})
        self._inject_auth_headers(headers, auth, session)
        return endpoint, headers

    def _resolve_rdc_card_target(
        self, session: Session, headers: dict
    ) -> tuple:
        """RDC 卡片模式：经网关路由"""
        import os

        gateway_url = get_workflow_param(session, "remote_agent_gateway_url")
        if not gateway_url:
            # 兜底：从环境变量读取（用于本地测试，正式环境由 Java 后端注入 session）
            gateway_url = os.environ.get("REMOTE_AGENT_GATEWAY_URL", "")
        if not gateway_url:
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail="remote_agent_gateway_url is not configured in session "
                       "and REMOTE_AGENT_GATEWAY_URL env var is not set",
            )

        tenant_id = get_workflow_param(session, "rdc_tenant_id")
        if not tenant_id:
            tenant_id = os.environ.get("REMOTE_AGENT_RDC_TENANT_ID", "")
        if tenant_id:
            headers["X-Tenant-ID"] = str(tenant_id)

        # 网关开启鉴权时要求 x-user-id（同时参与幂等键）
        user_id = self._resolve_user_id(session)
        if user_id:
            headers["x-user-id"] = user_id

        return gateway_url, headers

    @staticmethod
    def _resolve_user_id(session: Session) -> str:
        """读取工作流执行的用户 ID：global_variables.userId，多智能体场景回落到 sys.userId"""
        global_variables = get_workflow_param(session, "global_variables")
        if not isinstance(global_variables, dict):
            return ""
        user_id = global_variables.get("userId") or ""
        if not user_id:
            sys_args = global_variables.get("sys") or {}
            if isinstance(sys_args, dict):
                user_id = sys_args.get("userId") or ""
        return str(user_id)

    def _inject_auth_headers(
        self, headers: dict, auth: dict, session: Session
    ) -> None:
        """根据 auth 配置注入鉴权头

        Args:
            headers: 请求头字典（原地修改）
            auth: 鉴权配置，含 type/credential_ref/header_name
            session: 工作流会话，用于解析 credential_ref
        """
        auth_type = auth.get("type", "none")
        if auth_type == "none":
            return

        credential_ref = auth.get("credential_ref", "")
        credential = ""
        if credential_ref:
            credential = get_workflow_param(session, credential_ref) or ""

        if not credential:
            # 配置了鉴权但取不到凭据时直接报配置错误，避免带空凭据发起请求
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail=f"auth credential_ref '{credential_ref}' is not resolvable in session",
            )

        if auth_type == "api_key":
            header_name = auth.get("header_name", "X-API-Key")
            headers[header_name] = str(credential)
        elif auth_type == "bearer":
            headers["Authorization"] = f"Bearer {credential}"
        else:
            raise _build_error(
                FlowRemoteAgentErrorCode.CONFIG_ERROR,
                detail=f"unsupported auth type: {auth_type}",
            )

    # ------------------------------------------------------------------
    # Session / context ID resolution
    # ------------------------------------------------------------------

    def _resolve_context_id(self, session: Session) -> str:
        """根据会话策略解析 contextId

        - follow_lowcode：首次创建后复用（存储在 global_state）
        - always_new：每次创建新 UUID
        """
        strategy = self._conf.get("session_strategy", _SESSION_STRATEGY_FOLLOW)

        if strategy == _SESSION_STRATEGY_NEW:
            return str(uuid.uuid4())

        # follow_lowcode：复用已存储的 contextId（按节点隔离，避免同一会话内多个远程智能体节点串用上下文）
        storage_key = self._context_storage_key()
        existing = get_workflow_param(session, storage_key)
        if existing:
            return existing

        context_id = str(uuid.uuid4())
        if hasattr(session, "update_global_state"):
            session.update_global_state({storage_key: context_id})
        return context_id

    def _context_storage_key(self) -> str:
        """contextId 的 session 级存储键：带上节点 ID，保证不同远程智能体节点互不干扰"""
        metadata = self._workflow_metadata
        node_id = (getattr(metadata, "node_id", "") if metadata is not None else "") or self._conf.get(
            "id", ""
        )
        if not node_id:
            return _CONTEXT_ID_KEY_PREFIX
        return f"{_CONTEXT_ID_KEY_PREFIX}:{node_id}"

    # ------------------------------------------------------------------
    # Output building
    # ------------------------------------------------------------------

    def _build_output(self, result_text: str, task_id: str) -> dict:
        """根据节点输出参数定义构建输出

        按输出参数名填充：
        - 名为 'result' 或第一个参数 → 填充响应文本
        - 名为 'taskId' → 填充任务 ID
        - 其余参数保持空值

        Args:
            result_text: 远端 Agent 响应文本
            task_id: A2A 任务 ID

        Returns:
            dict: 输出参数键值对
        """
        output_fields = self._conf.get("userFields", {}).get("outputs") or []
        if not output_fields:
            return {"result": result_text, "taskId": task_id}

        output = {}
        filled_result = False
        for field in output_fields:
            name = field.get("id") or field.get("name", "")
            if name == "taskId":
                output[name] = task_id
            elif not filled_result:
                output[name] = result_text
                filled_result = True
            else:
                output[name] = ""

        # 如果没有匹配到 result 参数，兜底
        if not filled_result:
            output["result"] = result_text

        return output

    # ------------------------------------------------------------------
    # JSON-RPC request building
    # ------------------------------------------------------------------

    def _inputs_to_parts(self, inputs_data: dict) -> list:
        """将输入参数转换为 A2A message parts

        每个输入参数的值作为一个 TextPart 发送给远端 Agent。
        值为 None 或空字符串的参数会被跳过。

        Args:
            inputs_data: 用户输入参数字典

        Returns:
            list: A2A message parts 列表
        """
        parts = []
        for key, value in inputs_data.items():
            if value is None:
                continue
            # 结构化值序列化为 JSON，避免 str() 产生 Python repr 导致远端无法解析
            text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
            if not text:
                continue
            parts.append({"kind": "text", "text": text})
        if not parts:
            parts.append({"kind": "text", "text": ""})
        return parts

    def _build_jsonrpc_body(
        self,
        method: str,
        parts: list,
        context_id: str,
        session: Session,
    ) -> dict:
        """构建 JSON-RPC 请求体

        Args:
            method: JSON-RPC 方法名（SendMessage 或 SendStreamingMessage）
            parts: A2A message parts 列表
            context_id: A2A 会话上下文 ID
            session: 工作流会话

        Returns:
            dict: JSON-RPC 请求体
        """
        params: dict = {
            "message": {
                # role / messageId 为 A2A 规范字段，messageId 同时参与网关侧幂等键生成
                "role": "user",
                "messageId": str(uuid.uuid4()),
                "contextId": context_id,
                "parts": parts,
            },
        }

        # rdc_card 模式：在 metadata 中携带目标 agentId，由网关路由到对应 Agent
        addressing_mode = self._conf.get("addressing_mode", _ADDRESSING_DIRECT)
        if addressing_mode == _ADDRESSING_RDC_CARD:
            agent_id = self._conf.get("rdc_card", {}).get("agent_id", "")
            params["metadata"] = {"agentId": agent_id}

        return {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": method,
            "params": params,
        }

    def _get_timeout(self) -> int:
        """获取超时时间（秒）"""
        timeout = self._conf.get("timeout", _DEFAULT_TIMEOUT)
        if not isinstance(timeout, (int, float)) or timeout <= 0:
            timeout = _DEFAULT_TIMEOUT
        return int(timeout)

    # ------------------------------------------------------------------
    # HTTP / SSE communication
    # ------------------------------------------------------------------

    async def _send_non_streaming(
        self,
        url: str,
        headers: dict,
        body: dict,
        timeout: int,
    ) -> tuple:
        """发送非流式 JSON-RPC 请求

        Returns:
            tuple: (result_text, task_id)
        """
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.TimeoutException as exc:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=timeout,
            ) from exc

        self._check_http_status(response.status_code, response.text)

        rpc_response = response.json()
        error = rpc_response.get("error")
        if error:
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=error.get("message", "unknown RPC error"),
            )

        result = rpc_response.get("result") or {}
        # Task 结果带 id；兼容直接返回 Message 的结果
        task_id = result.get("id") or result.get("taskId", "")
        status = result.get("status") or {}
        state = str(status.get("state") or "")
        status_text = self._extract_text_from_parts(
            (status.get("message") or {}).get("parts", [])
        )

        if state.endswith(("FAILED", "REJECTED", "CANCELED")):
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=f"remote task failed: {task_id or state}",
            )

        # solution runtime 返回 Task：结果在 artifacts，终答文本同时随终态写在 status.message
        answer_text = ""
        all_text = ""
        for artifact in result.get("artifacts") or []:
            text, is_terminal = self._artifact_text(artifact)
            all_text += text
            if is_terminal:
                answer_text += text

        result_text = (
            answer_text
            or status_text
            or all_text
            or self._extract_text_from_parts(result.get("parts", []))
        )

        return result_text, task_id

    async def _iter_sse_events(
        self,
        url: str,
        headers: dict,
        body: dict,
        timeout: int,
    ) -> AsyncIterator[dict]:
        """发送流式 JSON-RPC 请求并迭代解析 SSE 事件

        Yields:
            dict: 每个 SSE data 行解析出的 JSON 对象
        """
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "POST", url, json=body, headers=headers
                ) as response:
                    # 流式响应未读取前不能访问 response.text，仅在出错时读取响应体用于报错
                    if response.status_code >= 400:
                        await response.aread()
                        self._check_http_status(response.status_code, response.text)

                    data_buffer = []
                    async for line in response.aiter_lines():
                        line = line.strip()
                        if line == "":
                            # Event boundary — flush buffer
                            if data_buffer:
                                event_data = "\n".join(data_buffer)
                                data_buffer = []
                                parsed = self._parse_sse_data(event_data)
                                if parsed is not None:
                                    yield parsed
                        elif line.startswith("data:"):
                            # Strip "data:" prefix (with or without space)
                            data_line = line[5:]
                            if data_line.startswith(" "):
                                data_line = data_line[1:]
                            data_buffer.append(data_line)

                    # Flush remaining buffer
                    if data_buffer:
                        event_data = "\n".join(data_buffer)
                        parsed = self._parse_sse_data(event_data)
                        if parsed is not None:
                            yield parsed

        except (httpx.TimeoutException, asyncio.TimeoutError) as exc:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=timeout,
            ) from exc

    def _check_http_status(self, status_code: int, detail: str = "") -> None:
        """检查 HTTP 状态码并抛出对应异常"""
        if status_code == 401:
            raise _build_error(
                FlowRemoteAgentErrorCode.AUTH_FAILED,
                detail=detail or "401 Unauthorized",
            )
        if status_code == 404:
            raise _build_error(
                FlowRemoteAgentErrorCode.TARGET_NOT_FOUND,
                detail=detail or "404 Not Found",
            )
        if status_code == 429:
            raise _build_error(
                FlowRemoteAgentErrorCode.RATE_LIMITED,
                detail=detail or "429 Too Many Requests",
            )
        if status_code >= 400:
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=f"HTTP {status_code}: {detail}",
            )

    # ------------------------------------------------------------------
    # Text extraction helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_sse_data(data: str) -> Optional[dict]:
        """解析 SSE data 字段为 JSON 对象

        Args:
            data: SSE data 行内容（已去除 "data:" 前缀）

        Returns:
            dict: 解析后的 JSON 对象，解析失败返回 None
        """
        try:
            return json.loads(data)
        except (json.JSONDecodeError, TypeError):
            return None

    @classmethod
    def _artifact_text(cls, artifact: dict) -> tuple:
        """取单个产物的文本，并判断它是否为终答产物

        Args:
            artifact: artifact-update 帧中的 artifact 对象

        Returns:
            tuple: (文本, 是否终答产物)
        """
        metadata = artifact.get("metadata")
        is_terminal = (
            isinstance(metadata, dict)
            and str(metadata.get(_TERMINAL_RESULT_META_KEY)).lower() == "true"
        )
        return cls._extract_text_from_parts(artifact.get("parts") or []), is_terminal

    @staticmethod
    def _extract_text_from_parts(parts: list) -> str:
        """从 parts 列表中提取所有文本

        solution runtime 的片段以 kind 区分：文本片段取 text；
        数据片段是内容帧信封 {"type", "content", ...}，取 content（结构化内容序列化为 JSON）。

        Args:
            parts: A2A parts 列表

        Returns:
            str: 拼接后的文本
        """
        texts = []
        for part in parts or []:
            if isinstance(part, str):
                texts.append(part)
                continue
            if not isinstance(part, dict):
                continue

            kind = part.get("kind")
            if kind == "data" or (kind is None and "data" in part):
                data = part.get("data")
                content = data.get("content", data) if isinstance(data, dict) else data
                if isinstance(content, str):
                    texts.append(content)
                elif content is not None:
                    texts.append(json.dumps(content, ensure_ascii=False, default=str))
            elif kind == "text" or "text" in part:
                text = part.get("text")
                if isinstance(text, str):
                    texts.append(text)
        return "".join(texts)

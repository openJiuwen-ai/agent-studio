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
from openjiuwen.core.session.stream.base import OutputSchema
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
# Standard A2A protocol methods (used in direct mode)
_METHOD_SEND = "message/send"
_METHOD_STREAM = "message/stream"
# Gateway dialect methods (used in RDC card mode — gateway whitelist)
_METHOD_SEND_GW = "SendMessage"
_METHOD_STREAM_GW = "SendStreamingMessage"

# Default timeout (seconds)
_DEFAULT_TIMEOUT = 60

# Context ID storage key in global state
_CONTEXT_ID_KEY = "remote_agent_context_id"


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

    def __init__(self, conf: dict = None):
        super().__init__()
        self._conf: dict = {}
        self._workflow_metadata: Optional[WorkflowMetadata] = None
        if conf:
            self.init(conf)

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

        使用 JSON-RPC message/send 方法，等待完整响应后返回。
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

            target_url, headers = self._resolve_target(session)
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

        except JiuWenBaseException:
            raise
        except Exception as e:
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

        使用 JSON-RPC message/stream 方法，通过 SSE 接收增量响应。

        Args:
            inputs: 输入数据，格式: {"userFields": {"query": "..."}}
            session: 工作流会话
            context: 模型上下文

        Yields:
            OutputSchema: 流式输出数据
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

            target_url, headers = self._resolve_target(session)
            context_id = self._resolve_context_id(session)
            body = self._build_jsonrpc_body(
                method=_METHOD_STREAM,
                parts=parts,
                context_id=context_id,
                session=session,
            )
            timeout = self._get_timeout()

            full_text = ""
            index = 0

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

                if not result:
                    continue

                event_type = result.get("type", "")

                if event_type == "ContentDelta":
                    delta = result.get("delta", {})
                    delta_text = self._extract_text(delta)
                    if delta_text:
                        full_text += delta_text
                        yield OutputSchema(
                            type="output",
                            index=index,
                            payload={USER_FIELDS: self._build_output(delta_text, "")},
                        )
                        index += 1

                elif event_type == "Completed":
                    task_id = result.get("taskId", "")
                    message = result.get("message", {})
                    completed_text = self._extract_text_from_parts(
                        message.get("parts", [])
                    )
                    if completed_text:
                        full_text = completed_text

                    final_payload = {
                        USER_FIELDS: self._build_output(full_text, task_id)
                    }
                    set_stream_final_output(final_payload)
                    yield OutputSchema(
                        type="output",
                        index=index,
                        payload=final_payload,
                    )
                    index += 1

                elif event_type == "InputRequired":
                    prompt_text = result.get("prompt", "")
                    workflow_logger.warning(
                        "%s INPUT_REQUIRED event received, degrading to final answer",
                        TAG,
                        component_type_str="FlowRemoteAgent",
                        metadata={"error_code": FlowRemoteAgentErrorCode.INPUT_REQUIRED.value[0]},
                    )
                    final_payload = {
                        USER_FIELDS: self._build_output(prompt_text, "")
                    }
                    set_stream_final_output(final_payload)
                    yield OutputSchema(
                        type="output",
                        index=index,
                        payload=final_payload,
                    )
                    return

            duration = round((time.perf_counter() - start_time) * 1000)
            workflow_logger.info(
                "FlowRemoteAgent stream completed",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="FlowRemoteAgent",
                metadata={"duration_ms": duration},
            )

        except JiuWenBaseException:
            raise
        except asyncio.TimeoutError:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=self._get_timeout(),
            )
        except Exception as e:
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

    def _resolve_target(self, session: Session) -> tuple:
        """根据寻址模式解析目标 URL 和请求头

        Returns:
            tuple: (target_url, headers_dict)
        """
        addressing_mode = self._conf.get("addressing_mode", _ADDRESSING_DIRECT)
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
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

        return gateway_url, headers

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
            workflow_logger.warning(
                "%s credential_ref '%s' resolved to empty",
                TAG,
                credential_ref,
                component_type_str="FlowRemoteAgent",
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

        # follow_lowcode：复用已存储的 contextId
        existing = get_workflow_param(session, _CONTEXT_ID_KEY)
        if existing:
            return existing

        context_id = str(uuid.uuid4())
        if hasattr(session, "update_global_state"):
            session.update_global_state({_CONTEXT_ID_KEY: context_id})
        return context_id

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
            text = str(value)
            if not text:
                continue
            parts.append({"type": "text", "text": text})
        if not parts:
            parts.append({"type": "text", "text": ""})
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
            method: JSON-RPC 方法名 (message/send 或 message/stream)
            parts: A2A message parts 列表
            context_id: A2A 会话上下文 ID
            session: 工作流会话

        Returns:
            dict: JSON-RPC 请求体
        """
        params: dict = {
            "message": {
                "contextId": context_id,
                "parts": parts,
            },
        }

        # rdc_card 模式：使用 gateway 方言方法名 + 在 metadata 中携带 agentId
        addressing_mode = self._conf.get("addressing_mode", _ADDRESSING_DIRECT)
        if addressing_mode == _ADDRESSING_RDC_CARD:
            agent_id = self._conf.get("rdc_card", {}).get("agent_id", "")
            params["metadata"] = {"agentId": agent_id}
            # gateway 白名单只接受 SendMessage / SendStreamingMessage
            if method == _METHOD_SEND:
                method = _METHOD_SEND_GW
            elif method == _METHOD_STREAM:
                method = _METHOD_STREAM_GW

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
        except asyncio.TimeoutError:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=timeout,
            )

        self._check_http_status(response.status_code, response.text)

        rpc_response = response.json()
        error = rpc_response.get("error")
        if error:
            raise _build_error(
                FlowRemoteAgentErrorCode.EXECUTE_ERROR,
                detail=error.get("message", "unknown RPC error"),
            )

        result = rpc_response.get("result", {})
        task_id = result.get("taskId", "")
        message = result.get("message", {})
        result_text = self._extract_text_from_parts(message.get("parts", []))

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
                    self._check_http_status(
                        response.status_code, str(response.read_error or "")
                    )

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

        except asyncio.TimeoutError:
            raise
        except httpx.TimeoutException:
            raise _build_error(
                FlowRemoteAgentErrorCode.TIMEOUT,
                timeout=timeout,
            )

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

    @staticmethod
    def _extract_text(delta: dict) -> str:
        """从 ContentDelta 的 delta 对象中提取文本"""
        if isinstance(delta, dict):
            return delta.get("text", "")
        return str(delta) if delta else ""

    @staticmethod
    def _extract_text_from_parts(parts: list) -> str:
        """从 message.parts 列表中提取所有文本

        Args:
            parts: A2A message parts 列表

        Returns:
            str: 拼接后的文本
        """
        texts = []
        for part in parts:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    texts.append(part.get("text", ""))
                elif "text" in part:
                    texts.append(part.get("text", ""))
            elif isinstance(part, str):
                texts.append(part)
        return "".join(texts)

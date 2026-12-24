# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Map low-code SSE events to A2A task state machine (SUBMITTED→WORKING→COMPLETED/FAILED)."""

# 提问/等待输入降级为 COMPLETED 时写入 artifact 的结构化标记（调用方据此区分"已完成"与"需补充输入"）
INPUT_REQUIRED_METADATA = {"input_required": True}
# 降级提示文本：与 INPUT_REQUIRED_METADATA 同时出现在终态帧
INPUT_REQUIRED_PROMPT_SUFFIX = "\n\n[需要补充输入，请重新发起调用提供更多信息]"


def _text_of(value) -> str | None:
    """把事件字段值规整为纯文本。

    str 原样返回；dict / list[dict] 按 {role, content} 形状提取 content；
    其余类型返回 None。禁止对非 str 做 str()——那会把 Python repr 当作文本写入 artifact。
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        content = value.get("content")
        return content if isinstance(content, str) else None
    if isinstance(value, list):
        parts = [_text_of(item) for item in value]
        if parts and all(part is not None for part in parts):
            return "".join(parts)
    return None


def _extract_text(data, allow_structured: bool = False) -> str:
    """按 text → answer → result → message 顺序取第一个非空文本，取不到返回空串。

    AGENT 链路的 answer / message 可能是消息对象列表（[{'role': 'assistant', 'content': ...}]），
    它是对已输出分片的全量快照而非增量：中间帧若按增量累加会重复输出，
    因此中间事件只接受 str，结构化内容仅在终态事件中提取（终态帧会与累加文本对账去重）。
    """
    if not isinstance(data, dict):
        return ""
    for key in ("text", "answer", "result", "message"):
        value = data.get(key)
        text = _text_of(value)
        if text and (allow_structured or isinstance(value, str)):
            return text
    return ""


class A2aEventMapper:
    """Maps low-code ConversationEvent types to A2A task status and JSON-RPC frames."""

    def __init__(self, task_id: str):
        self.task_id = task_id
        self._status = "SUBMITTED"
        # 帧去重位：同一任务只发一次 SUBMITTED、只产出一次终态帧（终态帧唯一）
        self._submitted_emitted = False
        self._terminal_frame_emitted = False

    def is_terminal(self) -> bool:
        """Whether the task has reached a terminal state (COMPLETED or FAILED)."""
        return self._status in ("COMPLETED", "FAILED")

    def make_task_submitted_frame(self) -> dict:
        """First frame: task accepted (notification — only terminal frame carries id)."""
        self._status = "WORKING"
        return {
            "jsonrpc": "2.0",
            "method": "notification",
            "params": {
                "id": self.task_id,
                "status": "SUBMITTED",
            },
        }

    def make_artifact_update_frame(self, text: str) -> dict:
        """Intermediate frame: artifact update during WORKING."""
        return {
            "jsonrpc": "2.0",
            "method": "notification",
            "params": {
                "id": self.task_id,
                "status": "WORKING",
                "artifact": {"parts": [{"type": "text", "text": text}]},
            },
        }

    def make_completed_frame(self, final_text: str, request_id) -> dict:
        """Terminal frame: COMPLETED with final result."""
        self._status = "COMPLETED"
        self._terminal_frame_emitted = True
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "id": self.task_id,
                "status": "COMPLETED",
                "artifact": {"parts": [{"type": "text", "text": final_text}]},
            },
        }

    def make_failed_frame(self, error_msg: str, request_id) -> dict:
        """Terminal frame: FAILED."""
        self._status = "FAILED"
        self._terminal_frame_emitted = True
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {
                "code": -32003,
                "message": error_msg,
                "data": {"code": "TASK_FAILED", "retryable": False},
            },
        }

    def make_input_required_degraded_frame(self, text: str, request_id) -> dict:
        """INPUT_REQUIRED degraded to COMPLETED with prompt."""
        self._status = "COMPLETED"
        self._terminal_frame_emitted = True
        prompt = text + INPUT_REQUIRED_PROMPT_SUFFIX
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "id": self.task_id,
                "status": "COMPLETED",
                "artifact": {
                    "parts": [{"type": "text", "text": prompt}],
                    "metadata": dict(INPUT_REQUIRED_METADATA),
                },
            },
        }

    def map_event(self, event_data: dict, request_id) -> dict | None:
        """Map a low-code SSE event dict to an A2A JSON-RPC frame.

        Returns None for events to skip.
        """
        # 终态帧唯一：终态帧产出后忽略所有晚到事件（多结束类事件 / error 之后的 done 等）
        if self._terminal_frame_emitted:
            return None
        event_type = event_data.get("event") or event_data.get("type", "")
        data = event_data.get("data", event_data)
        if not isinstance(data, dict):
            data = {}

        if event_type in ("START", "WORKFLOW_START", "plan_start", "start", "workflow_start"):
            # 开始类事件可能成对出现（workflow_start + start 等），SUBMITTED 只发一次
            if self._submitted_emitted:
                return None
            self._submitted_emitted = True
            return self.make_task_submitted_frame()
        elif event_type in (
            "MESSAGE", "WORKFLOW_NODE_MESSAGE", "INTERMEDIATE_MESSAGE",
            "plan_message", "node_message", "message", "workflow_node_message",
            "intermediate_message", "agent_node_message",
        ):
            # chat 型工作流的提问节点（Questioner）等待输入时发 message 类事件且 data.should_interrupt=True，
            # 不发 WAITING_USER_INPUT；同样按 INPUT_REQUIRED 降级为带标记的 COMPLETED 终态帧
            if data.get("should_interrupt"):
                return self.make_input_required_degraded_frame(_extract_text(data, allow_structured=True), request_id)
            text = _extract_text(data)
            if text:
                return self.make_artifact_update_frame(text)
            return None
        elif event_type in ("DONE", "done", "end", "plan_done", "workflow_end", "workflow_finished"):
            if data.get("should_interrupt"):
                return self.make_input_required_degraded_frame(_extract_text(data, allow_structured=True), request_id)
            text = _extract_text(data, allow_structured=True)
            # 空的终态事件（如 "end"）不覆盖已有带文本的终态帧：
            # 只标记终态、不置终态帧去重位，后续带文本的终态事件仍可产出帧，由调用方决定是否合成
            if not text:
                # Callers synthesize COMPLETED from last artifact text.
                self._status = "COMPLETED"
                return None
            return self.make_completed_frame(text, request_id)
        elif event_type in ("ERROR", "EXCEPTION", "error", "plan_error", "exception"):
            text = _extract_text(data, allow_structured=True) or "Internal error"
            return self.make_failed_frame(text, request_id)
        elif event_type in (
            "WAITING_USER_INPUT", "AGENT_INTERRUPTED",
            "interrupt", "waiting_user_input", "agent_interrupted",
        ):
            text = _extract_text(data, allow_structured=True)
            return self.make_input_required_degraded_frame(text, request_id)
        return None

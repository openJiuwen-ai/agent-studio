# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Workflow event processor"""

import time
import traceback
from typing import Dict, Any, List, Optional

from jiuwen.serve.controllers.execution.enum import ConversationEvent
from jiuwen.orchestration.flow.enum import NodeType
from openjiuwen.core.common.logging import workflow_logger

from agent_runtime.event_handler.base.enums import EventStatus, EventMapping
from agent_runtime.event_handler.base.constants import (
    NODE_TYPE_KEY,
    node_type_mapping,
    CODE,
    INTERACTION_NODE,
    EXCEPTION_NO_KEY,
    RESPONSE_CONTENT,
    USER_FIELDS,
    EVENT_THROUGH,
)
from agent_runtime.event_handler.base.models import (
    WorkflowMessageDataField,
    WorkflowEndDataField,
    EventField,
    ErrorEventDataField,
)
from agent_runtime.event_handler.base.trace import Trace
from agent_runtime.event_handler.base.mappers import ErrorContextBuilder
from agent_runtime.event_handler.base.field_processor import FieldDataProcessor
from agent_runtime.event_handler.events.base_events import BaseEventsProcessor

# Workflow blocked events — 不转发给客户端
_WORKFLOW_BLOCKED_EVENTS = {"start", "intermediate_message"}


class WorkflowEventsProcessor(BaseEventsProcessor):
    """Workflow event processor."""

    _initialized = False

    @classmethod
    def _initialize_handlers(cls):
        if not super()._initialized:
            super()._initialize_handlers()
        cls._handler_methods = {
            **cls._handler_methods,
            ConversationEvent.WORKFLOW_START.value: cls.process_workflow_start,
            ConversationEvent.MESSAGE.value: cls.process_message,
            ConversationEvent.MESSAGE_END.value: cls.process_message_end,
            ConversationEvent.ERROR.value: cls.process_error_message,
            ConversationEvent.WORKFLOW_END.value: cls.process_workflow_end,
            # Engine success terminal is workflow_finished; keep workflow_end for
            # legacy/error-path frames that still use the jiuwen enum name.
            EventMapping.WORKFLOW_END.value: cls.process_workflow_finished,
            ConversationEvent.DONE.value: cls.process_done,
            ConversationEvent.EXCEPTION.value: cls.process_exception,
        }
        cls._initialized = True

    @classmethod
    def process_event(cls, full_data: Dict[str, Any], trace: Trace, *, collect_node_messages: bool = True) -> Any:
        cls._ensure_initialized()
        event_type = full_data.get("event")
        if event_type in _WORKFLOW_BLOCKED_EVENTS:
            return None
        try:
            handler_method = cls._handler_methods.get(event_type, cls.process_default)
            if handler_method is None:
                workflow_logger.warning(
                    f"unknown jiuwen workflow event, use event through method, event type is {event_type}"
                )
                handler_method = cls._handler_methods.get(EVENT_THROUGH)
            if event_type == ConversationEvent.MESSAGE_END.value:
                return handler_method(full_data, trace, collect_node_messages=collect_node_messages)
            return handler_method(full_data, trace)
        except Exception as e:
            workflow_logger.error(f"workflow event process failed, event type is {event_type}")
            workflow_logger.error("".join(traceback.format_exception(e)))
            trace.error_code = CODE
            trace.error_message = f"workflow event process failed, event type is {event_type}"
            raise

    @classmethod
    def process_default(cls, full_data: Dict[str, Any], trace: Trace) -> Dict[str, Any]:
        if full_data.get("event") == ConversationEvent.WORKFLOW_START.value:
            trace.start_time = full_data.get(
                "createdTime", int(time.time() * 1000)
            )
        return full_data

    @staticmethod
    def _resolve_workflow_id(data: Dict[str, Any], trace: Trace) -> str:
        """解析 workflow_id：data 优先，回退 trace.workflow_id，再回退 trace.instance_id。

        trace.instance_id 在工作流入口由 app_run.py 从路径 workflow_id 赋值，
        即使 workflow_start 帧丢失也能稳定兜底。
        """
        return (
            data.get("workflow_id")
            or (trace.workflow_id if trace else None)
            or (trace.instance_id if trace else None)
        )

    @staticmethod
    def _resolve_workflow_name(data: Dict[str, Any], trace: Trace) -> str:
        """解析 workflow_name：data 优先，回退 trace.workflow_name。"""
        return data.get("workflow_name") or (trace.workflow_name if trace else None)

    @staticmethod
    def _extract_user_fields(data: Dict[str, Any]) -> Optional[dict]:
        """提取 End 节点 user_fields（runner 封装于 data.outputs.user_fields）。"""
        outputs = data.get("outputs")
        user_fields = outputs.get(USER_FIELDS) if isinstance(outputs, dict) else None
        if user_fields is None:
            user_fields = data.get(USER_FIELDS)
        return user_fields if isinstance(user_fields, dict) and user_fields else None

    @classmethod
    def process_workflow_start(cls, full_data: Dict[str, Any], trace: Trace = None) -> Any:
        # WorkflowRunner.run_streaming 的 workflow_start 帧 data 携带
        # workflow_id/workflow_name；写入 trace 供后续 message/end/error 帧复用。
        # trace.instance_id（= 路径 workflow_id）兜底，确保 resume 等无 start 帧场景也能返回。
        src_data = full_data.get("data", {}) or {}
        workflow_id = cls._resolve_workflow_id(src_data, trace)
        workflow_name = cls._resolve_workflow_name(src_data, trace)
        if trace is not None:
            if workflow_id:
                trace.workflow_id = workflow_id
            if workflow_name:
                trace.workflow_name = workflow_name
        # 按条件构造，避免 wire 上出现 workflow_name: null
        # （EventField.data 是普通 dict，model_dump(exclude_none=True) 不会剔除 dict 内部 None）
        data = {"start_time": full_data.get("createdTime")}
        if workflow_id:
            data["workflow_id"] = workflow_id
        if workflow_name:
            data["workflow_name"] = workflow_name
        return EventField(
            event=EventMapping.WORKFLOW_START.value,
            data=data,
            createdTime=full_data.get("createdTime"),
        )

    @classmethod
    def process_message(cls, full_data: Dict[str, Any], trace: Trace = None) -> Any:
        data = full_data.get("data", {})
        node_type = data.get(NODE_TYPE_KEY, "unknown")
        node_type = node_type_mapping.get(node_type, node_type)
        message_data = WorkflowMessageDataField(
            text=data.get("answer"),
            reasoning_content=data.get("think"),
            index=full_data.get("index"),
            node_id=data.get("node_id"),
            node_type=node_type,
            node_name=data.get("node_name"),
            workflow_id=cls._resolve_workflow_id(data, trace),
            workflow_name=cls._resolve_workflow_name(data, trace),
            enable_history=data.get("enable_history"),
            createdTime=full_data.get("createdTime"),
        )
        return EventField(
            event=ConversationEvent.MESSAGE.value,
            data=message_data.model_dump(exclude_none=True, by_alias=True),
            createdTime=full_data.get("createdTime"),
        )

    @classmethod
    def process_message_end(
        cls, full_data: Dict[str, Any], trace: Trace, *, collect_node_messages: bool = True
    ) -> Any:
        data = full_data.get("data", {})
        node_type = data.get(NODE_TYPE_KEY, "unknown")
        node_type = node_type_mapping.get(node_type, node_type)
        message_data = WorkflowMessageDataField(
            summary=data.get("answer"),
            origin=data.get("origin_answer"),
            node_id=data.get("node_id"),
            node_type=node_type,
            node_name=data.get("node_name"),
            is_finished=True,
            workflow_id=cls._resolve_workflow_id(data, trace),
            workflow_name=cls._resolve_workflow_name(data, trace),
            enable_history=data.get("enable_history"),
            createdTime=full_data.get("createdTime"),
        )
        if trace.metadata is None:
            trace.metadata = {}
        trace.metadata["enable_history"] = data.get("enable_history", True)
        # End node: capture final output
        if node_type == node_type_mapping.get(NodeType.END.value):
            final_msg = data.get("answer") if data.get("origin_answer") is None else data.get("origin_answer")
            if trace.outputs is None:
                trace.outputs = {}
            trace.outputs[RESPONSE_CONTENT] = final_msg
            # 为空时保留键（"user_fields": {}），保证响应契约稳定
            trace.outputs[USER_FIELDS] = cls._extract_user_fields(data) or {}
        elif collect_node_messages:
            FieldDataProcessor.process_node_message(node_type=node_type, full_data=full_data, trace=trace)
        FieldDataProcessor.process_history_message(node_type=node_type, full_data=full_data, trace=trace)
        # Interaction node: set waiting status
        if data.get("node_type") in INTERACTION_NODE:
            trace.status = EventStatus.WAITING.value
        return EventField(
            event=EventMapping.MESSAGE_END.value,
            data=message_data.model_dump(exclude_none=True, by_alias=True),
            createdTime=full_data.get("createdTime"),
        )

    @classmethod
    def process_error_message(cls, full_data: Dict[str, Any], trace: Trace) -> List[Dict[str, Any]]:
        trace.task_end = True
        data = full_data.get("data", {})
        node_type = data.get(NODE_TYPE_KEY, "unknown")
        node_type = node_type_mapping.get(node_type, node_type)
        code = data.get("code", 999999)
        error_code, error_msg, error_reason, error_suggestion = (
            ErrorContextBuilder.get_language_context(trace.language, code)
        )
        raw_message = data.get("message", "unknown error")
        if raw_message and raw_message != error_msg:
            # NOTE: 不做 html.escape(与 Java 错误路径及 llm_chain 的既有约定一致)。
            # 前端纯文本插值({{ }})会原样显示实体(&#x27;/&amp;/&lt;),转义反而破坏展示;
            # XSS 防护由前端渲染上下文承担:插值自动编码,innerHTML 路径经 Angular DomSanitizer。
            error_msg = f"{error_msg}：{raw_message}"
        safe_message = raw_message if isinstance(raw_message, str) else str(raw_message)
        error_data_field = ErrorEventDataField(
            node_id=data.get("node_id"),
            node_name=data.get("node_name"),
            node_type=node_type,
            code=code,
            message=safe_message,
            workflow_id=cls._resolve_workflow_id(data, trace),
            workflow_name=cls._resolve_workflow_name(data, trace),
            error_msg=error_msg,
            error_reason=error_reason,
            error_suggestion=error_suggestion,
            error_code=error_code,
        )
        event = EventField(
            event=ConversationEvent.ERROR.value,
            data=error_data_field.model_dump(exclude_none=True, by_alias=True),
            createdTime=full_data.get("createdTime"),
        )
        error_field = [event.model_dump(exclude_none=True, by_alias=True)]
        # Build workflow_finished event
        trace.status = EventStatus.ERROR.value
        trace.error_code = data.get("code", CODE)
        trace.error_message = data.get("message", "unknown error")
        error_field.append(
            cls.process_workflow_end(full_data, trace).model_dump(exclude_none=True, by_alias=True)
        )
        return error_field

    @classmethod
    def process_workflow_end(cls, full_data: Dict[str, Any], trace: Trace) -> Any:
        current_time = full_data.get(
            "createdTime", int(time.time() * 1000)
        )
        trace.dialogue_end = True
        trace.end_time = current_time
        data = full_data.get("data", {}) or {}
        outputs = {RESPONSE_CONTENT: data.get("answer")}
        outputs[USER_FIELDS] = (
            cls._extract_user_fields(data) or (trace.outputs or {}).get(USER_FIELDS) or {}
        )
        workflow_end_data = WorkflowEndDataField(
            status=trace.status,
            error_code=trace.error_code,
            error_message=trace.error_message,
            outputs=outputs,
            metadata=trace.metadata,
            start_time=trace.start_time,
            end_time=current_time,
            execution_id=full_data.get("executionId"),
        )
        return EventField(
            event=EventMapping.WORKFLOW_END.value,
            data=workflow_end_data.model_dump(exclude_none=True, by_alias=True),
            createdTime=full_data.get("createdTime"),
        )

    @classmethod
    def process_workflow_finished(cls, full_data: Dict[str, Any], trace: Trace) -> Dict[str, Any]:
        """Mark a successful workflow terminal without rewriting the public frame.

        The runtime wrapper already emits ``workflow_finished`` with the engine
        payload. Rewriting it through ``process_workflow_end`` would drop fields
        the frontend still reads (for example ``execution_id``). Only the
        dialogue counter needs the terminal marker.
        """
        current_time = full_data.get(
            "createdTime", int(time.time() * 1000)
        )
        if trace is not None:
            trace.dialogue_end = True
            trace.end_time = current_time
        return full_data

    @classmethod
    def process_done(cls, full_data: Dict[str, Any], trace: Trace = None) -> Any:
        return EventField(
            event=EventMapping.DONE.value,
            createdTime=full_data.get("createdTime"),
        )

    @classmethod
    def process_exception(cls, full_data: Dict[str, Any], trace: Trace = None) -> Any:
        trace.task_end = True
        data = full_data.get("data", {})
        data.pop(EXCEPTION_NO_KEY, None)
        return EventField(
            event=ConversationEvent.EXCEPTION.value,
            data=data,
            createdTime=full_data.get("createdTime"),
        )

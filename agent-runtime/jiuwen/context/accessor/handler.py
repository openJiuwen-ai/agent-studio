#!/usr/bin/env python
# coding=utf-8
#  Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
import functools
from typing import Dict, Optional, Callable

from jiuwen.context.base import ContextWindow, ContextHandleType
from jiuwen.context.history import ConversationHistory
from jiuwen.context.memory import MemoryContext

_CONTEXT_HANDLERS: Dict[ContextHandleType, Callable] = dict()


def register_context_handler(name: ContextHandleType, func=None):
    """register a context handler function"""

    @functools.wraps(func)
    def register_context_handler_method(func: Callable):
        _CONTEXT_HANDLERS[name] = func
        return func

    return register_context_handler_method


class ContextHandler:
    def __init__(
        self,
        history: ConversationHistory,
        memory: MemoryContext,
    ) -> None:
        self._history = history
        self._memory = memory

    def get_handler(self, handle_type: ContextHandleType) -> Optional[Callable]:
        """get context operation handler"""
        # update_strategy 以字符串流转（BaseAsyncProcessorConfig 字段），
        # 此处统一归一化为枚举后查表，避免字符串查不到而静默回落 no-op
        if not isinstance(handle_type, ContextHandleType):
            try:
                handle_type = ContextHandleType(handle_type)
            except ValueError:
                return None
        handler = _CONTEXT_HANDLERS.get(handle_type, None)
        if handler is None:
            return None
        return functools.partial(handler, self)

    @register_context_handler(ContextHandleType.UPDATE_NOTHING)
    def update_nothing(self, context: ContextWindow):
        """update nothing to context"""
        pass

    @register_context_handler(ContextHandleType.UPDATE_COMPRESSED_HISTORY)
    def update_compressed_history(self, context: ContextWindow):
        """压缩结果原子整体替换会话历史（Issue #1475）。

        压缩器产出的 ContextWindow.chat_history 为新历史全量列表，整体替换
        避免逐条修改的中间态；替换前按对象身份合并压缩期间新追加的消息，
        避免并发追加丢失。
        """
        if context is None or not context.chat_history:
            return
        new_msgs = list(context.chat_history)
        current = self._history.msgs
        if current is not None and new_msgs:
            last_tail = new_msgs[-1]
            for idx in range(len(current) - 1, -1, -1):
                if current[idx] is last_tail:
                    new_msgs.extend(current[idx + 1:])
                    break
        self._history.msgs = new_msgs

    def create_context_window(self):
        """create context window"""
        return ContextWindow(
            chat_history=self._history.get_messages(),
        )

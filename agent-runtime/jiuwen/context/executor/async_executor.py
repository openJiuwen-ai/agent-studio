#!/usr/bin/env python
# coding=utf-8
#  Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
import asyncio
from typing import List, Optional

from jiuwen.common.llm_service.language_model.base import BaseChatModel
from jiuwen.common.log.base import logger
from jiuwen.context.accessor.handler import ContextHandler
from jiuwen.context.base import ContextConstant
from jiuwen.context.processor.base import AsyncContextProcessor, AsyncProcessCallbacks


class AsyncContextExecutor:
    def __init__(self, handler: ContextHandler, model: Optional[BaseChatModel] = None):
        self._model: Optional[BaseChatModel] = model
        self._handler: ContextHandler = handler
        self._pending_processors: List[AsyncContextProcessor] = []
        self._main_coroutine: Optional[asyncio.Future] = None
        self._is_running = False
        # 活跃轮次保护：用户轮次进行中暂停后台处理（压缩只发生在轮次边界）
        self._paused = False
        # 显式停止标记：end_run 之后 ensure_running 不得再拉起循环，
        # 在途任务完成/异常回调也不得把处理器回填到待处理列表
        self._stopped = False

    def pause(self):
        """pause async processing (active conversation round in flight)"""
        self._paused = True

    def resume(self):
        """resume async processing"""
        self._paused = False

    def ensure_running(self):
        """兜底重试任务循环启动（初始化时无事件循环的场景）。"""
        if self._stopped:
            return
        if not self._main_coroutine and self._pending_processors:
            self.start_run()

    def start_run(self):
        """start async task loop"""
        if not self._pending_processors or self._main_coroutine:
            return
        # 一次 start 意图即代表"应运行"：清除此前的停止标记，使无循环时的失败
        # 仍可被后续 ensure_running 兜底重试
        self._stopped = False
        # 先探测事件循环再创建协程对象，避免无循环时留下未被 await 的协程（RuntimeWarning）
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as e:
            self._is_running = False
            logger.error("cannot start async context processing: %s", e)
            return
        self._is_running = True
        self._main_coroutine = loop.create_task(self._start())

    def end_run(self):
        """end async task loop"""
        self._is_running = False
        # 无论循环是否已启动，停止后都清空待处理列表：避免 resume 的兜底重试把
        # 已停止的循环重新拉起，或再次 start 时叠加重复的处理器实例
        self._stopped = True
        self._pending_processors = []
        if not self._main_coroutine:
            return
        if not self._main_coroutine.cancel():
            logger.error("cannot end async context processing.")
            return
        self._main_coroutine = None

    def add_processor(self, processor: AsyncContextProcessor):
        """add a processor to pending processors list"""
        if not processor:
            return
        processor.set_callbacks(
            AsyncProcessCallbacks(
                finished_callback=self._process_finished,
                exception_callback=self._process_abnormal,
                data_update_callback=self._handler.get_handler(
                    processor.get_update_strategy()
                ),
            )
        )
        self._pending_processors.append(processor)

    async def _start(self):
        """entry task of async task loop"""
        while self._is_running:
            if not self._paused:
                pending_processors = self._pending_processors
                self._pending_processors = []
                for async_processor in pending_processors:
                    context_window = self._handler.create_context_window()
                    # condition 为父类约定的 async 方法，必须 await：未 await 时协程对象
                    # 恒为真值，条件判断形同虚设
                    if not await async_processor.condition(context_window):
                        self._pending_processors.append(async_processor)
                        continue
                    asyncio.create_task(async_processor(context_window))

            await asyncio.sleep(ContextConstant.DEFAULT_ASYNC_TASK_LOOP_PERIOD)

    def _process_finished(self, async_processor: AsyncContextProcessor):
        """process finished callback"""
        if self._stopped:
            return
        self._pending_processors.append(async_processor)

    def _process_abnormal(self, async_processor: AsyncContextProcessor):
        """process abnormal callback"""
        if self._stopped:
            return
        self._pending_processors.append(async_processor)

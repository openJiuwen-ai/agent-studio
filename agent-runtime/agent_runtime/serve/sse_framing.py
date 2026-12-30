# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SSE 帧编号与心跳：给既有事件流补 ``id:`` 与空闲保活帧。

编号与心跳都放在 HTTP 边界做，不改各 runner/handler 的事件产出逻辑：
runner 只负责产出 ``data: {...}\\n\\n``，谁需要重连语义谁在这里包一层。
"""

import asyncio
from collections.abc import AsyncIterator

import anyio

# nginx 默认按 proxy_read_timeout 掐掉长时间无字节的连接（现网 600s），
# 这里按 15s 发一个注释帧，保证长工具调用期间连接与前端心跳都不中断
HEARTBEAT_SECONDS = 15

# Python 侧原先没有这两个头：缺 X-Accel-Buffering 时 nginx 会缓冲事件，
# 前端表现为「攒一批突然吐出」；Cache-Control 与 Java 侧 SseEmitterUTF8 对齐
SSE_RESPONSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
}

# 生产者收尾时塞进队列的哨兵：让消费侧立刻醒，而不是等下一次心跳超时
_DONE = object()


def sse_headers(extra: dict | None = None) -> dict:
    """合并调用方的响应头（如 OTel trace 头），本模块的头优先。"""
    merged = dict(extra or {})
    merged.update(SSE_RESPONSE_HEADERS)
    return merged


def _with_id(frame, seq: int):
    """在帧前插入 ``id:``，bytes 与 str 两种形态都保持原类型。

    已带 ``id:`` 的帧先剥掉原有编号再写新序号：同一份流如果被两层封装
    （HTTP 出口 + 外层 handler），不会出现 ``id: 1\\nid: 1\\ndata: ...``。
    注释帧（``: keep-alive``）不挂编号：SSE 客户端会把它当成「注释却更新了
    lastEventId」的脏帧。
    """
    body = _strip_id(bytes(frame) if isinstance(frame, bytearray) else frame)
    if _is_comment_frame(body):
        return body
    prefix = f"id: {seq}\n"
    if isinstance(body, bytes):
        return prefix.encode("utf-8") + body
    return prefix + body


def _is_comment_frame(frame) -> bool:
    """首行以 ``:`` 开头即注释帧（心跳）。"""
    if isinstance(frame, bytes):
        return frame.split(b"\n", 1)[0].startswith(b":")
    return frame.split("\n", 1)[0].startswith(":")


def _strip_id(frame):
    """去掉帧首已有的 ``id:`` 行（可能不止一行）。"""
    if isinstance(frame, bytes):
        lines = frame.split(b"\n")
        index = 0
        while index < len(lines) and lines[index].startswith(b"id:"):
            index += 1
        return b"\n".join(lines[index:])
    lines = frame.split("\n")
    index = 0
    while index < len(lines) and lines[index].startswith("id:"):
        index += 1
    return "\n".join(lines[index:])


async def with_event_ids(
    source: AsyncIterator, heartbeat_seconds: float = HEARTBEAT_SECONDS
) -> AsyncIterator:
    """给事件流加单调递增的 ``id:``，空闲时插入 ``: keep-alive`` 注释帧。

    生产者放在独立 task 里跑、经有界队列回传：直接对 ``__anext__`` 做超时等待会把
    取消信号打进异步生成器，超时一次流就结束了。队列给了上限，消费慢时生产者会
    在 put 上等待，不会无限堆积。

    结束信号同时用「队列哨兵」和「生产者收尾事件」两条路：队列有空位时哨兵能立刻
    叫醒消费侧，不用空等一个心跳周期；队列满时哨兵放不进去也没关系——消费侧还有
    数据要发，排空后看收尾事件即可结束，不会出现「流永不结束」。
    """
    if heartbeat_seconds <= 0:
        raise ValueError("heartbeat_seconds must be positive")

    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    producer_done = asyncio.Event()

    async def pump():
        try:
            async for item in source:
                await queue.put(item)
        finally:
            # 异常也走这里：由消费侧 task.result() 重新抛出，不经队列中转
            producer_done.set()
            try:
                queue.put_nowait(_DONE)
            except asyncio.QueueFull:
                pass

    task = asyncio.create_task(pump())
    seq = 0
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), heartbeat_seconds)
            except TimeoutError:
                # 生产者已收尾且没积压：立刻结束，不必等下一次超时
                if producer_done.is_set() and queue.empty():
                    break
                yield ": keep-alive\n\n"
                continue
            if item is _DONE:
                break
            # 注释帧不占编号：内层心跳穿过外层封装时应原样透传
            if _is_comment_frame(item):
                yield item
            else:
                seq += 1
                yield _with_id(item, seq)
            # 生产者已收尾且没有积压：立刻结束，不必等下一次超时
            if producer_done.is_set() and queue.empty():
                break
        task.result()  # 生产者异常在这里抛出
    finally:
        # 客户端断开时 anyio 会在每个 await 反复投取消，收尾必须屏蔽取消，
        # 否则 task 与上游生成器的 finally（注销执行、落库等）走不完
        with anyio.CancelScope(shield=True):
            task.cancel()
            # 关闭路径上不再抛业务异常：真正需要让调用方看见的异常已经由上面的
            # task.result() 抛出，这里只负责等任务收尾
            await asyncio.gather(task, return_exceptions=True)
            aclose = getattr(source, "aclose", None)
            if aclose is not None:
                await aclose()

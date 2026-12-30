# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""SSE 帧编号与心跳的单元测试。"""

import asyncio

from agent_runtime.serve.sse_framing import (
    SSE_RESPONSE_HEADERS,
    sse_headers,
    with_event_ids,
)


async def _source(frames, delay=0):
    for frame in frames:
        if delay:
            await asyncio.sleep(delay)
        yield frame


def _collect(source, heartbeat_seconds=15):
    async def run():
        return [chunk async for chunk in with_event_ids(source, heartbeat_seconds)]

    return asyncio.run(run())


def test_bytes_frames_get_increasing_ids():
    frames = [b"data: {\"a\":1}\n\n", b"data: {\"a\":2}\n\n"]
    out = _collect(_source(frames))
    assert out == [
        b'id: 1\ndata: {"a":1}\n\n',
        b'id: 2\ndata: {"a":2}\n\n',
    ]


def test_str_frames_keep_str_type():
    out = _collect(_source(["data: {}\n\n"]))
    assert out == ["id: 1\ndata: {}\n\n"]


def test_heartbeat_frame_while_source_idle():
    async def slow():
        await asyncio.sleep(0.05)
        yield b"data: {}\n\n"

    out = _collect(slow(), heartbeat_seconds=0.01)
    assert ": keep-alive\n\n" in out
    assert out[-1] == b"id: 1\ndata: {}\n\n"


def test_source_exception_propagates():
    async def boom():
        yield b"data: {}\n\n"
        raise ValueError("producer failed")

    async def run():
        return [chunk async for chunk in with_event_ids(boom(), 5)]

    try:
        asyncio.run(run())
    except ValueError as exc:
        assert str(exc) == "producer failed"
    else:
        raise AssertionError("producer exception should propagate")


def test_headers_keep_caller_values_and_add_ours():
    merged = sse_headers({"X-OTel-Trace-Id": "abc"})
    assert merged["X-OTel-Trace-Id"] == "abc"
    for key, value in SSE_RESPONSE_HEADERS.items():
        assert merged[key] == value


def test_existing_id_line_is_replaced_not_duplicated():
    """同一份流被两层封装时，不应出现 id: 1\nid: 1\n... 这类脏帧。"""
    out = _collect(_source([b"id: 7\ndata: {}\n\n"]))
    assert out == [b"id: 1\ndata: {}\n\n"]


def test_comment_frame_is_not_given_id():
    """内层心跳穿过外层封装时不能被挂上 id，否则客户端会认为 lastEventId 变了。"""
    out = _collect(_source([b": keep-alive\n\n", b"data: {}\n\n"]))
    assert out == [b": keep-alive\n\n", b"id: 1\ndata: {}\n\n"]


def test_zero_heartbeat_rejected():
    try:
        _collect(_source([b"data: {}\n\n"]), heartbeat_seconds=0)
    except ValueError as exc:
        assert "heartbeat_seconds" in str(exc)
    else:
        raise AssertionError("heartbeat_seconds<=0 should be rejected")


def test_early_close_cancels_pump_and_closes_source():
    """消费端提前退出（客户端断开）后，生产者任务与上游生成器都要收尾。"""
    closed = {"value": False}

    async def endless():
        try:
            for _ in range(200):
                yield b"data: {}\n\n"
                await asyncio.sleep(0)
        finally:
            closed["value"] = True

    async def run():
        stream = with_event_ids(endless(), heartbeat_seconds=5)
        first = await anext(stream)
        await stream.aclose()
        return first

    first = asyncio.run(run())
    assert first == b"id: 1\ndata: {}\n\n"
    assert closed["value"] is True


async def _drain_with_timeout(stream, timeout):
    return await asyncio.wait_for(_drain(stream), timeout=timeout)


async def _drain(stream):
    return [chunk async for chunk in stream]


def test_long_stream_over_queue_capacity_terminates():
    """队列（64）满过之后流必须正常结束，不能靠哨兵——哨兵丢了就是永不退出。"""
    frames = [b'data: {"i":%d}\n\n' % i for i in range(500)]
    out = asyncio.run(
        _drain_with_timeout(with_event_ids(_source(frames), heartbeat_seconds=0.05), 10)
    )
    assert len(out) == len(frames)
    assert out[0] == b'id: 1\ndata: {"i":0}\n\n'
    assert out[-1] == b'id: 500\ndata: {"i":499}\n\n'


def test_producer_error_after_full_queue_still_propagates():
    """队列被灌满后生产者报错，异常仍要传到消费侧，而不是静默变成空流。"""

    async def boom():
        for i in range(300):
            yield b'data: {"i":%d}\n\n' % i
        raise RuntimeError("producer failed after backlog")

    async def run():
        return [chunk async for chunk in with_event_ids(boom(), heartbeat_seconds=0.05)]

    try:
        asyncio.run(run())
    except RuntimeError as exc:
        assert str(exc) == "producer failed after backlog"
    else:
        raise AssertionError("producer error must propagate")


def test_stream_tail_is_not_delayed_by_heartbeat():
    """最后一帧之后源就结束，流必须立刻收尾，不能空等一个心跳周期。"""

    async def one_frame():
        yield b"data: {}\n\n"

    async def run():
        started = asyncio.get_running_loop().time()
        out = [chunk async for chunk in with_event_ids(one_frame(), 5)]
        return out, asyncio.get_running_loop().time() - started

    out, elapsed = asyncio.run(run())
    assert out == [b"id: 1\ndata: {}\n\n"]
    # 有 bug 时会等满一个心跳周期（5s），这里只要求明显短于它
    assert elapsed < 2, f"流尾被拖了 {elapsed:.2f}s"


def test_no_task_left_pending_after_stream():
    """流结束后不该留下取帧/收尾等待任务。"""

    async def three_frames():
        for i in range(3):
            yield f"data: {{\"i\": {i}}}\n\n".encode()

    async def run():
        before = asyncio.all_tasks()
        out = [chunk async for chunk in with_event_ids(three_frames(), 0.05)]
        await asyncio.sleep(0)
        return out, asyncio.all_tasks() - before

    out, leftover = asyncio.run(run())
    assert len(out) == 3
    assert not leftover, f"仍有未结束的任务: {leftover}"


def test_close_after_producer_error_does_not_reraise():
    """异常已在消费路径抛出，关闭时不该再抛一次同一个异常。"""

    async def boom():
        yield b"data: {}\n\n"
        raise ValueError("boom")

    async def run():
        stream = with_event_ids(boom(), 5)
        seen = []
        try:
            async for chunk in stream:
                seen.append(chunk)
        except ValueError:
            pass
        await stream.aclose()
        return seen

    assert asyncio.run(run()) == [b"id: 1\ndata: {}\n\n"]

"""Worker-local FIFO admission. Only physical completion returns a slot."""

import asyncio
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import Context
from dataclasses import dataclass, field
from uuid import uuid4

logger = logging.getLogger(__name__)

DEFAULT_SHUTDOWN_GRACE: float = 15.0


@dataclass
class _Job:
    fn: Callable[[threading.Event, float], object] | Callable[[], Callable]
    timeout: float
    reply: asyncio.Future
    queue_deadline: float
    outer_deadline: float
    submitted: float
    prepare: bool = False
    prepared: Future | None = None
    id: str = field(default_factory=lambda: uuid4().hex)
    stop: threading.Event = field(default_factory=threading.Event)
    gate: threading.Lock = field(default_factory=threading.Lock)
    started: float = 0.0
    finished: float = 0.0
    timer: asyncio.TimerHandle | None = None


class CodeThreadPool:
    def __init__(self, config):
        self.config = config
        self.queue_timeout = config.queue_timeout
        self.shutdown_grace = DEFAULT_SHUTDOWN_GRACE
        self.loop = asyncio.get_running_loop()
        self.executor = ThreadPoolExecutor(
            config.workers, thread_name_prefix="workflow-code"
        )
        # One copy at a time can run ahead while all execution slots are busy.
        # Keep the backlog in pending, never in an unbounded executor queue.
        self.snapshot_executor = ThreadPoolExecutor(1, thread_name_prefix="workflow-snapshot")
        self.preparing = None
        self.pending = OrderedDict()
        self.running = {}
        self.closed = False
        self.drained = asyncio.Event()
        self.drained.set()

    def snapshot(self):
        return {
            "inflight": len(self.running),
            "queued": len(self.pending),
            "active_after_cancel": sum(j.stop.is_set() for j in self.running.values()),
        }

    async def submit(self, fn, timeout, *, deadline=float("inf"), prepare=False):
        """With prepare=True, fn builds the actual job after admission, off the loop."""
        if self.closed or self.loop is not asyncio.get_running_loop():
            raise RuntimeError("CODE_POOL_UNAVAILABLE")
        if (
            len(self.running) >= self.config.workers
            and len(self.pending) >= self.config.queue_size
        ):
            logger.warning(
                "CODE_POOL_BUSY inflight=%d queued=%d",
                len(self.running),
                len(self.pending),
            )
            raise RuntimeError("CODE_POOL_BUSY")
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError("CODE_QUEUE_TIMEOUT")
        job = _Job(
            fn,
            timeout,
            self.loop.create_future(),
            min(now + self.queue_timeout, deadline),
            deadline,
            now,
            prepare=prepare,
        )
        job.timer = self.loop.call_later(job.queue_deadline - now, self._expire, job)
        self.pending[job.id] = job
        self._dispatch()
        try:
            return await job.reply
        except asyncio.CancelledError:
            self._cancel(job)
            raise

    def _cancel(self, job, reason=None):
        with job.gate:
            job.stop.set()
        job.timer.cancel()
        self.pending.pop(job.id, None)
        if not job.reply.done():
            if reason:
                exc = (
                    RuntimeError if reason == "CODE_POOL_UNAVAILABLE" else TimeoutError
                )
                job.reply.set_exception(exc(reason))
            else:
                job.reply.cancel()

    def _expire(self, job):
        # A thread may have started before its notification reached the loop.
        with job.gate:
            if job.finished or job.stop.is_set():
                return
            deadline = job.started + job.timeout if job.started else job.queue_deadline
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                job.stop.set()
        if remaining > 0:
            job.timer = self.loop.call_later(remaining, self._expire, job)
        else:
            self._cancel(
                job, "CODE_RUN_TIMEOUT" if job.started else "CODE_QUEUE_TIMEOUT"
            )

    def _dispatch(self):
        while (
            not self.closed and self.pending and len(self.running) < self.config.workers
        ):
            key, job = self.pending.popitem(last=False)
            if job.reply.done() or time.monotonic() >= job.queue_deadline:
                self._cancel(job, "CODE_QUEUE_TIMEOUT")
                continue
            self.running[key] = job
            self.drained.clear()
            try:
                future = self.executor.submit(Context().run, self._execute, job)
            except RuntimeError:
                self._cancel(job, "CODE_POOL_UNAVAILABLE")
                self.running.pop(key)
                logger.exception("Failed to submit code job %s", job.id)
                if not self.running and self.preparing is None:
                    self.drained.set()
                continue
            future.add_done_callback(lambda f, j=job: self._notify(self._finish, j, f))

        self._prepare_next()

    def _prepare_next(self):
        if self.closed or self.preparing is not None:
            return
        for job in self.pending.values():
            if job.prepare and job.prepared is None and time.monotonic() < job.queue_deadline:
                # If dispatched during the copy, the worker consumes the same
                # future. Only the worker waits or handles a copy exception.
                try:
                    future = self.snapshot_executor.submit(Context().run, job.fn)
                except RuntimeError:
                    # Prefetch is optional. Let the execution worker copy instead.
                    logger.exception("Cannot prefetch code inputs for job %s", job.id)
                    return
                self.preparing = future
                self.drained.clear()
                job.prepared = future
                future.add_done_callback(lambda _: self._notify(self._prepared))
                break

    def _prepared(self):
        self.preparing = None
        self._prepare_next()
        if not self.running and self.preparing is None:
            self.drained.set()

    def _notify(self, callback, *args):
        try:
            self.loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            if not self.loop.is_closed():
                raise

    def _started(self, job):
        if job.id in self.running:
            job.timer.cancel()
            self._expire(job)

    def _execute(self, job):
        with job.gate:
            now = time.monotonic()
            if job.stop.is_set() or now >= job.queue_deadline:
                raise TimeoutError("CODE_QUEUE_TIMEOUT")
            job.started = now
            job.timeout = min(job.timeout, job.outer_deadline - now)
        self._notify(self._started, job)
        try:
            if job.prepared is not None:
                fn = job.prepared.result()
            else:
                fn = job.fn() if job.prepare else job.fn
            return fn(job.stop, now + job.timeout)
        except BaseException as exc:
            if isinstance(exc, Exception) and not isinstance(exc, StopIteration):
                raise
            raise RuntimeError("CODE_EXECUTION_FAILED") from exc
        finally:
            with job.gate:
                job.finished = time.monotonic()

    def _finish(self, job, future):
        self.running.pop(job.id)
        job.timer.cancel()
        if not job.reply.done():
            if job.started and job.finished >= job.started + job.timeout:
                job.reply.set_exception(TimeoutError("CODE_RUN_TIMEOUT"))
            elif future.cancelled():
                job.reply.cancel()
            elif future.exception() is not None:
                job.reply.set_exception(future.exception().with_traceback(None))
            else:
                job.reply.set_result(future.result())
        logger.info(
            "code pool job=%s queue_ms=%.1f run_ms=%.1f cancelled=%s inflight=%d queued=%d",
            job.id,
            ((job.started or time.monotonic()) - job.submitted) * 1000,
            (job.finished - job.started) * 1000 if job.started else 0.0,
            job.stop.is_set(),
            len(self.running),
            len(self.pending),
        )
        if not self.running and self.preparing is None:
            self.drained.set()
        self._dispatch()

    async def close(self):
        self.closed = True
        for job in [*self.pending.values(), *self.running.values()]:
            self._cancel(job)
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.snapshot_executor.shutdown(wait=False, cancel_futures=True)
        if self.running or self.preparing is not None:
            try:
                await asyncio.wait_for(self.drained.wait(), self.shutdown_grace)
            except TimeoutError:
                logger.warning(
                    "Code pool shutdown with %d unfinished jobs, snapshot_active=%s",
                    len(self.running), self.preparing is not None,
                )


_pool = None


def start_pool(config):
    global _pool
    if _pool is not None and (not _pool.closed or not _pool.drained.is_set()):
        raise RuntimeError("Code thread pool already started")
    _pool = CodeThreadPool(config)
    return _pool


def get_pool():
    if _pool is None:
        raise RuntimeError("CODE_POOL_UNAVAILABLE")
    return _pool


async def stop_pool():
    global _pool
    if _pool is not None:
        await _pool.close()
        if _pool.drained.is_set():
            _pool = None

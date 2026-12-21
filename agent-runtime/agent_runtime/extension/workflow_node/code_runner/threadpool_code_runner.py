"""Trusted local code runner for per-invocation execution.

Runs user code in the per-worker dedicated threadpool without a global exec
lock, using per-invocation namespaces, private print capture, cooperative
time.sleep cancellation, and a task-local os.system shim (no global patching).
"""

import builtins
import copy
import io
import math
import os
import sys
import time
from dataclasses import dataclass

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error

from .base_code_runner import CodeRunner
from .threadpool_manager import get_pool

DEFAULT_LOG_BYTES: int = 65536


@dataclass(frozen=True)
class CodeRunResult:
    outputs: dict
    function_log: str
    log_truncated: bool


class _ModuleProxy:
    """Thin read-only proxy that overrides specific attributes of a module."""

    def __init__(self, real_module, overrides: dict):
        object.__setattr__(self, "_real", real_module)
        object.__setattr__(self, "_overrides", overrides)

    def __dir__(self):
        return sorted(set(dir(self._real)).union(self._overrides))

    def __getattr__(self, name: str):
        if name == "__all__":
            # IMPORT_STAR otherwise falls back to the proxy's own __dict__.
            real = object.__getattribute__(self, "_real")
            exports = getattr(real, "__all__", None)
            if exports is not None:
                return exports
            return [n for n in dir(self) if not n.startswith("_")]
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        return getattr(object.__getattribute__(self, "_real"), name)


def _disabled_os_system(*_args, **_kwargs) -> int:
    return -1


def _execute(
    code: str,
    args: dict,
    stop,
    deadline: float,
    *,
    log_bytes: int = DEFAULT_LOG_BYTES,
) -> CodeRunResult:
    buffer = bytearray()
    truncated = False

    def capture(*values, sep=" ", end="\n", file=None, flush=False):
        nonlocal truncated
        if file is not None:
            builtins.print(*values, sep=sep, end=end, file=file, flush=flush)
            return
        if truncated:
            return
        raw = (
            (sep if sep is not None else " ").join(map(str, values))
            + (end if end is not None else "\n")
        ).encode("utf-8")
        space = log_bytes - len(buffer)
        buffer.extend(raw[:space])
        truncated = len(raw) > space

    def cancellable_sleep(seconds):
        if seconds < 0 or not math.isfinite(seconds):
            raise ValueError("invalid sleep duration")
        wake_at = time.monotonic() + seconds
        while True:
            now = time.monotonic()
            if stop.is_set() or now >= deadline:
                raise TimeoutError("CODE_RUN_TIMEOUT")
            if now >= wake_at:
                return
            stop.wait(min(wake_at, deadline) - now)

    time_proxy = _ModuleProxy(time, {"sleep": cancellable_sleep})
    os_proxy = _ModuleProxy(os, {"system": _disabled_os_system})

    def wrapped_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        if level == 0:
            if name == "time":
                return time_proxy
            if name == "os":
                return os_proxy
            if name.startswith("os.") and not fromlist:
                builtins.__import__(name, globals_, locals_, fromlist, level)
                return os_proxy
        return builtins.__import__(name, globals_, locals_, fromlist, level)

    private_builtins = dict(vars(builtins))
    private_builtins["print"] = capture
    private_builtins["__import__"] = wrapped_import

    namespace = {
        "__builtins__": private_builtins,
        "__name__": "__main__",
        "args": args,
        "sys": sys,
        "io": io,
    }

    if stop.is_set() or time.monotonic() >= deadline:
        raise TimeoutError("CODE_RUN_TIMEOUT")
    compiled = compile(code, "<workflow-code>", "exec")
    exec(compiled, namespace, namespace)  # noqa: S102 - trusted local mode aligned with inprocess
    if stop.is_set() or time.monotonic() >= deadline:
        raise TimeoutError("CODE_RUN_TIMEOUT")
    main_fn = namespace.get("main")
    if main_fn is None:
        raise KeyError("main")
    result = main_fn(args)
    if not isinstance(result, dict):
        raise build_error(
            StatusCode.WORKFLOW_COMPONENT_SCHEMA_INVALID,
            comp_id="flow_code",
            reason="main() must return a dict",
            workflow="n/a",
        )
    return CodeRunResult(
        result,
        buffer.decode("utf-8", errors="ignore"),
        truncated,
    )


class ThreadPoolCodeRunner(CodeRunner):
    async def run_with_result(self, user_code, inputs, timeout=None):
        from agent_runtime.common.config import settings
        from jiuwen.extension.patches.workflow_sub_stream_patch import workflow_deadline

        pool = get_pool()
        limit = (
            settings.security_sandbox.timeout_seconds
            if timeout is None
            else timeout
        )
        if limit <= 0:
            raise TimeoutError("CODE_RUN_TIMEOUT")

        def prepare():
            snapshot = copy.deepcopy(inputs)
            return lambda stop, deadline: _execute(
                user_code, snapshot, stop, deadline, log_bytes=DEFAULT_LOG_BYTES
            )

        return await pool.submit(prepare, limit, deadline=workflow_deadline.get(), prepare=True)

    async def run(self, user_code, inputs, timeout=None):
        return (await self.run_with_result(user_code, inputs, timeout)).outputs

"""Contract tests for the opt-in per-worker pool."""

import asyncio
import os
import sys
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from pydantic import ValidationError

from agent_runtime.common.config import (
    CodeExecutionSettings,
    CodeThreadPoolSettings,
    settings,
)
from agent_runtime.extension.workflow_node.code_runner.runner import LocalRunner
from agent_runtime.extension.workflow_node.code_runner.threadpool_code_runner import (
    ThreadPoolCodeRunner,
)
from agent_runtime.extension.workflow_node.code_runner.threadpool_manager import (
    start_pool,
    stop_pool,
)
from agent_runtime.extension.workflow_node.flow_code import (
    USER_FIELDS,
    FlowCode,
    FlowCodeConfig,
)


async def test_config(monkeypatch):
    monkeypatch.delenv("LOCAL_CODE_EXEC_MODE", raising=False)
    assert CodeExecutionSettings().local_exec_mode == "threadpool"
    monkeypatch.setenv("LOCAL_CODE_EXEC_MODE", "inprocess")
    assert CodeExecutionSettings().local_exec_mode == "inprocess"
    monkeypatch.setenv("LOCAL_CODE_EXEC_MODE", "threadpool")
    assert CodeExecutionSettings().local_exec_mode == "threadpool"
    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_TIMEOUT", "0.25")
    assert CodeThreadPoolSettings().queue_timeout == 0.25
    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_TIMEOUT", "0")
    with pytest.raises(ValidationError):
        CodeThreadPoolSettings()
    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_TIMEOUT", "5")
    monkeypatch.setenv("CODE_THREADPOOL_WORKERS", "0")
    with pytest.raises(ValidationError):
        CodeThreadPoolSettings()


@pytest_asyncio.fixture(name="pool")
async def _pool_fixture(monkeypatch):
    monkeypatch.setattr(settings.code_execution, "local_exec_mode", "threadpool")
    monkeypatch.setattr(settings.code_execution, "allow_local_exec", True)
    monkeypatch.setattr(settings.security_sandbox, "server", "")
    monkeypatch.setattr(settings.security_sandbox, "timeout_seconds", 5)
    monkeypatch.setattr(settings.code_execution, "local_exec_timeout", 5)
    manager = start_pool(CodeThreadPoolSettings(workers=2, queue_size=1, queue_timeout=1.0))
    try:
        yield manager
    finally:
        await stop_pool()


pytestmark = pytest.mark.asyncio


class _WorkerCrash(BaseException):
    """Non-Exception BaseException used to verify worker containment."""


def _get_code_runner(flow_code):
    return vars(flow_code).get("_code_runner")


def _set_code_runner(flow_code, runner):
    vars(flow_code).update(_code_runner=runner)


def _call_ensure_code_runner(flow_code):
    vars(type(flow_code)).get("_ensure_code_runner")(flow_code)


async def _call_execute_with_log(flow_code, user_fields):
    return await vars(type(flow_code)).get("_execute_with_log")(flow_code, user_fields)


async def test_parallel_jobs(pool):
    barrier = threading.Barrier(2, timeout=2)

    def task(stop, deadline):
        barrier.wait()
        return threading.current_thread().name

    names = await asyncio.gather(pool.submit(task, 4), pool.submit(task, 4))
    assert len(set(names)) == 2
    assert all(n.startswith("workflow-code") for n in names)


async def test_same_cached_node(pool):
    stdout, system = sys.stdout, os.system
    node = FlowCode(
        FlowCodeConfig(
            exec_env="local",
            code="""def main(args):
    import time
    print(args['input'])
    time.sleep(0.05)
    return {'output':args['input']}""",
        )
    )

    async def call(v):
        session = MagicMock()
        session.trace = AsyncMock()
        output = await node.invoke({USER_FIELDS: {"input": v}}, session, None)
        session.trace.assert_any_await(data={"function_log": v + "\n"})
        return output[USER_FIELDS]["output"]

    assert await asyncio.gather(call("first"), call("second")) == ["first", "second"]
    assert (sys.stdout, os.system) == (stdout, system)
    assert isinstance(LocalRunner().create(None), ThreadPoolCodeRunner)


async def test_queue_cancel_and_timeout(pool):
    release = threading.Event()

    def block(stop, deadline):
        release.wait(3)

    tasks = [asyncio.create_task(pool.submit(block, 4)) for _ in range(2)]
    try:
        await asyncio.sleep(0)
        queued = asyncio.create_task(
            pool.submit(lambda *_: pytest.fail("cancelled job executed"), 4)
        )
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="BUSY"):
            await pool.submit(block, 4)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        pool.queue_timeout = 0.05
        with pytest.raises(TimeoutError, match="QUEUE_TIMEOUT"):
            await pool.submit(block, 4)
        assert pool.snapshot()["queued"] == 0
    finally:
        release.set()
        await asyncio.gather(*tasks)


async def test_cancelled_running_job_keeps_slot(pool):
    release = threading.Event()

    def block(stop, deadline):
        release.wait(3)

    try:
        with pytest.raises(TimeoutError, match="RUN_TIMEOUT"):
            await pool.submit(block, 0.1)
        assert pool.snapshot()["active_after_cancel"] == 1
    finally:
        release.set()
        await asyncio.wait_for(pool.drained.wait(), 1)


async def test_cooperative_sleep(pool):
    runner = ThreadPoolCodeRunner()
    with pytest.raises(TimeoutError, match="RUN_TIMEOUT"):
        await runner.run(
            "import time\ndef main(args): time.sleep(4); return {}", {}, 0.1
        )
    await asyncio.wait_for(pool.drained.wait(), 1)
    assert pool.snapshot()["inflight"] == 0


async def test_star_import_preserves_proxy_and_preloaded_modules(pool):
    runner = ThreadPoolCodeRunner()
    result = await runner.run("""
from time import *
import time
from os import *
def main(args):
    return {"sleep": sleep is time.sleep, "clock": callable(monotonic),
            "modules": [sys.__name__, io.__name__], "system": system("ignored")}
""", {})
    assert result == {"sleep": True, "clock": True, "modules": ["sys", "io"], "system": -1}
    with pytest.raises(TimeoutError, match="CODE_RUN_TIMEOUT"):
        await runner.run("from time import *\ndef main(args): sleep(3); return {}", {}, 0.1)
    await asyncio.wait_for(pool.drained.wait(), 1)


async def test_large_input_copy_does_not_block_loop(pool):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    loop_thread = threading.get_ident()

    class Probe:
        @staticmethod
        def __deepcopy__(memo):
            assert threading.get_ident() != loop_thread
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3)
            return "copied"

    inputs = {"probe": Probe(), "items": [{"values": [i]} for i in range(10000)]}
    task = asyncio.create_task(ThreadPoolCodeRunner().run("def main(args): return args", inputs))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert not task.done()
    finally:
        release.set()
    result = await task
    assert result["probe"] == "copied"
    assert result["items"] == inputs["items"]
    assert result["items"][0]["values"] is not inputs["items"][0]["values"]


async def test_busy_pool_rejects_before_copy(pool):
    release = threading.Event()
    jobs = [asyncio.create_task(pool.submit(lambda *_: release.wait(3), 4)) for _ in range(3)]
    try:
        await asyncio.sleep(0)
        assert pool.snapshot()["queued"] == 1
        inputs = {"items": [{"values": [i]} for i in range(10000)]}
        with (
            patch("copy.deepcopy", side_effect=AssertionError("rejected input copied")),
            pytest.raises(RuntimeError, match="CODE_POOL_BUSY"),
        ):
            await ThreadPoolCodeRunner().run("def main(args): return args", inputs)
    finally:
        release.set()
        await asyncio.gather(*jobs)


async def test_limits_and_inprocess_parity(pool, monkeypatch):
    from decimal import Decimal

    from agent_runtime.extension.workflow_node.code_runner import (
        threadpool_code_runner,
    )

    runner = ThreadPoolCodeRunner()
    monkeypatch.setattr(threadpool_code_runner, "DEFAULT_LOG_BYTES", 3)
    result = await runner.run_with_result(
        "def main(args): print('abcdef'); return args", {"a": 1}
    )
    assert result.log_truncated and result.function_log == "abc"

    # Non-dict return matches inprocess error contract
    with pytest.raises(Exception, match="main\\(\\) must return a dict"):
        await runner.run("def main(args): return []", {})

    # Standard libraries, full builtins, classes, and non-JSON types (Decimal) work like inprocess
    res = await runner.run(
        """
import base64
import collections
import datetime
import hashlib
import itertools
import re
import urllib.parse

class _Helper:
    def __init__(self, v):
        self._v = v

def main(args):
    h = _Helper(args['amount'])
    m = re.search(r'\\d+', 'id-42')
    c = collections.Counter('aab')
    first = next(iter(itertools.islice([10, 20], 1)))
    return {
        'amount': h._v,
        'num': m.group(0),
        'count_a': c['a'],
        'first': first,
        'b64': base64.b64encode(b'ok').decode(),
        'sha': len(hashlib.sha256(b'ok').hexdigest()),
        'qs': urllib.parse.urlencode({'k': 'v'}),
        'year': datetime.date(2026, 12, 17).year,
    }
""",
        {"amount": Decimal("12.34")},
    )
    assert res == {
        "amount": Decimal("12.34"),
        "num": "42",
        "count_a": 2,
        "first": 10,
        "b64": "b2s=",
        "sha": 64,
        "qs": "k=v",
        "year": 2026,
    }

    # os.system returns -1 like inprocess, without mutating host os.system
    orig_system = os.system
    os_res = await runner.run(
        """
import os
import os.path
from os import system

def main(args):
    return {
        'mod': os.system('echo should_not_run'),
        'from': system('echo should_not_run'),
        'joined': os.path.join('a', 'b'),
    }
""",
        {},
    )
    assert os_res["mod"] == -1 and os_res["from"] == -1
    assert os_res["joined"] == os.path.join("a", "b")
    assert os.system is orig_system


async def test_threadpool_json_guard_is_task_local(pool):
    import json

    original = json.loads
    result = await ThreadPoolCodeRunner().run(
        """
import json.decoder
from json import loads

def main(args):
    errors = []
    for parse, value in [(json.loads, None), (loads, '  '), (loads, 'invalid')]:
        try:
            parse(value)
        except json.JSONDecodeError as exc:
            errors.append(exc.msg)
    return {'errors': errors, 'value': loads('42', parse_int=str)}
""",
        {},
    )
    empty, blank, invalid = result["errors"]
    assert "empty input" in empty and "empty input" in blank
    assert "non-JSON" in invalid
    assert result["value"] == "42"
    assert json.loads is original


async def test_direct_runner_defaults_to_local_timeout(pool, monkeypatch):
    monkeypatch.setattr(settings.code_execution, "local_exec_timeout", 12)
    monkeypatch.setattr(settings.security_sandbox, "timeout_seconds", 30)
    with patch.object(pool, "submit", new_callable=AsyncMock) as submit:
        runner = ThreadPoolCodeRunner()
        await runner.run_with_result("def main(args): return {}", {})
        assert submit.await_args.args[1] == 12
        await runner.run_with_result("def main(args): return {}", {}, timeout=3)
        assert submit.await_args.args[1] == 3


async def test_exec_timeout_uses_local_timeout(pool, monkeypatch):
    monkeypatch.setattr(settings.code_execution, "local_exec_timeout", 0.1)
    node = FlowCode(
        FlowCodeConfig(
            exec_env="local",
            code="import time\ndef main(args): time.sleep(4); return {}",
        )
    )
    _call_ensure_code_runner(node)
    with pytest.raises(TimeoutError, match="CODE_RUN_TIMEOUT"):
        await _call_execute_with_log(node, {})
    await asyncio.wait_for(pool.drained.wait(), 1)
    assert pool.snapshot()["inflight"] == 0


@pytest.mark.parametrize("mode", ["inprocess", "subprocess"])
async def test_sandbox_does_not_require_local_operation(monkeypatch, mode):
    monkeypatch.setattr(settings.code_execution, "local_exec_mode", mode)
    monkeypatch.setattr(settings.security_sandbox, "server", "http://sandbox.invalid")
    node = FlowCode(FlowCodeConfig(exec_env="sandbox", code="def main(args): return args"))
    with patch("openjiuwen.core.runner.Runner.resource_mgr") as resources:
        _call_ensure_code_runner(node)
        resources.get_sys_operation.assert_called_once_with("flow_code_sandbox_sys_op")


@pytest.mark.parametrize("error, hint", [
    (RuntimeError("CODE_POOL_BUSY"), "队列已满"),
    (RuntimeError("CODE_POOL_UNAVAILABLE"), "线程池未启动"),
    (TimeoutError("CODE_QUEUE_TIMEOUT"), "排队超时"),
    (TimeoutError("CODE_RUN_TIMEOUT"), "执行超时"),
])
async def test_pool_errors_keep_code_and_hint(pool, error, hint):
    node = FlowCode(FlowCodeConfig(exec_env="local", code="def main(args): return args"))
    _call_ensure_code_runner(node)
    with (
        patch.object(pool, "submit", side_effect=error),
        pytest.raises(type(error), match=f"{error}.*{hint}"),
    ):
        await _call_execute_with_log(node, {})


async def test_missing_sandbox_refuses_without_fallback(pool):
    node = FlowCode(
        FlowCodeConfig(exec_env="sandbox", code="def main(args): return args")
    )
    with patch("openjiuwen.core.runner.Runner.resource_mgr") as resources:
        resources.get_sys_operation.return_value = None
        with pytest.raises(Exception, match="Failed to create runner.*Fallback.*disabled"):
            _call_ensure_code_runner(node)
    assert _get_code_runner(node) is None


async def test_remote_error_does_not_fallback(pool):
    node = FlowCode(
        FlowCodeConfig(
            exec_env="sandbox", code="def main(args): print('local'); return args"
        )
    )
    remote = MagicMock(run=AsyncMock(side_effect=RuntimeError("sandbox unavailable")))
    _set_code_runner(node, remote)
    with patch.object(pool, "submit", wraps=pool.submit) as submit:
        with pytest.raises(Exception, match="Sandbox execution failed.*fallback.*disabled"):
            await _call_execute_with_log(node, {"input": 7})
        submit.assert_not_called()
    remote.run.assert_awaited_once()
    assert _get_code_runner(node) is remote


@pytest.mark.parametrize("mode", ["threadpool", "subprocess"])
async def test_remote_timeout_does_not_fallback(pool, monkeypatch, mode):
    monkeypatch.setattr(settings.code_execution, "local_exec_mode", mode)
    node = FlowCode(
        FlowCodeConfig(exec_env="sandbox", code="def main(args): return {}")
    )
    _set_code_runner(
        node,
        MagicMock(run=AsyncMock(side_effect=RuntimeError("sandbox timeout"))),
    )
    with patch.object(node, "_get_local_runner") as fallback:
        with pytest.raises(RuntimeError, match="SECURITY_SANDBOX_TIMEOUT"):
            await _call_execute_with_log(node, {})
        fallback.assert_not_called()


async def test_zero_queue_and_stop(pool):
    pool.config.queue_size = 0
    tasks = [
        asyncio.create_task(pool.submit(lambda stop, _: stop.wait(3), 4))
        for _ in range(2)
    ]
    await asyncio.sleep(0)
    with pytest.raises(RuntimeError, match="BUSY"):
        await pool.submit(lambda *_: None, 1)
    await pool.close()
    assert all(
        isinstance(r, asyncio.CancelledError)
        for r in await asyncio.gather(*tasks, return_exceptions=True)
    )
    assert pool.snapshot()["inflight"] == 0
    with pytest.raises(RuntimeError, match="UNAVAILABLE"):
        await pool.submit(lambda *_: None, 1)


async def test_inherited_deadline(pool):
    import time

    from jiuwen.extension.patches.workflow_sub_stream_patch import workflow_deadline

    token = workflow_deadline.set(time.monotonic() + 0.1)
    try:
        with pytest.raises(TimeoutError, match="CODE_RUN_TIMEOUT"):
            await ThreadPoolCodeRunner().run(
                "from time import sleep\ndef main(args): sleep(3); return {}", {}
            )
    finally:
        workflow_deadline.reset(token)


async def test_fifo_order(pool):
    await stop_pool()
    single_pool = start_pool(CodeThreadPoolSettings(workers=1, queue_size=3))
    release = threading.Event()
    executed = []

    def record(tag):
        def task(stop, deadline):
            executed.append(tag)
            return tag

        return task

    first = asyncio.create_task(single_pool.submit(lambda *_: release.wait(2), 3))
    await asyncio.sleep(0)
    queued = [
        asyncio.create_task(single_pool.submit(record(tag), 3)) for tag in (1, 2, 3)
    ]
    await asyncio.sleep(0)
    assert single_pool.snapshot()["queued"] == 3
    release.set()
    results = await asyncio.gather(first, *queued)
    assert results[1:] == [1, 2, 3]
    assert executed == [1, 2, 3]


async def test_input_snapshot_isolation(pool):
    release = threading.Event()

    async def block():
        return await pool.submit(lambda *_: release.wait(2), 3)

    tasks = [asyncio.create_task(block()) for _ in range(2)]
    await asyncio.sleep(0)
    copied = asyncio.Event()
    loop = asyncio.get_running_loop()

    class Items(list):
        def __deepcopy__(self, memo):
            snapshot = list(self)
            loop.call_soon_threadsafe(copied.set)
            return snapshot

    inputs = {"items": Items([1])}
    job = asyncio.create_task(
        ThreadPoolCodeRunner().run("def main(args): return args", inputs)
    )
    # A loop yield alone does not synchronize with a background snapshot.
    await asyncio.wait_for(copied.wait(), 1)
    assert pool.snapshot()["queued"] == 1
    inputs["items"].append(2)
    release.set()
    await asyncio.gather(*tasks)
    assert await job == {"items": [1]}


@pytest.mark.parametrize("outcome", ["cancel", "timeout", "execute"])
async def test_queued_snapshot_lifecycle(pool, outcome):
    release_workers = threading.Event()
    release_copy = threading.Event()
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    copies = []

    class SlowInput:
        @staticmethod
        def __deepcopy__(memo):
            copies.append(threading.get_ident())
            loop.call_soon_threadsafe(started.set)
            assert release_copy.wait(3)
            return "snapshot"

    workers = [
        asyncio.create_task(pool.submit(lambda *_: release_workers.wait(3), 4))
        for _ in range(2)
    ]
    await asyncio.sleep(0)
    if outcome == "timeout":
        pool.queue_timeout = 0.2
    job = asyncio.create_task(
        ThreadPoolCodeRunner().run("def main(args): return args", {"x": SlowInput()})
    )
    try:
        await asyncio.wait_for(started.wait(), 1)
        if outcome == "cancel":
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
        elif outcome == "timeout":
            with pytest.raises(TimeoutError, match="CODE_QUEUE_TIMEOUT"):
                await job
        release_workers.set()
        await asyncio.gather(*workers)
        assert not pool.drained.is_set()
        if outcome == "execute":
            assert pool.snapshot()["inflight"] == 1
    finally:
        release_workers.set()
        release_copy.set()
    if outcome == "execute":
        assert await job == {"x": "snapshot"}
    await asyncio.wait_for(pool.drained.wait(), 1)
    assert len(copies) == 1
    assert pool.snapshot()["queued"] == 0


async def test_cancel_sleep_frees_worker(pool):
    runner = ThreadPoolCodeRunner()
    task = asyncio.create_task(
        runner.run("import time\ndef main(args): time.sleep(4); return {}", {})
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(pool.drained.wait(), 1)
    assert await runner.run("def main(args): return args", {"key": 1}) == {"key": 1}


async def test_remote_is_independent_of_local_pool(pool, monkeypatch):
    from agent_runtime.extension.workflow_node.code_runner.sandbox_code_runner import (
        SandboxCodeRunner,
    )

    monkeypatch.setattr(settings.security_sandbox, "server", "http://sandbox.invalid")
    local = FlowCode(
        FlowCodeConfig(exec_env="local", code="def main(args): return args")
    )
    remote = FlowCode(
        FlowCodeConfig(exec_env="sandbox", code="def main(args): return args")
    )
    with patch("openjiuwen.core.runner.Runner.resource_mgr") as resources:
        _call_ensure_code_runner(local)
        resources.get_sys_operation.assert_not_called()
        _call_ensure_code_runner(remote)
        resources.get_sys_operation.assert_called_once_with("flow_code_sandbox_sys_op")
        assert isinstance(_get_code_runner(local), ThreadPoolCodeRunner)
        assert isinstance(_get_code_runner(remote), SandboxCodeRunner)
        with (
            patch.object(
                SandboxCodeRunner,
                "run",
                new=AsyncMock(return_value={"source": "remote"}),
            ),
            patch.object(
                pool, "submit", side_effect=AssertionError("sandbox used local pool")
            ),
        ):
            outputs, _ = await _call_execute_with_log(remote, {})
            assert outputs == {"source": "remote"}
        resources.get_sys_operation.return_value = None
        missing = FlowCode(
            FlowCodeConfig(exec_env="sandbox", code="def main(args): return args")
        )
        with pytest.raises(Exception, match="Failed to create runner.*Fallback.*disabled"):
            _call_ensure_code_runner(missing)
        assert _get_code_runner(missing) is None


async def test_worker_exception_does_not_leak_capacity(pool):
    def fail(*args):
        raise _WorkerCrash()

    with pytest.raises(RuntimeError, match="CODE_EXECUTION_FAILED") as caught:
        await asyncio.wait_for(pool.submit(fail, 1), 2)
    assert isinstance(caught.value.__cause__, _WorkerCrash)
    assert pool.snapshot()["inflight"] == 0


async def test_config_boundaries_and_invalid_mode(monkeypatch):
    monkeypatch.setenv("LOCAL_CODE_EXEC_MODE", "invalid_mode")
    with pytest.raises(ValidationError):
        CodeExecutionSettings()

    monkeypatch.setenv("CODE_THREADPOOL_WORKERS", "129")
    with pytest.raises(ValidationError):
        CodeThreadPoolSettings()

    monkeypatch.setenv("CODE_THREADPOOL_WORKERS", "1")
    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_SIZE", "-1")
    with pytest.raises(ValidationError):
        CodeThreadPoolSettings()

    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_SIZE", "1025")
    with pytest.raises(ValidationError):
        CodeThreadPoolSettings()

    monkeypatch.setenv("CODE_THREADPOOL_WORKERS", "128")
    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_SIZE", "0")
    cfg = CodeThreadPoolSettings()
    assert cfg.workers == 128 and cfg.queue_size == 0

    monkeypatch.setenv("CODE_THREADPOOL_QUEUE_SIZE", "1024")
    assert CodeThreadPoolSettings().queue_size == 1024


async def test_builder_config_bridge_accepts_threadpool_and_rejects_invalid(monkeypatch):
    import importlib.util
    from pathlib import Path

    bridge_path = (
        Path(__file__).resolve().parents[5]
        / "agent_builder"
        / "adapter"
        / "config_bridge.py"
    )
    spec = importlib.util.spec_from_file_location("_test_config_bridge", bridge_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    monkeypatch.delenv("LOCAL_CODE_EXEC_MODE", raising=False)
    assert module.CodeExecutionSettings().local_exec_mode == "threadpool"

    for mode in ("inprocess", "subprocess", "threadpool"):
        monkeypatch.setenv("LOCAL_CODE_EXEC_MODE", mode)
        assert module.CodeExecutionSettings().local_exec_mode == mode

    monkeypatch.setenv("LOCAL_CODE_EXEC_MODE", "invalid_mode")
    with pytest.raises(ValidationError):
        module.CodeExecutionSettings()


async def test_thread_reuse_has_no_global_state_leak(monkeypatch):
    monkeypatch.setattr(settings.code_execution, "local_exec_mode", "threadpool")
    monkeypatch.setattr(settings.security_sandbox, "timeout_seconds", 5)
    start_pool(CodeThreadPoolSettings(workers=1, queue_size=0))
    try:
        runner = ThreadPoolCodeRunner()
        res1 = await runner.run(
            "LEAKED = 'secret'\ndef main(args):\n    return {'v': LEAKED}",
            {},
        )
        assert res1 == {"v": "secret"}
        res2 = await runner.run(
            "def main(args):\n"
            "    try:\n"
            "        _ = LEAKED\n"
            "        return {'leaked': True}\n"
            "    except NameError:\n"
            "        return {'leaked': False}",
            {},
        )
        assert res2 == {"leaked": False}
    finally:
        await stop_pool()


async def test_system_exit_is_contained_as_task_failure(pool):
    runner = ThreadPoolCodeRunner()
    with pytest.raises(RuntimeError, match="CODE_EXECUTION_FAILED") as caught:
        await asyncio.wait_for(runner.run("raise SystemExit(1)", {}), 2)
    assert type(caught.value.__cause__).__name__ == "SystemExit"
    assert pool.snapshot()["inflight"] == 0


async def test_unknown_exec_env_denied_in_threadpool(pool):
    with pytest.raises(Exception, match="Invalid exec_env"):
        FlowCode(FlowCodeConfig(exec_env="docker", code="def main(args): return {}"))
    node = FlowCode(FlowCodeConfig(exec_env="local", code="def main(args): return {}"))
    vars(node)["_conf"].exec_env = "docker"
    with pytest.raises(ValueError, match="CODE_POLICY_DENIED"):
        _call_ensure_code_runner(node)


async def test_sleep_edge_cases(pool):
    runner = ThreadPoolCodeRunner()
    assert await runner.run(
        "import time\ndef main(args):\n    time.sleep(0)\n    return {'ok': True}",
        {},
    ) == {"ok": True}

    for expr in ("-1", "float('nan')", "float('inf')"):
        with pytest.raises(ValueError, match="invalid sleep duration"):
            await runner.run(
                f"import time\ndef main(args):\n    time.sleep({expr})\n    return {{}}",
                {},
            )


async def test_stdlib_full_compatibility(pool):
    """Verify common Python standard libraries work in threadpool mode."""
    runner = ThreadPoolCodeRunner()
    code = """
import base64
import collections
import copy
import csv
import dataclasses
import datetime
import decimal
import enum
import functools
import hashlib
import io
import itertools
import json
import math
import random
import re
import statistics
import string
import time
import urllib.parse
import uuid

class Status(enum.Enum):
    OK = "ok"

@dataclasses.dataclass
class Item:
    name: str
    val: int

def main(args):
    # re & string
    digits = re.findall(r"\\d+", args["text"])
    ascii_ok = "a" in string.ascii_lowercase

    # datetime & time (non-sleep members)
    dt = datetime.datetime(2026, 12, 17, 20, 30, 0)
    ts_str = time.strftime("%Y", time.gmtime(0))
    has_monotonic = time.monotonic() > 0 and time.perf_counter() > 0

    # collections, itertools, functools
    dq = collections.deque([1, 2, 3])
    dq.rotate(1)
    grouped = list(itertools.islice(itertools.count(10, 2), 3))
    total = functools.reduce(lambda a, b: a + b, grouped)

    # random (deterministic seed), math, statistics, decimal
    rng = random.Random(42)
    rand_val = rng.randint(1, 100)
    mean_val = statistics.mean([2, 4, 6])
    dec_sum = str(decimal.Decimal("0.1") + decimal.Decimal("0.2"))

    # base64, hashlib, urllib.parse, json
    encoded = base64.b64encode(b"hello").decode("ascii")
    digest_len = len(hashlib.md5(b"hello").hexdigest())
    parsed = urllib.parse.parse_qs("a=1&b=2")
    j = json.loads(json.dumps({"k": [1, 2]}))

    # csv, io, copy, uuid, enum, dataclasses
    buf = io.StringIO("x,y\\n1,2\\n")
    rows = list(csv.DictReader(buf))
    cloned = copy.deepcopy(rows)
    uid_len = len(str(uuid.uuid4()))
    item = Item("n", 5)

    return {
        "digits": digits,
        "ascii_ok": ascii_ok,
        "date": dt.strftime("%Y-%m-%d"),
        "epoch_year": ts_str,
        "has_monotonic": has_monotonic,
        "deque": list(dq),
        "total": total,
        "rand_val": rand_val,
        "sqrt": math.isqrt(16),
        "mean": mean_val,
        "dec_sum": dec_sum,
        "encoded": encoded,
        "digest_len": digest_len,
        "parsed": parsed,
        "json": j,
        "rows": cloned,
        "uid_len": uid_len,
        "status": Status.OK.value,
        "item": dataclasses.asdict(item),
    }
"""
    res = await runner.run(code, {"text": "order-101-item-202"})
    assert res["digits"] == ["101", "202"]
    assert res["ascii_ok"] is True
    assert res["date"] == "2026-12-17"
    assert res["epoch_year"] == "1970"
    assert res["has_monotonic"] is True
    assert res["deque"] == [3, 1, 2]
    assert res["total"] == 36
    assert isinstance(res["rand_val"], int) and 1 <= res["rand_val"] <= 100
    assert res["sqrt"] == 4
    assert res["mean"] == 4
    assert res["dec_sum"] == "0.3"
    assert res["encoded"] == "aGVsbG8="
    assert res["digest_len"] == 32
    assert res["parsed"] == {"a": ["1"], "b": ["2"]}
    assert res["json"] == {"k": [1, 2]}
    assert res["rows"] == [{"x": "1", "y": "2"}]
    assert res["uid_len"] == 36
    assert res["status"] == "ok"
    assert res["item"] == {"name": "n", "val": 5}


async def test_builtins_exceptions_and_third_party_libs(pool):
    """Verify full Python builtins/exceptions and installed third-party libs work."""
    runner = ThreadPoolCodeRunner()
    code = """
import numpy as np
import requests
import yaml

def main(args):
    caught = []
    for fn, exc_cls in [
        (lambda: [1][5], IndexError),
        (lambda: 1 / 0, ZeroDivisionError),
        (lambda: getattr(object(), "missing"), AttributeError),
        (lambda: next(iter([])), StopIteration),
        (lambda: {}["missing"], KeyError),
    ]:
        try:
            fn()
        except exc_cls:
            caught.append(exc_cls.__name__)

    arr_sum = int(np.array([1, 2, 3]).sum())
    parsed_yaml = yaml.safe_load("a: 1\\nb: two\\n")
    quoted = requests.utils.quote("a b")

    return {
        "caught": caught,
        "repr_val": repr({"x": 1}),
        "hex_val": hex(255),
        "callable_ok": callable(len),
        "arr_sum": arr_sum,
        "yaml": parsed_yaml,
        "quoted": quoted,
    }
"""
    res = await runner.run(code, {})
    assert res["caught"] == [
        "IndexError",
        "ZeroDivisionError",
        "AttributeError",
        "StopIteration",
        "KeyError",
    ]
    assert res["repr_val"] == "{'x': 1}"
    assert res["hex_val"] == "0xff"
    assert res["callable_ok"] is True
    assert res["arr_sum"] == 6
    assert res["yaml"] == {"a": 1, "b": "two"}
    assert res["quoted"] == "a%20b"


async def test_concurrent_stdlib_isolation(pool):
    """Verify concurrent tasks using stdlib (re/datetime/json/hashlib) do not cross-talk."""
    runner = ThreadPoolCodeRunner()
    code = """
import hashlib
import json
import re
import time

def main(args):
    tag = args["tag"]
    print(f"log-{tag}")
    time.sleep(0.02)
    m = re.match(r"req-(\\d+)", tag)
    digest = hashlib.sha256(tag.encode()).hexdigest()[:8]
    return json.loads(json.dumps({"tag": tag, "num": m.group(1), "digest": digest}))
"""
    results = await asyncio.gather(
        runner.run_with_result(code, {"tag": "req-1"}),
        runner.run_with_result(code, {"tag": "req-2"}),
    )
    assert results[0].outputs["tag"] == "req-1"
    assert results[0].outputs["num"] == "1"
    assert results[0].function_log == "log-req-1\n"
    assert results[1].outputs["tag"] == "req-2"
    assert results[1].outputs["num"] == "2"
    assert results[1].function_log == "log-req-2\n"
    assert results[0].outputs["digest"] != results[1].outputs["digest"]

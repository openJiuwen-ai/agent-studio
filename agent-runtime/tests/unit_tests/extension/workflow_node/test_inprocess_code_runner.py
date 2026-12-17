#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""InprocessCodeRunner 单元测试"""

import asyncio
import os
import sys
import time

import pytest

from agent_runtime.extension.workflow_node.code_runner.inprocess_code_runner import (
    InprocessCodeRunner,
)
from openjiuwen.core.common.exception.errors import BaseError


class TestInprocessCodeRunnerBasicExecution:
    """基本执行测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_returns_dict():
        runner = InprocessCodeRunner()
        code = "def main(args): return {'key': args.get('input', '')}"
        result = await runner.run(user_code=code, inputs={"input": "hello"})
        assert result == {"key": "hello"}

    @staticmethod
    @pytest.mark.asyncio
    async def test_returns_empty_dict():
        runner = InprocessCodeRunner()
        code = "def main(args): return {}"
        result = await runner.run(user_code=code, inputs={})
        assert result == {}

    @staticmethod
    @pytest.mark.asyncio
    async def test_passes_all_inputs():
        runner = InprocessCodeRunner()
        code = "def main(args): return args"
        inputs = {"a": 1, "b": "two", "c": [3, 4]}
        result = await runner.run(user_code=code, inputs=inputs)
        assert result == inputs


class TestInprocessCodeRunnerConsoleLog:
    """console_log（function_log）捕获测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_print_captured_to_function_log():
        runner = InprocessCodeRunner()
        code = "def main(args):\n    print('hello from code')\n    return {}"
        _result, log = await runner.run_with_log(user_code=code, inputs={})
        assert "hello from code" in log

    @staticmethod
    @pytest.mark.asyncio
    async def test_multiple_prints_captured():
        runner = InprocessCodeRunner()
        code = "def main(args):\n    print('line1')\n    print('line2')\n    return {}"
        _result, log = await runner.run_with_log(user_code=code, inputs={})
        assert "line1" in log
        assert "line2" in log

    @staticmethod
    @pytest.mark.asyncio
    async def test_no_print_gives_empty_function_log():
        runner = InprocessCodeRunner()
        code = "def main(args): return {}"
        _result, log = await runner.run_with_log(user_code=code, inputs={})
        assert log == ""


class TestInprocessCodeRunnerReturnValueValidation:
    """返回值类型校验测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_non_dict_return_raises_error():
        runner = InprocessCodeRunner()
        code = "def main(args): return 'not a dict'"
        with pytest.raises(BaseError):
            await runner.run(user_code=code, inputs={})

    @staticmethod
    @pytest.mark.asyncio
    async def test_list_return_raises_error():
        runner = InprocessCodeRunner()
        code = "def main(args): return [1, 2, 3]"
        with pytest.raises(BaseError):
            await runner.run(user_code=code, inputs={})

    @staticmethod
    @pytest.mark.asyncio
    async def test_none_return_raises_error():
        runner = InprocessCodeRunner()
        code = "def main(args): return None"
        with pytest.raises(BaseError):
            await runner.run(user_code=code, inputs={})


class TestInprocessCodeRunnerExceptionPropagation:
    """异常传播测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_runtime_error_propagated():
        runner = InprocessCodeRunner()
        code = "def main(args): raise RuntimeError('test error')"
        with pytest.raises(RuntimeError, match="test error"):
            await runner.run(user_code=code, inputs={})

    @staticmethod
    @pytest.mark.asyncio
    async def test_value_error_propagated():
        runner = InprocessCodeRunner()
        code = "def main(args): raise ValueError('bad value')"
        with pytest.raises(ValueError, match="bad value"):
            await runner.run(user_code=code, inputs={})

    @staticmethod
    @pytest.mark.asyncio
    async def test_exception_traceback_in_function_log():
        runner = InprocessCodeRunner()
        code = "def main(args): raise RuntimeError('oops')"
        with pytest.raises(RuntimeError) as exc_info:
            await runner.run_with_log(user_code=code, inputs={})
        assert "oops" in getattr(exc_info.value, "function_log", "")


class TestInprocessCodeRunnerInputsIsolation:
    """inputs 不被污染测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_inputs_not_mutated():
        runner = InprocessCodeRunner()
        code = "def main(args):\n    args['new_key'] = 'mutated'\n    return args"
        original_inputs = {"a": 1}
        await runner.run(user_code=code, inputs=original_inputs)
        assert "new_key" not in original_inputs
        assert original_inputs == {"a": 1}

    @staticmethod
    @pytest.mark.asyncio
    async def test_nested_dict_not_mutated():
        runner = InprocessCodeRunner()
        code = "def main(args):\n    args['nested']['x'] = 999\n    return args"
        original_inputs = {"nested": {"x": 1}}
        await runner.run(user_code=code, inputs=original_inputs)
        assert original_inputs == {"nested": {"x": 1}}


class TestInprocessCodeRunnerOsSystemMock:
    """os.system mock 测试"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_os_system_returns_negative_one():
        runner = InprocessCodeRunner()
        code = "import os\ndef main(args):\n    ret = os.system('echo test')\n    return {'ret': ret}"
        result = await runner.run(user_code=code, inputs={})
        assert result == {"ret": -1}

    @staticmethod
    @pytest.mark.asyncio
    async def test_from_os_import_system_blocked():
        runner = InprocessCodeRunner()
        code = "from os import system\ndef main(args):\n    ret = system('echo test')\n    return {'ret': ret}"
        result = await runner.run(user_code=code, inputs={})
        assert result == {"ret": -1}

    @staticmethod
    @pytest.mark.asyncio
    async def test_os_path_import_still_works():
        runner = InprocessCodeRunner()
        code = "import os.path\ndef main(args):\n    return {'p': os.path.join('a', 'b')}"
        result = await runner.run(user_code=code, inputs={})
        assert result == {"p": os.path.join("a", "b")}

    @staticmethod
    @pytest.mark.asyncio
    async def test_concurrent_os_system_blocked_without_global_patch():
        runner = InprocessCodeRunner()
        original_system = os.system
        code = (
            "import os\n"
            "def main(args):\n"
            "    return {'ret': os.system('echo x'), 'v': args['v']}\n"
        )
        results = await asyncio.gather(*[
            runner.run_with_log(user_code=code, inputs={"v": i}) for i in range(4)
        ])
        for i, (result, _log) in enumerate(results):
            assert result == {"ret": -1, "v": i}
        assert os.system is original_system


class TestInprocessCodeRunnerConcurrencyIsolation:
    """共享 runner 实例并发调用的无状态隔离（共享缓存 FlowCode 场景）。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_shared_runner_concurrent_calls_not_serialized_and_logs_isolated():
        runner = InprocessCodeRunner()
        code = (
            "import time\n"
            "def main(args):\n"
            "    time.sleep(0.25)\n"
            "    print('token=' + args['token'])\n"
            "    return {'token': args['token']}\n"
        )
        tokens = [f"t{i}" for i in range(4)]
        start = time.monotonic()
        results = await asyncio.gather(*[
            runner.run_with_log(user_code=code, inputs={"token": token})
            for token in tokens
        ])
        elapsed = time.monotonic() - start
        assert elapsed < 0.8, f"共享实例并发被串行化，耗时 {elapsed:.2f}s"
        for token, (result, log) in zip(tokens, results):
            assert result == {"token": token}
            assert log.strip() == f"token={token}"

    @staticmethod
    @pytest.mark.asyncio
    async def test_shared_runner_has_no_function_log_attr():
        runner = InprocessCodeRunner()
        _result, log = await runner.run_with_log(
            user_code="def main(args):\n    print('x')\n    return {}", inputs={}
        )
        assert "x" in log
        assert not hasattr(runner, "function_log")

    @staticmethod
    @pytest.mark.asyncio
    async def test_run_returns_dict_for_backward_compat():
        runner = InprocessCodeRunner()
        result = await runner.run(
            user_code="def main(args): return {'a': 1}", inputs={}
        )
        assert result == {"a": 1}

    @staticmethod
    @pytest.mark.asyncio
    async def test_user_stdout_override_does_not_break_following_prints():
        runner = InprocessCodeRunner()
        code = "import sys\ndef main(args):\n    sys.stdout = None\n    return {}"
        await runner.run_with_log(user_code=code, inputs={})
        # 运行结束后 stdout 不应停留在用户代码覆盖的值上
        assert sys.stdout is not None
        # 后续执行中的 print 仍能被正常捕获（stdout 代理已恢复）
        result, log = await runner.run_with_log(
            user_code="def main(args):\n    print('stdout restored')\n    return {'ok': True}",
            inputs={},
        )
        assert result == {"ok": True}
        assert "stdout restored" in log

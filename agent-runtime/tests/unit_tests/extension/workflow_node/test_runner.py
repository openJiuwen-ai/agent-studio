#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""Runner pattern unit tests — LocalRunner, SandboxRunner, CodeRunnerFactory."""

from unittest.mock import patch, MagicMock, AsyncMock

import pytest
from agent_runtime.extension.workflow_node.code_runner.runner import (
    LocalRunner,
    SandboxRunner,
    CodeRunnerFactory,
)
from agent_runtime.extension.workflow_node.code_runner.local_code_runner import (
    LocalCodeRunner,
)
from agent_runtime.extension.workflow_node.code_runner.sandbox_code_runner import (
    SandboxCodeRunner,
)


class TestLocalRunner:
    @staticmethod
    def test_name_returns_local():
        assert LocalRunner().name() == "local"

    @staticmethod
    def test_create_returns_inprocess_code_runner_by_default():
        """默认 LOCAL_CODE_EXEC_MODE=inprocess，LocalRunner.create() 返回 InprocessCodeRunner"""
        from agent_runtime.extension.workflow_node.code_runner.inprocess_code_runner import (
            InprocessCodeRunner,
        )

        runner = LocalRunner()
        created = runner.create(MagicMock())
        assert isinstance(created, InprocessCodeRunner)

    @staticmethod
    def test_create_returns_local_code_runner_when_subprocess():
        """LOCAL_CODE_EXEC_MODE=subprocess 时，LocalRunner.create() 返回 LocalCodeRunner"""
        runner = LocalRunner()
        mock_code_op = MagicMock()

        with patch("agent_runtime.common.config.settings") as mock_settings:
            mock_settings.code_execution.local_exec_mode = "subprocess"
            created = runner.create(mock_code_op)
            assert isinstance(created, LocalCodeRunner)


class TestSandboxRunner:
    @staticmethod
    def test_name_returns_sandbox():
        assert SandboxRunner().name() == "sandbox"

    @staticmethod
    def test_create_returns_sandbox_code_runner_when_registered():
        runner = SandboxRunner()
        mock_sys_op = MagicMock()

        with patch(
            "openjiuwen.core.runner.Runner.resource_mgr"
        ) as mock_resource_mgr:
            mock_resource_mgr.get_sys_operation.return_value = mock_sys_op
            created = runner.create(MagicMock())
            assert isinstance(created, SandboxCodeRunner)

    @staticmethod
    def test_create_raises_when_not_registered():
        runner = SandboxRunner()

        with patch(
            "openjiuwen.core.runner.Runner.resource_mgr"
        ) as mock_resource_mgr:
            mock_resource_mgr.get_sys_operation.return_value = None
            with pytest.raises(RuntimeError, match="not registered"):
                runner.create(MagicMock())

    @staticmethod
    def test_create_uses_sandbox_sys_op_id():
        runner = SandboxRunner()
        mock_sys_op = MagicMock()

        with patch(
            "openjiuwen.core.runner.Runner.resource_mgr"
        ) as mock_resource_mgr:
            mock_resource_mgr.get_sys_operation.return_value = mock_sys_op
            runner.create(MagicMock())
            mock_resource_mgr.get_sys_operation.assert_called_once_with(
                "flow_code_sandbox_sys_op"
            )


class TestCodeRunnerFactory:
    @staticmethod
    def test_get_runner_local():
        runner = CodeRunnerFactory.get_runner("local")
        assert isinstance(runner, LocalRunner)

    @staticmethod
    def test_get_runner_sandbox():
        runner = CodeRunnerFactory.get_runner("sandbox")
        assert isinstance(runner, SandboxRunner)

    @staticmethod
    def test_get_runner_unknown_falls_back_to_local():
        runner = CodeRunnerFactory.get_runner("docker")
        assert isinstance(runner, LocalRunner)

    @staticmethod
    def test_init_default_runners():
        setattr(CodeRunnerFactory, "_runners", {})
        CodeRunnerFactory.init_default_runners()
        assert CodeRunnerFactory.get_runner("local") is not None
        assert CodeRunnerFactory.get_runner("sandbox") is not None
        assert isinstance(CodeRunnerFactory.get_runner("local"), LocalRunner)
        assert isinstance(CodeRunnerFactory.get_runner("sandbox"), SandboxRunner)

    @staticmethod
    def test_register_custom_runner():
        class CustomRunner(LocalRunner):
            def name(self):
                return "custom"

        custom = CustomRunner()
        CodeRunnerFactory.register(custom)
        assert CodeRunnerFactory.get_runner("custom") is custom

    @staticmethod
    def test_get_runner_returns_none_for_empty_runners():
        setattr(CodeRunnerFactory, "_runners", {})
        result = CodeRunnerFactory.get_runner("local")
        assert result is None
        CodeRunnerFactory.init_default_runners()


class TestCodeRunnerRunWithLogCompat:
    """CodeRunner.run_with_log 默认实现：兼容只实现 run() 的自定义 runner。"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_default_run_with_log_uses_run_and_function_log():
        from agent_runtime.extension.workflow_node.code_runner.base_code_runner import (
            CodeRunner,
        )

        class LegacyRunner(CodeRunner):
            function_log = "legacy-log"

            async def run(self, user_code, inputs, timeout=300):
                return {"ok": True}

        result, log = await LegacyRunner().run_with_log("code", {})
        assert result == {"ok": True}
        assert log == "legacy-log"


def _exec_code_result(stdout: str, stderr: str = ""):
    from types import SimpleNamespace
    from openjiuwen.core.common.exception.codes import StatusCode

    return SimpleNamespace(
        code=StatusCode.SUCCESS.code,
        message="ok",
        data=SimpleNamespace(exit_code=0, stdout=stdout, stderr=stderr),
    )


class TestLocalCodeRunnerRunWithLog:
    @staticmethod
    @pytest.mark.asyncio
    async def test_run_with_log_returns_result_and_log_without_shared_attr():
        code_op = MagicMock()
        code_op.execute_code = AsyncMock(
            return_value=_exec_code_result('{"k": 1}', "log-line")
        )
        runner = LocalCodeRunner(code_op)
        result, log = await runner.run_with_log("def main(args): return {}", {})
        assert result == {"k": 1}
        assert log == "log-line"
        assert not hasattr(runner, "function_log")

    @staticmethod
    @pytest.mark.asyncio
    async def test_run_returns_dict_for_backward_compat():
        code_op = MagicMock()
        code_op.execute_code = AsyncMock(
            return_value=_exec_code_result('{"k": 2}')
        )
        runner = LocalCodeRunner(code_op)
        assert await runner.run("def main(args): return {}", {}) == {"k": 2}


class TestSandboxCodeRunnerRunWithLog:
    @staticmethod
    @pytest.mark.asyncio
    async def test_run_with_log_returns_result_and_log_without_shared_attr():
        code_op = MagicMock()
        code_op.execute_code = AsyncMock(
            return_value=_exec_code_result('{"s": 1}', "sandbox-log")
        )
        sys_op = MagicMock()
        sys_op.code.return_value = code_op
        runner = SandboxCodeRunner(sys_op)
        result, log = await runner.run_with_log("def main(args): return {}", {})
        assert result == {"s": 1}
        assert log == "sandbox-log"
        assert not hasattr(runner, "function_log")

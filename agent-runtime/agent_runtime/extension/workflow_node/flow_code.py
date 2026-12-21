# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""
FlowCode - 代码节点组件（基于 LocalCodeRunner，subprocess 执行）
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import AsyncIterator, Optional, Union

from agent_runtime.extension.workflow_node.code_blacklist import load_code_blacklist
from agent_runtime.extension.workflow_node.code_runner import (
    CodeRunner,
    ThreadPoolCodeRunner,
)
from jiuwen.common.exception.base import JiuWenBaseException
from jiuwen.orchestration.flow.utils import force_convert
from openjiuwen.core.common.constants.constant import USER_FIELDS
from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.common.logging import LogEventType, workflow_logger
from openjiuwen.core.context_engine import ModelContext
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.session.node import Session
from openjiuwen.core.workflow.components.component import WorkflowComponent

# 兼容既有单测 / 调用方：from ...flow_code import _load_code_blacklist
_load_code_blacklist = load_code_blacklist

JIUWEN_CODE_TYPE = "jiuwen.code"


def _default_object_input(field_id: str, definition: dict) -> dict:
    try:
        converted, errors = force_convert({field_id: {}}, [definition])
    except JiuWenBaseException as exc:
        errors = exc
    else:
        if not errors:
            return converted[field_id]
    workflow_logger.warning("Code input object default conversion failed for %r: %s", field_id, errors)
    return {}


def _fill_null_inputs(user_fields: dict, definitions: list[dict] | dict) -> dict:
    """Apply code node defaults to null inputs and unexpanded empty objects."""
    if not isinstance(user_fields, dict):
        return user_fields
    if isinstance(definitions, dict):
        definitions = [definitions]

    defaults = {}
    for definition in definitions:
        if not isinstance(definition, dict):
            continue
        field_id = definition.get("id")
        if field_id not in user_fields:
            continue
        value = user_fields[field_id]
        field_type = str(definition.get("type", "")).lower()
        if field_type == "object":
            is_empty_object = isinstance(value, dict) and not value
            if value is None or (is_empty_object and definition.get("schema")):
                defaults[field_id] = _default_object_input(field_id, definition)
        elif value is None:
            if field_type == "string":
                defaults[field_id] = ""
            elif field_type == "array" or field_type.startswith("array<"):
                defaults[field_id] = []
    return {**user_fields, **defaults} if defaults else user_fields


@dataclass
class FlowCodeConfig:
    """FlowCode 节点配置"""

    code: str = ""
    user_fields: dict = field(default_factory=dict)
    exec_env: str = "sandbox"


class FlowCode(WorkflowComponent):
    """工作流代码节点 - 基于 LocalCodeRunner（subprocess 执行）

    执行用户提供的 Python 代码，代码必须定义 main(args: dict) -> dict 函数。
    返回值自动包装为 {USER_FIELDS: result_dict} 格式。
    """

    def __init__(self, conf: Union[FlowCodeConfig, dict, None] = None):
        super().__init__()
        self._conf: Optional[FlowCodeConfig] = None
        self._code_runner: Optional[CodeRunner] = None
        # 懒初始化互斥：同步实现单事件循环内原子，但组件可能经线程池调用，
        # check-then-act 无锁会重复创建 CodeRunner（与其余组件加锁口径一致）。
        self._code_runner_lock = threading.Lock()
        if conf is not None:
            self._init_conf(conf)

    # ==================== 配置初始化 ====================

    _VALID_EXEC_ENVS = ("local", "sandbox", "")

    def _init_conf(self, conf: Union[FlowCodeConfig, dict]):
        """初始化配置并校验

        Args:
            conf: 配置对象或字典

        Raises:
            BuildError: 配置无效时抛出异常
        """
        try:
            if isinstance(conf, dict):
                self._conf = FlowCodeConfig(
                    code=conf.get("code", ""),
                    user_fields=conf.get("userFields", {}),
                    exec_env=conf.get("exec_env", "sandbox"),
                )
            else:
                self._conf = conf
        except Exception as e:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_SCHEMA_INVALID,
                comp_id="flow_code",
                reason=str(e),
                workflow="n/a",
                cause=e,
            )

        if not self._conf.code:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_SCHEMA_INVALID,
                comp_id="flow_code",
                reason="code must be a non-empty string",
                workflow="n/a",
            )

        raw_exec_env = (self._conf.exec_env or "").strip().lower()
        if raw_exec_env not in self._VALID_EXEC_ENVS:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_SCHEMA_INVALID,
                comp_id="flow_code",
                reason=(
                    f"Invalid exec_env '{self._conf.exec_env}'. "
                    f"Must be one of: local, sandbox. "
                    f"Unknown values are rejected to prevent bypassing security controls."
                ),
                workflow="n/a",
            )
        self._conf.exec_env = raw_exec_env

    def init(self, conf=None, **kwargs):
        """兼容遗留工作流引擎的两阶段初始化"""
        if conf is not None:
            self._init_conf(conf)
        super().init(**kwargs)

    @property
    def config(self) -> FlowCodeConfig:
        """获取节点配置"""
        return self._conf

    @property
    def node_type(self) -> str:
        """获取节点类型标识"""
        return JIUWEN_CODE_TYPE

    def component_type(self) -> str:
        """获取组件类型标识"""
        return JIUWEN_CODE_TYPE

    def _check_blacklist(self, code: str) -> None:
        """黑名单检查

        检查用户代码中是否包含禁止使用的关键字。

        Args:
            code: 用户源代码

        Raises:
            BuildError: 发现黑名单关键字时抛出异常
        """
        clean_code = " ".join(code.split())
        black_list = load_code_blacklist()
        if black_list:
            black_keyword = next((kw for kw in black_list if kw in clean_code), None)
            if black_keyword:
                raise build_error(
                    StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                    comp="flow_code",
                    ability="invoke",
                    reason=f"{black_keyword} is in the code black list",
                    workflow="n/a",
                )

    def _get_exception_timeout(self, session: Session) -> Optional[float]:
        """从 session 的节点配置中读取异常处理超时（exceptionProcess.timeout）。

        Returns:
            超时秒数；未配置异常处理时返回 None。
        """
        if session is None:
            return None
        try:
            node_config = session.get_node_config()
        except Exception as e:
            workflow_logger.warning(f"Failed to get node config for exception timeout: {e}")
            return None
        if node_config is None:
            return None
        # 兼容 NodeSpec 对象和 dict 两种形态
        ep = getattr(node_config, "exception_config", None)
        if ep is None and isinstance(node_config, dict):
            ep = (node_config.get("configs") or {}).get("exceptionProcess")
        if ep is None:
            return None
        # NodeSpec.exception_config 可能是 ExceptionConfig 对象（extra 字段）或 dict
        timeout = getattr(ep, "timeout", None)
        if timeout is None and isinstance(ep, dict):
            timeout = ep.get("timeout")
        if timeout is None:
            # ExceptionConfig 的 extra 字段可能用 timeout 或 exceptionProcess 嵌套
            timeout = getattr(ep, "exceptionProcess", None)
            if isinstance(timeout, dict):
                timeout = timeout.get("timeout")
        if isinstance(timeout, (int, float)) and timeout > 0:
            return float(timeout)
        return None

    def _get_local_runner(self) -> "CodeRunner":
        """Helper to create a local runner. Used by local exec_env creation.

        Returns:
            A new ThreadPoolCodeRunner、InprocessCodeRunner 或 LocalCodeRunner 实例.

        Raises:
            BuildError: If ALLOW_LOCAL_CODE_EXEC is false or SysOperation not found.
        """
        from agent_runtime.common.config import settings
        from agent_runtime.extension.workflow_node.code_runner.runner import (
            CodeRunnerFactory,
        )

        if not settings.code_execution.allow_local_exec:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                comp_id="flow_code",
                reason=(
                    "Local code execution is disabled (ALLOW_LOCAL_CODE_EXEC=false). "
                    "Configure SECURITY_SANDBOX_SERVER to use sandbox mode, "
                    "or set ALLOW_LOCAL_CODE_EXEC=true for trusted internal networks only."
                ),
                workflow="n/a",
            )

        if settings.code_execution.local_exec_mode == "threadpool":
            return ThreadPoolCodeRunner()

        # inprocess 模式不需要 sys_operation
        if settings.code_execution.local_exec_mode == "inprocess":
            from agent_runtime.extension.workflow_node.code_runner.inprocess_code_runner import InprocessCodeRunner
            return InprocessCodeRunner()

        from openjiuwen.core.runner import Runner

        sys_op_id = "flow_code_sys_op"
        sys_op = Runner.resource_mgr.get_sys_operation(sys_op_id)
        if sys_op is None:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                comp_id="flow_code",
                reason=f"SysOperation '{sys_op_id}' not found. Must be registered at startup.",
                workflow="n/a",
            )

        code_op = sys_op.code()
        local_runner = CodeRunnerFactory.get_runner("local")
        return local_runner.create(code_op)

    def _ensure_code_runner(self):
        """懒初始化 CodeRunner：双检加锁，并发（含跨线程）只创建一次。

        Selects the appropriate CodeRunner based on exec_env configuration and LOCAL_CODE_EXEC_MODE:
        - 'local' + threadpool（默认）: ThreadPoolCodeRunner（需 ALLOW_LOCAL_CODE_EXEC=true）
        - 'local' + inprocess: InprocessCodeRunner（需 ALLOW_LOCAL_CODE_EXEC=true）
        - 'local' + subprocess: LocalCodeRunner（需 ALLOW_LOCAL_CODE_EXEC=true）
        - 'sandbox': SandboxCodeRunner
        """
        if self._code_runner is not None:
            return
        with self._code_runner_lock:
            if self._code_runner is not None:
                return
            self._create_code_runner()

    def _create_code_runner(self):
        """Lazy-load CodeRunner instance using Runner pattern.

        Selects the appropriate CodeRunner based on exec_env configuration:
        - 'sandbox'（默认）: SandboxCodeRunner，需配置 SECURITY_SANDBOX_SERVER
        - 'local' + threadpool/inprocess/subprocess: 需 ALLOW_LOCAL_CODE_EXEC=true

        Raises:
            BuildError: SysOperation not found, sandbox not configured, or local exec disabled.
        """
        from agent_runtime.common.config import settings

        exec_env = self._conf.exec_env or "sandbox"

        if exec_env == "local":
            self._code_runner = self._get_local_runner()
            return

        from agent_runtime.extension.workflow_node.code_runner.runner import CodeRunnerFactory

        strategy = CodeRunnerFactory.get_runner(exec_env)
        if settings.code_execution.local_exec_mode == "threadpool" and (
            strategy is None or strategy.name() != exec_env
        ):
            raise ValueError("CODE_POLICY_DENIED: unknown execution environment")

        # SandboxRunner resolves its own SysOperation. Only local subprocess
        # fallback and custom runners need the local code operation.
        code_op = None
        if exec_env != "sandbox":
            from openjiuwen.core.runner import Runner

            sys_op = Runner.resource_mgr.get_sys_operation("flow_code_sys_op")
            if sys_op is None:
                raise build_error(
                    StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                    comp_id="flow_code",
                    reason="SysOperation 'flow_code_sys_op' not found. Must be registered at startup.",
                    workflow="n/a",
                )
            code_op = sys_op.code()
        try:
            self._code_runner = strategy.create(code_op)
        except Exception as e:
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                comp_id="flow_code",
                reason=(
                    f"Failed to create runner for '{exec_env}': {e}. "
                    "Fallback to local is disabled for security. "
                    "Check SECURITY_SANDBOX_SERVER configuration or "
                    "set ALLOW_LOCAL_CODE_EXEC=true for trusted networks."
                ),
                workflow="n/a",
            ) from e

    async def _run_once(self, runner, user_fields, exec_timeout, timeout_source="SECURITY_SANDBOX_TIMEOUT"):
        if isinstance(runner, ThreadPoolCodeRunner):
            try:
                result = await runner.run_with_result(
                    self._conf.code, user_fields, timeout=exec_timeout
                )
            except (RuntimeError, TimeoutError) as exc:
                messages = {
                    "CODE_POOL_BUSY": "代码线程池和等待队列已满，请降低并发或稍后重试",
                    "CODE_POOL_UNAVAILABLE": "代码线程池未启动，请检查 Runtime 生命周期和 LOCAL_CODE_EXEC_MODE 配置",
                    "CODE_QUEUE_TIMEOUT": "代码节点排队超时，请检查工作流时限和 CODE_THREADPOOL_QUEUE_TIMEOUT",
                    "CODE_RUN_TIMEOUT": "代码执行超时，请检查工作流时限和超时配置",
                }
                message = messages.get(str(exc))
                if message is None:
                    raise
                error = TimeoutError if isinstance(exc, TimeoutError) else RuntimeError
                raise error(f"{exc}: {message}") from exc
            if result.log_truncated:
                workflow_logger.warning("Code node output log truncated")
            return result.outputs, result.function_log

        workflow_logger.info(
            "[FlowCode] exec_timeout=%s (from %s)",
            exec_timeout,
            timeout_source,
        )
        run_ret = await runner.run(
            user_code=self._conf.code, inputs=user_fields, timeout=exec_timeout,
        )
        if hasattr(run_ret, "result"):
            return run_ret.result, getattr(run_ret, "function_log", "")
        return run_ret, getattr(runner, "function_log", "")

    def _resolve_exec_timeout(self, session: Optional[Session]) -> tuple[float, str]:
        """按 v0.2.2 分层超时口径解析内层执行超时与来源。"""
        from agent_runtime.common.config import settings

        exec_env = self._conf.exec_env or "sandbox"
        exec_timeout = self._get_exception_timeout(session)
        timeout_source = "exceptionProcess.timeout"
        if exec_timeout is None:
            if exec_env == "sandbox":
                exec_timeout = settings.security_sandbox.timeout_seconds
                timeout_source = "SECURITY_SANDBOX_TIMEOUT"
            else:
                exec_timeout = settings.code_execution.local_exec_timeout
                timeout_source = "LOCAL_CODE_EXEC_TIMEOUT"
        return exec_timeout, timeout_source

    async def _execute_with_log(self, user_fields, session: Optional[Session] = None):
        """执行代码并收集 function_log；沙箱失败时拒绝执行，不自动回退到本地。"""
        exec_env = self._conf.exec_env or "sandbox"
        exec_timeout, timeout_source = self._resolve_exec_timeout(session)
        workflow_logger.info(
            "[FlowCode] exec_env=%s, exec_timeout=%s",
            exec_env,
            exec_timeout,
        )
        try:
            return await self._run_once(
                self._code_runner,
                user_fields,
                exec_timeout,
                timeout_source=timeout_source,
            )
        except Exception as e:
            if exec_env == "sandbox":
                if "timeout" in str(e).lower():
                    raise RuntimeError(
                        f"代码执行超时（已超过 {exec_timeout} 秒限制，来源 {timeout_source}），"
                        f"请优化代码或调整超时配置"
                    ) from e
                raise build_error(
                    StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                    comp_id="flow_code",
                    reason=(
                        f"Sandbox execution failed: {e}. "
                        "Local fallback is disabled for security. "
                        "Check SECURITY_SANDBOX_SERVER configuration or "
                        "set ALLOW_LOCAL_CODE_EXEC=true for trusted networks."
                    ),
                    workflow="n/a",
                ) from e
            raise

    async def invoke(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """同步调用代码节点

        Args:
            inputs: 输入数据，包含 USER_FIELDS
            session: 会话上下文
            context: 模型上下文

        Returns:
            Output: {USER_FIELDS: result_dict} 格式的输出

        Raises:
            BuildError: 执行失败时抛出异常
        """
        try:
            workflow_logger.debug(
                "FlowCode component invoke started",
                event_type=LogEventType.WORKFLOW_COMPONENT_START,
                component_id=session.get_component_id(),
                component_type_str=JIUWEN_CODE_TYPE,
                session_id=session.get_session_id(),
            )

            # 1. 黑名单检查
            self._check_blacklist(self._conf.code)

            # 2. 懒加载 CodeRunner
            self._ensure_code_runner()

            # Shared callbacks handle type conversion. Fill remaining null inputs
            # here so direct component calls also receive the code node defaults.
            user_fields = inputs.get(USER_FIELDS, inputs) if inputs else {}
            input_definitions = (self._conf.user_fields or {}).get("inputs") or []
            user_fields = _fill_null_inputs(user_fields, input_definitions)

            result_dict, function_log = await self._execute_with_log(
                user_fields, session=session
            )
            if function_log:
                try:
                    await session.trace(data={"function_log": function_log})
                except Exception as e:
                    workflow_logger.warning(f"Fail record function log. {e}")

            workflow_logger.debug(
                "FlowCode component invoke succeeded",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_id=session.get_component_id(),
                component_type_str=JIUWEN_CODE_TYPE,
                session_id=session.get_session_id(),
            )

            if hasattr(session, 'trace'):
                await session.trace(data={
                    "code_info": {
                        "inputs": user_fields,
                        "outputs": result_dict,
                    }
                })

            # 6. 包装返回格式
            return {USER_FIELDS: result_dict}

        except Exception as e:
            workflow_logger.error(
                "FlowCode invoke failed",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_id=session.get_component_id(),
                component_type_str=JIUWEN_CODE_TYPE,
                session_id=session.get_session_id(),
                exception=e,
            )
            raise build_error(
                StatusCode.WORKFLOW_COMPONENT_EXECUTION_ERROR,
                comp=session.get_component_id(),
                ability="invoke",
                reason=str(e),
                workflow=session.get_workflow_id(),
                cause=e,
            )

    async def stream(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> AsyncIterator[Output]:
        """流式输出（当前实现为单次yield）

        Args:
            inputs: 输入数据
            session: 会话上下文
            context: 模型上下文

        Yields:
            Output: invoke() 的返回值
        """
        result = await self.invoke(inputs, session, context)
        yield result


__all__ = [
    "FlowCode",
    "FlowCodeConfig",
    "JIUWEN_CODE_TYPE",
]

#!/usr/bin/env python3
import sys
from abc import ABC, abstractmethod
import subprocess

from .util import ExecutionResult


class BaseSandbox(ABC):
    """Base class for all sandbox implementations.

    New sandbox types register automatically via subclassing:

        class MyRunner(BaseSandbox, sandbox_type='my_sandbox'):
            ...

    Then 'my_sandbox' becomes available through BaseSandbox.get_class().
    """

    _registry: dict[str, type['BaseSandbox']] = {}

    def __init_subclass__(cls, sandbox_type: str | None = None, **kwargs):
        super().__init_subclass__(**kwargs)
        if sandbox_type is not None:
            BaseSandbox._registry[sandbox_type] = cls

    @classmethod
    def get_class(cls, sandbox_type: str) -> type['BaseSandbox']:
        if sandbox_type not in cls._registry:
            available = list(cls._registry.keys())
            raise ValueError(
                f"Unknown sandbox type: '{sandbox_type}'. Available: {available}"
            )
        return cls._registry[sandbox_type]

    @abstractmethod
    def __init__(self, sandbox_config, dependency_manager=None):
        ...

    @abstractmethod
    def run(self, raw_code, base_code, lang, timeout=0, dep_name=None) -> ExecutionResult:
        ...

    @staticmethod
    def pre_init(sandbox_config):
        """Optional one-time class-level initialization. Override if needed."""
        pass

    @staticmethod
    def _limit_and_drop_privileges(timeout: float):
        """agent-studio:F-008：LocalRunner 子进程资源限制与降权（仅 POSIX）。"""
        import os
        import resource

        cpu_seconds = max(1, int(timeout) + 5) if timeout and timeout > 0 else 65
        try:
            memory_limit = int(os.environ.get('SANDBOX_MAX_MEMORY_BYTES', '') or 2 * 1024 * 1024 * 1024)
        except ValueError:
            memory_limit = 2 * 1024 * 1024 * 1024
        limits = (
            (resource.RLIMIT_CORE, 0),
            (resource.RLIMIT_FSIZE, 64 * 1024 * 1024),
            (resource.RLIMIT_CPU, cpu_seconds),
            (resource.RLIMIT_AS, memory_limit),
        )
        for limit_type, limit_value in limits:
            try:
                resource.setrlimit(limit_type, (limit_value, limit_value))
            except (OSError, ValueError):
                pass
        # 可选降权：配置 SANDBOX_RUN_UID / SANDBOX_RUN_GID 后，以专用低权限用户执行
        try:
            uid = int(os.environ.get('SANDBOX_RUN_UID', '') or 0)
            gid = int(os.environ.get('SANDBOX_RUN_GID', '') or 0)
        except ValueError:
            uid = gid = 0
        try:
            if gid > 0:
                os.setgroups([])
                os.setgid(gid)
            if uid > 0:
                os.setuid(uid)
        except OSError:
            pass

    @staticmethod
    def _limit_and_drop_privileges_factory(timeout: float):
        """返回绑定执行时长资源限制的 preexec 回调。"""
        def _preexec():
            BaseSandbox._limit_and_drop_privileges(timeout)
        return _preexec

    @staticmethod
    def _execute_process(cmd, envs, timeout, pass_fds=(), harden: bool = False):
        """Run a subprocess with timeout, returning ExecutionResult.

        harden=True（LocalRunner 路径）：POSIX 下施加 RLIMIT 资源限制与可选降权，
        并使用一次性临时工作目录，不暴露服务进程 cwd。
        bwrap 路径保持 harden=False，避免干扰其自身的 seccomp/namespace 隔离。
        """
        import os
        import tempfile
        try:
            popen_kwargs = dict(
                env=envs,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
            )
            if sys.platform == 'win32':
                popen_kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_kwargs['start_new_session'] = True
                popen_kwargs['pass_fds'] = pass_fds
                if harden:
                    # agent-studio:F-008：限制资源/降权，并使用一次性工作目录
                    popen_kwargs['preexec_fn'] = BaseSandbox._limit_and_drop_privileges_factory(timeout)
                    popen_kwargs['cwd'] = tempfile.mkdtemp(prefix='sandbox_run_')
            process = subprocess.Popen(cmd, **popen_kwargs)
            stdout, stderr = process.communicate(timeout=timeout)
            return ExecutionResult(process.returncode, stdout, stderr)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            return ExecutionResult(-1, '', 'code execution timeout.')

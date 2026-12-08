#!/usr/bin/env python3
import os
import sys

from .base import BaseSandbox
from .util import generate_eval_command, merge_environments

_INTERPRETER_EXE = {
    'python': 'python.exe' if sys.platform == 'win32' else 'python',
    'javascript': 'node.exe' if sys.platform == 'win32' else 'node',
}

# agent-studio:F-008：LocalRunner 子进程环境变量白名单，
# 不再继承后端完整 os.environ（避免泄漏凭据/启用注入类变量）
_SAFE_HOST_ENV_KEYS = (
    'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'TMP', 'TEMP',
    'SYSTEMROOT', 'SYSTEMDRIVE', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMFILES(X86)',
    'APPDATA', 'LOCALAPPDATA', 'PATHEXT', 'WINDIR',
)


def _build_safe_host_env() -> dict:
    return {key: os.environ[key] for key in _SAFE_HOST_ENV_KEYS if key in os.environ}


class LocalRunner(BaseSandbox, sandbox_type='local'):
    def __init__(self, sandbox_config, dependency_manager=None):
        super().__init__(sandbox_config, dependency_manager)
        self._sandbox_config = sandbox_config
        self._dep_mngr = dependency_manager

    def run(self, raw_code, base_code, lang, timeout=0, dep_name=None):
        interpreter = None
        envs = _build_safe_host_env()
        if self._dep_mngr:
            dep_envs, _ = self._dep_mngr.get_dependency_setting(lang, dep_name)
            envs = merge_environments(envs, dep_envs)
            # On Windows, CreateProcess searches the calling process's
            # directory before PATH, so a bare 'python'/'node' may resolve
            # to the server's own interpreter. Use the full path instead.
            dep_path = dep_envs.get('PATH', '')
            if sys.platform == 'win32' and dep_path and lang in _INTERPRETER_EXE:
                full_path = os.path.join(dep_path, _INTERPRETER_EXE[lang])
                if os.path.isfile(full_path):
                    interpreter = full_path

        cmd = generate_eval_command(lang, interpreter, base_code, raw_code)
        # harden=True：LocalRunner 无 namespace/seccomp 隔离，需施加资源限制与降权
        return self._execute_process(cmd, envs, timeout, harden=True)

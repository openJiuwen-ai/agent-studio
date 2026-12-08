# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
MCP stdio 子进程安全守卫（agent-studio:F-007）。

用户通过创作 API 提交的 stdio command/args/env 属于特权配置：

1. command 必须命中管理员配置的白名单（``MCP_STDIO_COMMAND_ALLOWLIST``），
   白名单未配置时拒绝一切 stdio 命令；shell 解释器一律拒绝；
2. args 拒绝解释器的代码求值/模块加载类参数（-c/-m/-e 等，含 -eCODE、--eval=x
   等紧贴写法）；
3. env 绝不继承后端进程环境，仅白名单键可通过；白名单未配置时 fail-closed
   （全部丢弃），配置为 ``*`` 时才显式全放行；
   ``LD_PRELOAD``/``PYTHONPATH`` 等危险变量无论如何强制丢弃。
"""
import os
import re

from openjiuwen.core.common.logging import logger

from openjiuwen_studio.core.config import settings

# 拒绝作为 stdio 命令启动的 shell 解释器
_SHELL_INTERPRETER_NAMES = frozenset({
    "sh", "bash", "zsh", "fish", "csh", "tcsh", "ksh", "dash", "ash", "busybox",
    "cmd", "powershell", "pwsh", "wsl",
})

# 解释器的代码求值/模块加载类参数（白名单放行解释器时阻止其等价于任意代码执行）
_INTERPRETER_EVAL_FLAGS = frozenset({
    "-c", "--command", "-m", "--module", "-e", "--eval", "--exec",
    "-p", "--print", "-x",
})

# 无论如何都不允许注入子进程的环境变量
_ALWAYS_BLOCKED_ENV_KEYS = frozenset({
    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "LD_RUN_PATH",
    "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH",
    "PYTHONPATH", "PYTHONSTARTUP", "PYTHONHOME", "PYTHONINSPECT",
    "NODE_OPTIONS", "NODE_PATH",
    "RUBYOPT", "PERL5OPT", "PERL5LIB", "BASH_ENV", "ENV", "CDPATH", "IFS",
})

_DANGEROUS_ENV_KEY_PREFIXES = ("LD_", "DYLD_", "PYTHON", "NODE_", "RUBY", "PERL")

# agent-studio:F-007 审查修复：解释器求值类短旗标的前缀匹配（覆盖 -c / -m / -e /
# -p / -x 及与其他短旗标的组合紧贴写法，如 -eCODE、-qec），仅整串精确比对会被绕过
_SHORT_EVAL_FLAG_RE = re.compile(r"^-[a-za-z]*[cmepx]", re.IGNORECASE)
_LONG_EVAL_FLAG_RE = re.compile(r"^--(?:command|module|eval|exec|print)(?:=.*)?$", re.IGNORECASE)


def _normalize_command_for_compare(command: str) -> str:
    return command.strip().lower().replace("\\", "/")


def validate_mcp_stdio_command(command: object) -> str:
    """
    校验 MCP stdio 命令：必须在管理员配置的白名单内，并拒绝 shell 解释器。
    未配置白名单（或配置为空）时拒绝一切 stdio 命令。
    """
    cmd = str(command or "").strip()
    if not cmd:
        raise ValueError("MCP stdio command is empty")
    for ch in ("&", "|", ";", "`", "$", "\n", "\r"):
        if ch in cmd:
            raise ValueError("MCP stdio command contains shell metacharacters")
    basename = os.path.basename(cmd.replace("\\", "/")).lower()
    if basename.endswith(".exe"):
        basename = basename[:-4]
    if basename in _SHELL_INTERPRETER_NAMES:
        raise ValueError(f"MCP stdio command '{cmd}' is a shell interpreter and is not allowed")

    allowlist_raw = (settings.mcp_stdio_command_allowlist or "").strip()
    allowlist = {
        _normalize_command_for_compare(item)
        for item in allowlist_raw.split(",") if item.strip()
    }
    if not allowlist:
        raise ValueError(
            "MCP stdio plugins are disabled: MCP_STDIO_COMMAND_ALLOWLIST is not configured"
        )
    normalized = _normalize_command_for_compare(cmd)
    if normalized not in allowlist and basename not in allowlist:
        raise ValueError(f"MCP stdio command '{cmd}' is not in the configured allowlist")
    return cmd


def validate_mcp_stdio_args(args: object) -> list:
    """校验 stdio args：拒绝解释器的代码求值类参数（含 -eCODE / --eval=x 等紧贴写法）。"""
    safe_args: list = []
    for arg in (args or []):
        text = str(arg)
        if text.strip().lower() in _INTERPRETER_EVAL_FLAGS:
            raise ValueError(f"MCP stdio arg '{text}' is a code-evaluation flag and is not allowed")
        if _SHORT_EVAL_FLAG_RE.match(text.strip()) or _LONG_EVAL_FLAG_RE.match(text.strip()):
            raise ValueError(f"MCP stdio arg '{text}' looks like a code-evaluation flag and is not allowed")
        safe_args.append(text)
    return safe_args


def build_safe_stdio_env(user_env: object) -> dict:
    """
    构建 stdio 子进程环境变量：绝不继承后端进程环境，
    仅允许白名单键通过，并强制丢弃 LD_PRELOAD/PYTHONPATH 等危险变量。

    fail-closed 语义：白名单（``MCP_STDIO_ENV_ALLOWLIST``）未配置或为空时，
    返回空 dict，不放行任何用户环境变量；仅当白名单显式包含 ``*`` 时才全放行
    （危险变量仍强制丢弃）。
    """
    allowlist_raw = (settings.mcp_stdio_env_allowlist or "").strip()
    allowlist_items = {part.strip().upper() for part in allowlist_raw.split(",") if part.strip()}
    allow_all = "*" in allowlist_items
    allowlist = allowlist_items - {"*"}
    if not allowlist and not allow_all:
        # agent-studio:F-007 审查修复：白名单为空时不得因短路而全放行，改为 fail-closed
        logger.warning("MCP stdio env allowlist is not configured; dropping all user env vars")
        return {}
    safe_env: dict = {}
    for key, value in (user_env or {}).items():
        key_upper = str(key).upper()
        if key_upper in _ALWAYS_BLOCKED_ENV_KEYS or key_upper.startswith(_DANGEROUS_ENV_KEY_PREFIXES):
            logger.warning(f"Dropped dangerous env var for MCP stdio subprocess: {key}")
            continue
        if not allow_all and key_upper not in allowlist:
            logger.warning(f"Dropped non-allowlisted env var for MCP stdio subprocess: {key}")
            continue
        safe_env[str(key)] = str(value)
    return safe_env

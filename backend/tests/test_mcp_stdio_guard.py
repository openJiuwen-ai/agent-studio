# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""Tests for MCP stdio subprocess guard (agent-studio:F-007 审查整改)."""
import pytest

from openjiuwen_studio.core.common.mcp_stdio_guard import (
    build_safe_stdio_env,
    validate_mcp_stdio_args,
    validate_mcp_stdio_command,
)
from openjiuwen_studio.core.config import settings


@pytest.fixture
def cmd_allowlist(monkeypatch):
    monkeypatch.setattr(settings, "mcp_stdio_command_allowlist", "uvx,npx,node,C:/tools/run.exe")


@pytest.fixture
def env_allowlist(monkeypatch):
    monkeypatch.setattr(
        settings,
        "mcp_stdio_env_allowlist",
        "PATH,HOME,LANG,LC_ALL,TMPDIR,TMP,TEMP,SYSTEMROOT,SYSTEMDRIVE",
    )


class TestValidateMcpStdioCommand:
    @staticmethod
    def test_allowlisted_command_passes(cmd_allowlist):
        assert validate_mcp_stdio_command("uvx") == "uvx"
        assert validate_mcp_stdio_command("C:/tools/run.exe") == "C:/tools/run.exe"

    @staticmethod
    def test_shell_interpreter_rejected(cmd_allowlist):
        for cmd in ("bash", "powershell.exe", "cmd"):
            with pytest.raises(ValueError):
                validate_mcp_stdio_command(cmd)

    @staticmethod
    def test_non_allowlisted_command_rejected(cmd_allowlist):
        with pytest.raises(ValueError):
            validate_mcp_stdio_command("python")

    @staticmethod
    def test_empty_allowlist_fails_closed(monkeypatch):
        monkeypatch.setattr(settings, "mcp_stdio_command_allowlist", "")
        with pytest.raises(ValueError):
            validate_mcp_stdio_command("uvx")


class TestValidateMcpStdioArgs:
    @pytest.mark.parametrize("arg", ["-c", "-m", "-e", "-p", "-x", "-eCODE", "--eval=x", "--module", "-ec"])
    def test_eval_flags_rejected(self, arg):
        with pytest.raises(ValueError):
            validate_mcp_stdio_args([arg])

    @staticmethod
    def test_normal_args_pass():
        assert validate_mcp_stdio_args(["--help", "-I", "-v", "server.py", "--port=8080"]) == [
            "--help", "-I", "-v", "server.py", "--port=8080",
        ]

    @staticmethod
    def test_non_list_input_passes_through():
        assert validate_mcp_stdio_args(None) == []


class TestBuildSafeStdioEnv:
    @staticmethod
    def test_blank_allowlist_fails_closed(monkeypatch):
        monkeypatch.setattr(settings, "mcp_stdio_env_allowlist", "")
        assert build_safe_stdio_env({"PATH": "/usr/bin", "FOO": "bar"}) == {}

    @staticmethod
    def test_star_allowlist_allows_all_except_dangerous(monkeypatch):
        monkeypatch.setattr(settings, "mcp_stdio_env_allowlist", "*")
        env = build_safe_stdio_env({"PATH": "/usr/bin", "FOO": "bar", "LD_PRELOAD": "/tmp/evil.so"})
        assert env == {"PATH": "/usr/bin", "FOO": "bar"}

    @staticmethod
    def test_allowlisted_keys_pass(env_allowlist):
        env = build_safe_stdio_env({"PATH": "/usr/bin", "HOME": "/root"})
        assert env == {"PATH": "/usr/bin", "HOME": "/root"}

    @staticmethod
    def test_non_allowlisted_keys_dropped(env_allowlist):
        env = build_safe_stdio_env({"PATH": "/usr/bin", "SECRET_TOKEN": "x"})
        assert env == {"PATH": "/usr/bin"}

    @pytest.mark.parametrize("key", ["LD_PRELOAD", "PYTHONPATH", "NODE_OPTIONS", "DYLD_INSERT_LIBRARIES"])
    def test_dangerous_keys_always_dropped(self, key, monkeypatch):
        monkeypatch.setattr(settings, "mcp_stdio_env_allowlist", "*")
        assert build_safe_stdio_env({key: "evil"}) == {}

# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
react_skill_sysop 单元测试（issue #1824：ReAct skill 工具沙箱模式）

覆盖:
- REACT_SKILL_EXEC_MODE 解析（local / sandbox / auto；显式 sandbox 缺沙箱服务器时报错）
- 沙箱卡片：per-agent isolation prefix、SYSTEM scope、与无 prefix 卡片不冲突
- skill 文件上传：容器路径映射、缺失目录容忍、上传失败 fail-closed
- 沙箱模式注册：三个工具挂载、上传失败向上抛、已注册卡片模式冲突拒绝
- agent_id 路径穿越防护
"""

# pylint: disable=no-self-use

import posixpath
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_runtime.runner.react_skill_sysop import (
    EXEC_MODE_LOCAL,
    EXEC_MODE_SANDBOX,
    SANDBOX_SKILL_ROOT,
    build_sandbox_card,
    is_safe_skill_name,
    register_skill_tools,
    resolve_exec_mode,
    safe_agent_segment,
    sandbox_skill_dir,
    upload_skills_to_sandbox,
)

SANDBOX_SERVER = "http://127.0.0.1:8321"


def _settings(exec_mode="local", server="", scope="system"):
    """构造仅含本模块用到的字段的 settings 替身。"""
    return SimpleNamespace(
        react_skill=SimpleNamespace(exec_mode=exec_mode),
        security_sandbox=SimpleNamespace(
            server=server,
            sandbox_type="jiuwenbox",
            idle_ttl_seconds=600,
            timeout_seconds=900,
            scope=scope,
        ),
    )


@pytest.fixture(name="cleanup_sysops")
def _cleanup_sysops():
    """回收测试注册到进程级 resource_mgr 的 SysOperation（含自动注册的工具）。"""
    from openjiuwen.core.runner import Runner

    created = []
    yield created
    for sys_op_id, tag in created:
        try:
            Runner.resource_mgr.remove_sys_operation(sys_op_id, tag=tag)
        except Exception:  # noqa: BLE001  # 清理失败不影响断言
            pass


class TestResolveExecMode:
    """REACT_SKILL_EXEC_MODE → 实际运行模式。"""

    @staticmethod
    @pytest.mark.parametrize(
        ("exec_mode", "server", "expected"),
        [
            ("local", "", EXEC_MODE_LOCAL),
            # local 不读沙箱配置：配了沙箱服务器也保持本地（兼容既有部署）
            ("local", SANDBOX_SERVER, EXEC_MODE_LOCAL),
            ("sandbox", SANDBOX_SERVER, EXEC_MODE_SANDBOX),
            ("auto", "", EXEC_MODE_LOCAL),
            ("auto", SANDBOX_SERVER, EXEC_MODE_SANDBOX),
        ],
    )
    def test_mode_matrix(exec_mode, server, expected):
        assert resolve_exec_mode(_settings(exec_mode, server)) == expected

    @staticmethod
    def test_explicit_sandbox_without_server_raises():
        with pytest.raises(RuntimeError, match="SECURITY_SANDBOX_SERVER"):
            resolve_exec_mode(_settings("sandbox", ""))


class TestSafeAgentSegment:
    """agent_id 用于容器路径与隔离前缀前的清洗。"""

    @staticmethod
    def test_plain_id_kept():
        assert safe_agent_segment("agent-1_2.3") == "agent-1_2.3"

    @staticmethod
    def test_empty_id_falls_back():
        assert safe_agent_segment("") == "react_agent"
        assert safe_agent_segment(None) == "react_agent"

    @staticmethod
    def test_unsafe_id_stays_under_skill_root():
        for raw in ("../../etc/passwd", "a/b", "..", ".", "agent 1"):
            segment = safe_agent_segment(raw)
            assert "/" not in segment
            container_dir = sandbox_skill_dir(raw)
            assert container_dir.startswith(SANDBOX_SKILL_ROOT + "/")
            # normpath 后仍在根目录下（无 .. 回退）
            assert posixpath.normpath(container_dir).startswith(SANDBOX_SKILL_ROOT + "/")

    @staticmethod
    def test_distinct_unsafe_ids_do_not_collide():
        assert safe_agent_segment("a/b") != safe_agent_segment("a_b")


class TestIsSafeSkillName:
    """skill 名必须是单个路径片段。"""

    @staticmethod
    @pytest.mark.parametrize("name", ["demo", "数据分析", "my skill", "v1.2_final"])
    def test_accepts_plain_names(name):
        assert is_safe_skill_name(name)

    @staticmethod
    @pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", "/abs", "../x", None, 1])
    def test_rejects_path_like_names(name):
        assert not is_safe_skill_name(name)


class TestBuildSandboxCard:
    """沙箱卡片构造。"""

    @staticmethod
    def test_card_is_per_agent_sandbox():
        from openjiuwen.core.sys_operation import OperationMode

        card = build_sandbox_card("react_skill_a1", "a1", _settings("sandbox", SANDBOX_SERVER))

        assert card.id == "react_skill_a1"
        assert card.mode == OperationMode.SANDBOX
        gateway = card.gateway_config
        assert gateway.isolation.container_scope.value == "system"
        assert gateway.isolation.prefix == "react-skill-a1-"
        assert gateway.launcher_config.base_url == SANDBOX_SERVER
        assert gateway.launcher_config.sandbox_type == "jiuwenbox"
        assert gateway.launcher_config.idle_ttl_seconds == 600
        assert gateway.timeout_seconds == 900

    @staticmethod
    def test_session_scope_falls_back_to_system():
        """卡片按 agent 复用且不 remove，SESSION scope 会把首个会话 key 钉死，降级为 SYSTEM。"""
        card = build_sandbox_card(
            "react_skill_a1", "a1", _settings("sandbox", SANDBOX_SERVER, scope="session")
        )

        assert card.gateway_config.isolation.container_scope.value == "system"

    @staticmethod
    def test_prefix_avoids_isolation_key_conflict():
        """无 prefix 的启动卡片与 per-agent 卡片、不同 agent 之间的 isolation key 必须互不相同。"""
        from openjiuwen.core.sys_operation import OperationMode, SysOperation, SysOperationCard
        from openjiuwen.core.sys_operation.config import (
            ContainerScope,
            PreDeployLauncherConfig,
            SandboxGatewayConfig,
            SandboxIsolationConfig,
        )

        unprefixed = SysOperationCard(
            id="flow_code_sandbox_sys_op",
            mode=OperationMode.SANDBOX,
            gateway_config=SandboxGatewayConfig(
                isolation=SandboxIsolationConfig(container_scope=ContainerScope.SYSTEM),
                launcher_config=PreDeployLauncherConfig(
                    base_url=SANDBOX_SERVER, sandbox_type="jiuwenbox"
                ),
            ),
        )
        settings = _settings("sandbox", SANDBOX_SERVER)
        agent_a = build_sandbox_card("react_skill_a", "a", settings)
        agent_b = build_sandbox_card("react_skill_b", "b", settings)

        templates = {
            SysOperation(card).isolation_key_template for card in (unprefixed, agent_a, agent_b)
        }
        assert len(templates) == 3

    @staticmethod
    def test_unprefixed_card_conflicts_with_another_unprefixed_card():
        """反证：同 isolation key、不同 op id 会被框架拒绝（per-agent prefix 的必要性）。"""
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.sys_operation import OperationMode, SysOperationCard
        from openjiuwen.core.sys_operation.config import (
            ContainerScope,
            PreDeployLauncherConfig,
            SandboxGatewayConfig,
            SandboxIsolationConfig,
        )

        def _unprefixed(op_id):
            return SysOperationCard(
                id=op_id,
                mode=OperationMode.SANDBOX,
                gateway_config=SandboxGatewayConfig(
                    isolation=SandboxIsolationConfig(container_scope=ContainerScope.SYSTEM),
                    launcher_config=PreDeployLauncherConfig(
                        base_url=SANDBOX_SERVER, sandbox_type="jiuwenbox"
                    ),
                ),
            )

        first = Runner.resource_mgr.add_sys_operation(_unprefixed("test-unprefixed-1"))
        try:
            second = Runner.resource_mgr.add_sys_operation(_unprefixed("test-unprefixed-2"))
            assert not second.is_ok()
            assert "Isolation key template" in str(second.error())
        finally:
            Runner.resource_mgr.remove_sys_operation("test-unprefixed-1")


class TestUploadSkillsToSandbox:
    """skill 文件上传到容器目录。"""

    @staticmethod
    def _fs_op(code=0):
        fs_op = MagicMock()
        fs_op.upload_file = AsyncMock(return_value=SimpleNamespace(code=code, message=""))
        return fs_op

    @staticmethod
    def _make_skill_tree(tmp_path):
        skill_root = tmp_path / "skills"
        (skill_root / "demo" / "scripts").mkdir(parents=True)
        (skill_root / "demo" / "SKILL.md").write_text("# demo", encoding="utf-8")
        (skill_root / "demo" / "scripts" / "run.py").write_text("print(1)", encoding="utf-8")
        (skill_root / "other").mkdir()
        (skill_root / "other" / "SKILL.md").write_text("# other", encoding="utf-8")
        return skill_root

    @pytest.mark.asyncio
    async def test_uploads_named_skill_with_container_paths(self, tmp_path):
        skill_root = self._make_skill_tree(tmp_path)
        fs_op = self._fs_op()

        uploaded = await upload_skills_to_sandbox(
            fs_op,
            str(skill_root),
            "/tmp/agent-studio/react-skills/a1",
            ["demo"],
        )

        assert uploaded == 2
        calls = fs_op.upload_file.await_args_list
        targets = {call.kwargs["target_path"] for call in calls}
        assert targets == {
            "/tmp/agent-studio/react-skills/a1/demo/SKILL.md",
            "/tmp/agent-studio/react-skills/a1/demo/scripts/run.py",
        }
        assert all(call.kwargs["overwrite"] is True for call in calls)
        # 只上传声明的 skill，未声明的目录不进沙箱
        assert all("other" not in target for target in targets)

    @pytest.mark.asyncio
    async def test_uploads_whole_tree_when_no_names(self, tmp_path):
        skill_root = self._make_skill_tree(tmp_path)
        fs_op = self._fs_op()

        uploaded = await upload_skills_to_sandbox(
            fs_op, str(skill_root), "/tmp/agent-studio/react-skills/a1"
        )

        assert uploaded == 3

    @pytest.mark.asyncio
    async def test_missing_local_dir_is_skipped(self, tmp_path):
        skill_root = self._make_skill_tree(tmp_path)
        fs_op = self._fs_op()

        uploaded = await upload_skills_to_sandbox(
            fs_op,
            str(skill_root),
            "/tmp/agent-studio/react-skills/a1",
            ["demo", "not-downloaded"],
        )

        assert uploaded == 2

    @pytest.mark.asyncio
    async def test_upload_failure_raises(self, tmp_path):
        skill_root = self._make_skill_tree(tmp_path)
        fs_op = self._fs_op(code=1001)

        with pytest.raises(RuntimeError, match="Failed to upload skill file to sandbox"):
            await upload_skills_to_sandbox(
                fs_op,
                str(skill_root),
                "/tmp/agent-studio/react-skills/a1",
                ["demo"],
            )

    @pytest.mark.asyncio
    async def test_symlinks_are_skipped(self, tmp_path):
        skill_root = self._make_skill_tree(tmp_path)
        secret = tmp_path / "host-secret.txt"
        secret.write_text("secret", encoding="utf-8")
        (skill_root / "demo" / "link.txt").symlink_to(secret)
        fs_op = self._fs_op()

        uploaded = await upload_skills_to_sandbox(
            fs_op,
            str(skill_root),
            "/tmp/agent-studio/react-skills/a1",
            ["demo"],
        )

        assert uploaded == 2
        targets = {call.kwargs["target_path"] for call in fs_op.upload_file.await_args_list}
        assert not any(target.endswith("link.txt") for target in targets)

    @pytest.mark.asyncio
    async def test_unsafe_skill_names_are_skipped(self, tmp_path):
        """含 / 或 .. 的 skill 名不上传：否则会把宿主机 skill 根目录之外的文件搬进沙箱。"""
        skill_root = self._make_skill_tree(tmp_path)
        (tmp_path / "host-secret.txt").write_text("secret", encoding="utf-8")
        fs_op = self._fs_op()

        uploaded = await upload_skills_to_sandbox(
            fs_op,
            str(skill_root),
            "/tmp/agent-studio/react-skills/a1",
            ["demo", "../../host-secret.txt", "..", "a\\b"],
        )

        assert uploaded == 2
        targets = {call.kwargs["target_path"] for call in fs_op.upload_file.await_args_list}
        assert all(target.startswith("/tmp/agent-studio/react-skills/a1/demo/") for target in targets)


class TestRegisterSandboxSkillTools:
    """沙箱模式注册（真实 resource_mgr，上传打桩）。"""

    @staticmethod
    def _agent():
        agent = MagicMock()
        agent.ability_manager = MagicMock()
        return agent

    @staticmethod
    def _skill_dir(tmp_path):
        skill_dir = tmp_path / "skills"
        (skill_dir / "demo").mkdir(parents=True)
        (skill_dir / "demo" / "SKILL.md").write_text("# demo", encoding="utf-8")
        return skill_dir

    @pytest.mark.asyncio
    async def test_registers_tools_and_uploads_to_container_dir(self, tmp_path, cleanup_sysops):
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.sys_operation import OperationMode, SysOperationCard

        agent = self._agent()
        agent_id = "sandbox-agent-001"
        sys_op_id = f"react_skill_{agent_id}"
        cleanup_sysops.append((sys_op_id, agent_id))
        skill_dir = self._skill_dir(tmp_path)

        with patch(
            "agent_runtime.common.config.settings", _settings("sandbox", SANDBOX_SERVER)
        ), patch(
            "agent_runtime.runner.react_skill_sysop.upload_skills_to_sandbox",
            new=AsyncMock(return_value=1),
        ) as upload:
            await register_skill_tools(
                agent,
                agent_id,
                str(skill_dir),
                [{"name": "demo", "description": "d"}],
                exec_mode=EXEC_MODE_SANDBOX,
            )

        upload.assert_awaited_once()
        assert upload.await_args.args[1] == str(skill_dir)
        assert upload.await_args.args[2] == sandbox_skill_dir(agent_id)
        assert upload.await_args.args[3] == ["demo"]

        registered = {
            call.args[0].name: call.args[0].id for call in agent.ability_manager.add.call_args_list
        }
        assert registered == {
            "read_file": SysOperationCard.generate_tool_id(sys_op_id, "fs", "read_file"),
            "execute_code": SysOperationCard.generate_tool_id(sys_op_id, "code", "execute_code"),
            "execute_cmd": SysOperationCard.generate_tool_id(sys_op_id, "shell", "execute_cmd"),
        }

        sys_op = Runner.resource_mgr.get_sys_operation(sys_op_id, tag=agent_id)
        assert sys_op is not None
        assert sys_op.mode == OperationMode.SANDBOX
        assert "react-skill-sandbox-agent-001-" in sys_op.isolation_key_template

    @pytest.mark.asyncio
    async def test_upload_failure_fails_closed(self, tmp_path, cleanup_sysops):
        agent = self._agent()
        agent_id = "sandbox-agent-002"
        cleanup_sysops.append((f"react_skill_{agent_id}", agent_id))
        skill_dir = self._skill_dir(tmp_path)

        with patch(
            "agent_runtime.common.config.settings", _settings("sandbox", SANDBOX_SERVER)
        ), patch(
            "agent_runtime.runner.react_skill_sysop.upload_skills_to_sandbox",
            new=AsyncMock(side_effect=RuntimeError("sandbox unreachable")),
        ):
            with pytest.raises(RuntimeError, match="sandbox unreachable"):
                await register_skill_tools(
                    agent,
                    agent_id,
                    str(skill_dir),
                    [{"name": "demo"}],
                    exec_mode=EXEC_MODE_SANDBOX,
                )

        # 沙箱不可用时不能把宿主机工具挂给模型
        agent.ability_manager.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_repeated_call_reuses_card_and_reuploads(self, tmp_path, cleanup_sysops):
        agent = self._agent()
        agent_id = "sandbox-agent-003"
        cleanup_sysops.append((f"react_skill_{agent_id}", agent_id))
        skill_dir = self._skill_dir(tmp_path)

        with patch(
            "agent_runtime.common.config.settings", _settings("sandbox", SANDBOX_SERVER)
        ), patch(
            "agent_runtime.runner.react_skill_sysop.upload_skills_to_sandbox",
            new=AsyncMock(return_value=1),
        ) as upload:
            await register_skill_tools(
                agent, agent_id, str(skill_dir), [{"name": "demo"}], exec_mode=EXEC_MODE_SANDBOX
            )
            await register_skill_tools(
                agent, agent_id, str(skill_dir), [{"name": "demo"}], exec_mode=EXEC_MODE_SANDBOX
            )

        # 卡片复用（already exist），但每次请求都重传 skill 文件
        assert upload.await_count == 2
        assert agent.ability_manager.add.call_count == 6

    @pytest.mark.asyncio
    async def test_existing_card_with_other_mode_is_rejected(self, tmp_path, cleanup_sysops):
        """同 id 已按 local 注册后再请求 sandbox：拒绝，不摘掉在飞请求可能正在用的卡。"""
        agent = self._agent()
        agent_id = "sandbox-agent-004"
        cleanup_sysops.append((f"react_skill_{agent_id}", agent_id))
        skill_dir = self._skill_dir(tmp_path)

        await register_skill_tools(agent, agent_id, str(skill_dir), exec_mode=EXEC_MODE_LOCAL)

        with patch(
            "agent_runtime.common.config.settings", _settings("sandbox", SANDBOX_SERVER)
        ), patch(
            "agent_runtime.runner.react_skill_sysop.upload_skills_to_sandbox",
            new=AsyncMock(return_value=1),
        ) as upload:
            with pytest.raises(RuntimeError, match="already registered with mode"):
                await register_skill_tools(
                    agent,
                    agent_id,
                    str(skill_dir),
                    [{"name": "demo"}],
                    exec_mode=EXEC_MODE_SANDBOX,
                )

        upload.assert_not_awaited()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

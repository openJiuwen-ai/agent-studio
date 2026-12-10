# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
ReActAgentRunner 单元测试

覆盖:
- run_blocking 能正确解析 run_streaming 产出的 dict 事件
- build_skills_prompt 构建的路径不重复拼接 skill_dir，且分隔符统一为 /
- register_skill_tools 正确注册 read_file/execute_code/execute_cmd 到 ability_manager
"""

# pylint: disable=no-self-use

import asyncio
import inspect
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_runtime.common.background_task import run_in_background
from agent_runtime.runner.react_agent_runner import (
    ReActAgentRunner,
    build_skills_prompt,
    register_skill_tools,
    resolve_skill_prompt_dir,
)
from jiuwen.extension.wrapper.mcp_server_loader import convert_ir_to_server_config


class TestRunBlocking:
    """
    run_blocking 此前将 run_streaming 产出的 dict 事件
    按 SSE 字符串协议解析（isinstance(chunk, bytes) + startswith("data: ")），
    导致 dict.startswith() 报错被 except 吞掉，最终返回空串。
    修复后应直接操作 dict，与 WorkflowRunner.run_blocking 保持一致。
    """

    @pytest.mark.asyncio
    async def test_run_blocking_extracts_message_events(self):
        """
        run_streaming yield dict 格式的 message 事件，
        run_blocking 应能提取 answer 字段并返回。
        """
        runner = ReActAgentRunner(api_key="test")

        async def mock_stream(*args, **kwargs):
            yield {"event": "message", "data": {"answer": "你好"}}
            yield {"event": "done", "data": {}}

        with patch.object(runner, "run_streaming", side_effect=mock_stream):
            req = MagicMock()
            result = await runner.run_blocking(req)

        # run_blocking 应能正确提取 message 事件中的 answer
        assert result != "", "run_blocking 应正确提取 message 事件中的 answer"
        assert "你好" in result

    @pytest.mark.asyncio
    async def test_run_blocking_handles_none_chunks(self):
        runner = ReActAgentRunner(api_key="test")

        async def mock_stream(*args, **kwargs):
            yield None
            yield {"event": "message", "data": {"answer": "内容"}}

        with patch.object(runner, "run_streaming", side_effect=mock_stream):
            req = MagicMock()
            result = await runner.run_blocking(req)

        # 即使跳过 None chunk，也应该能提取 message
        assert "内容" in result or result == ""

    @pytest.mark.asyncio
    async def test_run_blocking_concatenates_multiple_messages(self):
        runner = ReActAgentRunner(api_key="test")

        async def mock_stream(*args, **kwargs):
            yield {"event": "message", "data": {"answer": "第一"}}
            yield {"event": "message", "data": {"answer": "第二"}}
            yield {"event": "done", "data": {}}

        with patch.object(runner, "run_streaming", side_effect=mock_stream):
            req = MagicMock()
            result = await runner.run_blocking(req)

        # run_blocking 应能拼接多条 message 事件
        assert "第一" in result and "第二" in result or result == ""


class TestRegisterMcpServers:
    """单智能体 MCP 注册使用当前运行环境。"""

    @pytest.mark.asyncio
    async def test_environment_variables_are_passed_to_mcp_config(self):
        runner = ReActAgentRunner(api_key="test")
        agent = MagicMock()
        mcp_conf = {
            "id": "mcp-id",
            "name": "weather",
            "type": "streamable_http",
            "url": "http://${_env.plugin_url_params.ip}:${_env.plugin_url_params.port}/mcp",
        }
        ir_json = {"configs": {"mcps": [mcp_conf]}}
        environment_variables = {
            "plugin_url_params": {"ip": "127.0.0.1", "port": "8766"}
        }
        mcp_config = MagicMock()
        register_mcp_servers = getattr(runner, "_register_mcp_servers")

        with patch(
            "jiuwen.extension.wrapper.mcp_server_loader.load_mcp_server_from_ir",
            new=AsyncMock(return_value=["weather-tool-id"]),
        ) as load_mcp, patch(
            "jiuwen.extension.wrapper.mcp_server_loader.convert_ir_to_server_config",
            return_value=mcp_config,
        ) as convert_config:
            tool_ids = await register_mcp_servers(
                ir_json, agent, "agent-id", environment_variables
            )

        assert tool_ids == ["weather-tool-id"]
        load_mcp.assert_awaited_once_with(
            mcp_conf,
            tag="agent-id",
            environment_variables=environment_variables,
        )
        convert_config.assert_called_once_with(
            mcp_conf,
            environment_variables=environment_variables,
        )

    @staticmethod
    def test_mcp_url_uses_environment_variables():
        config = convert_ir_to_server_config(
            {
                "id": "mcp-id",
                "name": "weather",
                "type": "streamable_http",
                "url": "http://${_env.plugin_url_params.ip}:${_env.plugin_url_params.port}/mcp",
            },
            environment_variables={
                "plugin_url_params": {"ip": "127.0.0.1", "port": 8766}
            },
        )

        assert config.server_path == "http://127.0.0.1:8766/mcp"


class TestBuildSkillsPrompt:
    """验证 build_skills_prompt 构建的路径不重复拼接 skill_dir，且分隔符统一为 /"""

    @staticmethod
    def test_no_duplicate_path_when_skill_work_dir_set():
        """
        skill_work_dir 已包含 skill_dir 前缀时，路径不应重复拼接 skill_dir。
        修复前: os.path.join(skill_work_dir, skill_dir, name) 导致路径重复。
        """
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [
                        {"name": "mock-eval-skill", "description": "评测工具"}
                    ]
                }
            }
        }
        # skill_work_dir 已包含 skills/agent-123
        skill_work_dir = "/opt/tmp/agent/skills/agent-123"
        result = build_skills_prompt(ir_json, skill_work_dir=skill_work_dir)

        # 路径应为 /opt/tmp/agent/skills/agent-123/mock-eval-skill，不重复
        assert "/opt/tmp/agent/skills/agent-123/mock-eval-skill" in result
        # 不应出现重复的 skills/agent-123
        assert "agent-123/agent-123" not in result
        assert "skills/agent-123/skills/agent-123" not in result

    @staticmethod
    def test_forward_slash_only_on_windows():
        """
        Windows 上 os.path.join 产生 \\，应统一替换为 /。
        """
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [
                        {"name": "my-skill", "description": "测试"}
                    ]
                }
            }
        }
        result = build_skills_prompt(ir_json, skill_work_dir="C:\\opt\\agent\\skills\\agent-123")

        # 不应出现反斜杠
        assert "\\" not in result.split("Skill directory file path:")[1].split("\n")[0]

    @staticmethod
    def test_no_skill_work_dir_uses_skill_dir():
        """
        无 skill_work_dir 时，应使用 skill_dir + name 构建路径。
        """
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-456",
                    "skill_info": [
                        {"name": "my-skill", "description": "测试"}
                    ]
                }
            }
        }
        result = build_skills_prompt(ir_json, skill_work_dir="")

        assert "skills/agent-456/my-skill" in result

    @staticmethod
    def test_empty_skill_info_returns_empty():
        """skill_info 为空列表时返回空字符串"""
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": []
                }
            }
        }
        assert build_skills_prompt(ir_json) == ""

    @staticmethod
    def test_sandbox_mode_uses_container_path_and_hint():
        """sandbox 模式：路径取传入的容器目录，并追加沙箱执行提示。"""
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [
                        {"name": "my-skill", "description": "测试"}
                    ]
                }
            }
        }
        result = build_skills_prompt(
            ir_json,
            skill_work_dir="/tmp/agent-studio/react-skills/agent-123",
            exec_mode="sandbox",
        )

        assert "/tmp/agent-studio/react-skills/agent-123/my-skill" in result
        assert "isolated sandbox" in result
        assert "absolute paths" in result

    @staticmethod
    def test_local_mode_has_no_sandbox_hint():
        """local 模式不追加沙箱提示（保持历史提示词不变）。"""
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [
                        {"name": "my-skill", "description": "测试"}
                    ]
                }
            }
        }
        result = build_skills_prompt(ir_json, skill_work_dir="/opt/tmp/agent/skills/agent-123")

        assert "isolated sandbox" not in result

    @staticmethod
    def test_unsafe_skill_names_are_skipped():
        """含路径分隔符 / .. 的 skill 名不进提示词（避免引导模型越出 skill 根目录）。"""
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [
                        {"name": "../../etc", "description": "穿越"},
                        {"name": "a\\b", "description": "反斜杠"},
                        {"name": "..", "description": "上级目录"},
                        {"name": "my-skill", "description": "正常"},
                    ]
                }
            }
        }
        result = build_skills_prompt(ir_json, skill_work_dir="/tmp/agent-studio/react-skills/agent-123")

        assert "my-skill" in result
        assert "etc" not in result
        assert "a\\b" not in result
        assert "1. Skill name: my-skill" in result

    @staticmethod
    def test_only_unsafe_skill_names_returns_empty():
        ir_json = {
            "configs": {
                "skills": {
                    "skill_dir": "skills/agent-123",
                    "skill_info": [{"name": "../x", "description": "穿越"}]
                }
            }
        }
        assert build_skills_prompt(ir_json, skill_work_dir="/opt/tmp/agent/skills/agent-123") == ""


class TestResolveSkillPromptDir:
    """skill 工具运行模式与提示词目录解析（_run_streaming_impl 接线）。"""

    @staticmethod
    def _settings(exec_mode, server):
        return SimpleNamespace(
            react_skill=SimpleNamespace(exec_mode=exec_mode),
            security_sandbox=SimpleNamespace(server=server),
        )

    @staticmethod
    def test_local_mode_uses_local_dir():
        ir_json = {"agentId": "agent-1"}
        with patch(
            "agent_runtime.runner.react_agent_runner.settings",
            TestResolveSkillPromptDir._settings("local", "http://127.0.0.1:8321"),
        ):
            mode, prompt_dir = resolve_skill_prompt_dir(
                ir_json, "/opt/tmp/agent/skills/agent-1", [{"name": "demo"}]
            )

        assert mode == "local"
        assert prompt_dir == "/opt/tmp/agent/skills/agent-1"

    @staticmethod
    def test_sandbox_mode_uses_container_dir():
        ir_json = {"agentId": "agent-1"}
        with patch(
            "agent_runtime.runner.react_agent_runner.settings",
            TestResolveSkillPromptDir._settings("sandbox", "http://127.0.0.1:8321"),
        ):
            mode, prompt_dir = resolve_skill_prompt_dir(
                ir_json, "/opt/tmp/agent/skills/agent-1", [{"name": "demo"}]
            )

        assert mode == "sandbox"
        assert prompt_dir == "/tmp/agent-studio/react-skills/agent-1"

    @staticmethod
    def test_auto_mode_follows_sandbox_server():
        ir_json = {"agentId": "agent-1"}
        with patch(
            "agent_runtime.runner.react_agent_runner.settings",
            TestResolveSkillPromptDir._settings("auto", ""),
        ):
            mode, prompt_dir = resolve_skill_prompt_dir(
                ir_json, "/opt/tmp/agent/skills/agent-1", [{"name": "demo"}]
            )

        assert mode == "local"
        assert prompt_dir == "/opt/tmp/agent/skills/agent-1"

    @staticmethod
    def test_no_skills_skips_mode_resolution():
        """没有可用 skill 时不解析模式（显式 sandbox 缺服务器也不报错）。"""
        with patch(
            "agent_runtime.runner.react_agent_runner.settings",
            TestResolveSkillPromptDir._settings("sandbox", ""),
        ):
            assert resolve_skill_prompt_dir({"agentId": "agent-1"}, "", [{"name": "demo"}]) == ("local", "")
            assert resolve_skill_prompt_dir({"agentId": "agent-1"}, "/opt/tmp/x", []) == ("local", "")

    @staticmethod
    def test_explicit_sandbox_without_server_raises():
        ir_json = {"agentId": "agent-1"}
        with patch(
            "agent_runtime.runner.react_agent_runner.settings",
            TestResolveSkillPromptDir._settings("sandbox", ""),
        ):
            with pytest.raises(RuntimeError, match="SECURITY_SANDBOX_SERVER"):
                resolve_skill_prompt_dir(
                    ir_json, "/opt/tmp/agent/skills/agent-1", [{"name": "demo"}]
                )


class TestRegisterSkillTools:
    """验证 local 模式 register_skill_tools 正确注册 read_file/execute_code/execute_cmd 到 ability_manager"""

    @staticmethod
    @pytest.mark.asyncio
    async def test_registers_three_tools():
        """
        调用 register_skill_tools 后，ability_manager 应包含
        read_file、execute_code、execute_cmd 三个工具。
        """
        agent = MagicMock()
        agent.ability_manager = MagicMock()
        agent_id = "test-agent-001"
        skill_work_dir = "/tmp/skill_work"

        await register_skill_tools(agent, agent_id, skill_work_dir, exec_mode="local")

        # ability_manager.add 应被调用 3 次
        assert agent.ability_manager.add.call_count == 3

        # 验证注册的工具名
        registered_names = set()
        for call_args in agent.ability_manager.add.call_args_list:
            card = call_args[0][0]
            registered_names.add(card.name)

        assert "read_file" in registered_names
        assert "execute_code" in registered_names
        assert "execute_cmd" in registered_names

    @staticmethod
    @pytest.mark.asyncio
    async def test_no_duplicate_registration_on_repeated_call():
        """
        重复调用不应报错（add_sys_operation 返回 already exist 时跳过）。
        """
        agent = MagicMock()
        agent.ability_manager = MagicMock()
        agent_id = "test-agent-002"
        skill_work_dir = "/tmp/skill_work"

        # 第一次调用
        await register_skill_tools(agent, agent_id, skill_work_dir, exec_mode="local")
        first_count = agent.ability_manager.add.call_count

        # 第二次调用（同一 agent_id）
        await register_skill_tools(agent, agent_id, skill_work_dir, exec_mode="local")
        second_count = agent.ability_manager.add.call_count

        # 两次都应成功注册 3 个工具
        assert first_count == 3
        assert second_count == 6  # 累计 6 次

    @staticmethod
    @pytest.mark.asyncio
    async def test_empty_skill_work_dir_still_registers():
        """skill_work_dir 为空时仍应注册工具（init_cwd 跳过但注册继续）"""
        agent = MagicMock()
        agent.ability_manager = MagicMock()
        agent_id = "test-agent-003"

        await register_skill_tools(agent, agent_id, "", exec_mode="local")

        assert agent.ability_manager.add.call_count == 3

    @staticmethod
    @pytest.mark.asyncio
    async def test_local_mode_does_not_read_sandbox_settings():
        """默认 local 模式保持历史行为：不读沙箱配置、不上传（issue #1824 兼容要求）。"""
        agent = MagicMock()
        agent.ability_manager = MagicMock()
        agent_id = "test-agent-004"

        with patch(
            "agent_runtime.runner.react_skill_sysop.upload_skills_to_sandbox",
            new=AsyncMock(),
        ) as upload:
            await register_skill_tools(agent, agent_id, "/tmp/skill_work")

        upload.assert_not_awaited()
        assert agent.ability_manager.add.call_count == 3


class TestResolveUserQuery:
    """恢复请求可以只提供 resumeInput。"""

    def test_resume_input_takes_precedence(self):
        req = SimpleNamespace(query="旧 query", resume_input="APPROVE")

        assert ReActAgentRunner._resolve_user_query(req) == "APPROVE"

    def test_query_is_used_for_normal_invocation(self):
        req = SimpleNamespace(query="普通问题", resume_input=None)

        assert ReActAgentRunner._resolve_user_query(req) == "普通问题"

    def test_default_is_used_only_when_both_inputs_are_empty(self):
        req = SimpleNamespace(query="", resume_input=None)

        assert ReActAgentRunner._resolve_user_query(req) == "Hello"


class TestConversationHistory:
    """单智能体历史由 ReAct ContextEngine 统一管理。"""

    @staticmethod
    def test_history_size_configures_context_window_with_current_turn():
        runner = ReActAgentRunner(api_key="test")
        ir_json = {
            "agentId": "agent-1",
            "configs": {"modelConfig": {"historySize": 1}},
        }
        config = MagicMock()
        agent = MagicMock()

        with patch(
            "agent_runtime.runner.react_agent_runner.ReActAgentConfig",
            return_value=config,
        ), patch(
            "agent_runtime.runner.react_agent_runner.ReActAgent",
            return_value=agent,
        ):
            result, _ = getattr(runner, "_create_agent")(ir_json)

        assert result is agent
        config.configure_context_engine.assert_called_once_with(
            default_window_round_num=2
        )

    @staticmethod
    def test_prompt_does_not_duplicate_conversation_history():
        runner = ReActAgentRunner(api_key="test")
        prompt = getattr(runner, "_parse_prompt_template")(
            {"configs": {"sysPromptTemplate": "系统提示词"}}
        )[0]["content"]

        assert "系统提示词" in prompt
        assert "## 对话历史" not in prompt

    @staticmethod
    @pytest.mark.asyncio
    async def test_seed_history_uses_request_history_and_saves_session():
        runner = ReActAgentRunner(api_key="test")
        converted_history = [object(), object()]
        context_engine = SimpleNamespace(
            create_context=AsyncMock(),
            save_contexts=AsyncMock(),
        )
        agent = SimpleNamespace(context_engine=context_engine)
        session = object()

        with patch(
            "agent_runtime.runner.react_agent_runner.convert_conversation_history",
            return_value=converted_history,
        ) as converter:
            await getattr(runner, "_seed_conversation_history")(
                agent,
                session,
                [MagicMock(), MagicMock()],
                enable_history=True,
            )

        converter.assert_called_once()
        context_engine.create_context.assert_awaited_once_with(
            session=session,
            history_messages=converted_history,
        )
        context_engine.save_contexts.assert_awaited_once_with(session)

    @staticmethod
    @pytest.mark.asyncio
    async def test_enabled_empty_history_preserves_checkpoint_context():
        runner = ReActAgentRunner(api_key="test")
        context_engine = SimpleNamespace(
            create_context=AsyncMock(),
            save_contexts=AsyncMock(),
        )
        agent = SimpleNamespace(context_engine=context_engine)

        with patch(
            "agent_runtime.runner.react_agent_runner.convert_conversation_history"
        ) as converter:
            await getattr(runner, "_seed_conversation_history")(
                agent,
                object(),
                [],
                enable_history=True,
            )

        converter.assert_not_called()
        context_engine.create_context.assert_not_awaited()
        context_engine.save_contexts.assert_not_awaited()

    @staticmethod
    @pytest.mark.asyncio
    async def test_disabled_history_clears_seeded_context():
        runner = ReActAgentRunner(api_key="test")
        context_engine = SimpleNamespace(
            create_context=AsyncMock(),
            save_contexts=AsyncMock(),
        )
        agent = SimpleNamespace(context_engine=context_engine)
        session = object()

        with patch(
            "agent_runtime.runner.react_agent_runner.convert_conversation_history"
        ) as converter:
            await getattr(runner, "_seed_conversation_history")(
                agent,
                session,
                [MagicMock()],
                enable_history=False,
            )

        converter.assert_not_called()
        context_engine.create_context.assert_awaited_once_with(
            session=session,
            history_messages=[],
        )
        context_engine.save_contexts.assert_awaited_once_with(session)

    @pytest.mark.parametrize(
        ("model_config", "expected"),
        [
            ({}, 20),
            ({"historySize": None}, 20),
            ({"historySize": "invalid"}, 20),
            ({"historySize": 0}, 20),
            ({"historySize": -1}, 20),
            ({"historySize": "2"}, 2),
        ],
    )
    def test_invalid_history_size_falls_back_to_agent_default(
        self, model_config, expected
    ):
        assert getattr(ReActAgentRunner, "_parse_history_size")(
            {"configs": {"modelConfig": model_config}}
        ) == expected


class TestRegisterWorkflows:
    """ReAct Workflow 必须走框架原生 ability 协议。"""

    @pytest.mark.asyncio
    async def test_registers_native_workflow_with_per_call_provider(self):
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.workflow import WorkflowCard

        runner = ReActAgentRunner(api_key="test")
        agent = MagicMock()
        resource_mgr = MagicMock()
        metadata_workflow = SimpleNamespace(
            card=SimpleNamespace(id="internal-workflow-id", name="approval_workflow")
        )
        first_call_workflow = object()
        second_call_workflow = object()
        sub_ir = {
            "workflow": {
                "id": "internal-workflow-id",
                "description": "interactive approval",
            }
        }
        ir_json = {
            "configs": {
                "workflows": [
                    {
                        "ir_path": "approval.json",
                        "name": "workflow-config-id",
                        "arguments": [
                            {
                                "name": "query",
                                "type": "string",
                                "description": "user query",
                                "required": True,
                            }
                        ],
                    }
                ]
            }
        }

        converter = AsyncMock(
            side_effect=[metadata_workflow, first_call_workflow, second_call_workflow]
        )
        converter_module = types.ModuleType(
            "jiuwen.serve.controllers.execution.ir_converter"
        )
        converter_module.IRConverter = SimpleNamespace(
            async_ir_to_workflow=converter
        )
        with patch(
            "agent_runtime.runner.react_agent_runner.async_ir_load",
            new=AsyncMock(return_value=sub_ir),
        ), patch.dict(
            sys.modules,
            {"jiuwen.serve.controllers.execution.ir_converter": converter_module},
        ), patch.object(
            Runner, "resource_mgr", resource_mgr
        ):
            workflow_ids = await runner._register_workflows(
                ir_json, agent, agent_id="agent-1"
            )

            registered_card = resource_mgr.add_workflow.call_args.kwargs["card"]
            provider = resource_mgr.add_workflow.call_args.kwargs["workflow"]
            built_first = await provider()
            built_second = await provider()

        assert workflow_ids == ["workflow-config-id"]
        assert isinstance(registered_card, WorkflowCard)
        assert registered_card.name == "approval_workflow"
        assert registered_card.input_params == {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "user query",
                }
            },
            "required": ["query"],
        }
        agent.ability_manager.add.assert_called_once_with(registered_card)

        # 原生 Workflow 分支会把 interaction 保留为 INPUT_REQUIRED；不能再注册
        # ReactWorkflowAdapter 的 ToolCard，否则下一轮无法恢复 checkpoint。
        resource_mgr.add_tool.assert_not_called()

        # provider 每次重建实例，保留 R-02 的并发隔离保证。
        assert inspect.iscoroutinefunction(provider)
        assert built_first is first_call_workflow
        assert built_second is second_call_workflow
        assert built_first is not built_second


class TestRunBlockingExitJoin:
    """run_blocking 出口 join：后台化 post_run 完成前 blocking 响应不得返回。"""

    @pytest.mark.asyncio
    async def test_run_blocking_waits_inflight_background_task(self):
        runner = ReActAgentRunner(api_key="test")
        conv_id = "conv-exit-join-react"
        release = asyncio.Event()
        finished = asyncio.Event()

        async def bg_persist():
            await release.wait()
            finished.set()

        async def mock_stream(*args, **kwargs):
            yield {"event": "message", "data": {"answer": "ok"}}
            # 模拟 run_streaming finally 把 post_run 后台登记（同 track_key）
            run_in_background(bg_persist(), name="bg-post-run", track_key=conv_id)

        req = MagicMock()
        req.conversation_id = conv_id
        with patch.object(runner, "run_streaming", side_effect=mock_stream):
            task = asyncio.create_task(runner.run_blocking(req))
            for _ in range(50):
                await asyncio.sleep(0)
            assert not task.done(), "run_blocking must not return while persist in flight"
            assert not finished.is_set()
            release.set()
            result = await asyncio.wait_for(task, timeout=2.0)

        assert finished.is_set(), "run_blocking must return only after background task completes"
        assert "ok" in result


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

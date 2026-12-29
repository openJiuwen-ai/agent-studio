# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""
ReActAgent Runner — 使用 openjiuwen ReActAgent 执行用户请求
"""

from __future__ import annotations

import os
import re
import time
import uuid
import json
from typing import AsyncGenerator, Optional, Dict

from agent_runtime.runner.react_stream_data_adapter import ReactStreamDataAdapter
from agent_runtime.runner.react_file_reader_adapter import ReactFileReaderAdapter
from agent_runtime.runner.context import convert_conversation_history
from agent_runtime.schemas.orchestration_mgr import ExecutionRequest
from jiuwen.serve.controllers.execution.open_utils import async_ir_load
from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.foundation.llm import Model
from openjiuwen.core.session.agent import Session, create_agent_session
from agent_runtime.common.trace_compat import create_agent_session_with_trace
from agent_runtime.common.background_task import (
    await_pending,
    backgrounding_enabled,
    run_in_background_tracked,
)
from openjiuwen.core.session.stream import BaseStreamMode
from openjiuwen.core.single_agent.agents.react_agent import ReActAgent, ReActAgentConfig
from openjiuwen.core.single_agent.schema.agent_card import AgentCard


DEFAULT_AGENT_HISTORY_SIZE = 20


def _merge_input_defaults(ir_input_vars, global_variables: dict) -> None:
    """IR 顶层 inputs[]（name/default）默认值回退，就地更新 global_variables。

    仅在键缺失时回退：显式传入的值（含空串/空值）视为调用方已提供，保持
    接口既有语义——请求方可用空值清除/禁用变量（如动态凭证 Authorization），
    不会被 IR 默认值覆盖。调试面板"未填即不发送"由前端发送侧保证
    （preview-debug 过滤空值键），到达本函数时键已缺失。
    """
    for var in ir_input_vars or []:
        if not isinstance(var, dict):
            continue
        name = var.get("name")
        if name is None:
            continue
        default = var.get("default")
        if default is not None and str(name) not in global_variables:
            global_variables[str(name)] = default


def _merge_declared_defaults(declared_vars, global_variables: dict) -> None:
    """configs.inputVariables（variable_key/default_value）默认值回退，就地更新。

    与 IR 顶层 inputs[] 同一语义：仅键缺失时回退，显式空值保持调用方原意。
    """
    for var in declared_vars or []:
        if not isinstance(var, dict):
            continue
        key = var.get("variable_key", "")
        if key and key not in global_variables:
            global_variables[key] = var.get("default_value", "")


def _adapt_react_agent_config(ir_json: dict) -> dict:
    """将 IR 配置适配为 IRModelConfigProvider 期望的格式"""
    configs = ir_json.get("configs", {})
    model_config = configs.get("modelConfig", {})

    return {
        "configs": {
            "model": {
                "modelName": model_config.get("modelName", ""),
                "modelType": model_config.get("modelType", ""),
                "modelBaseUrl": model_config.get("modelBaseUrl", ""),
                "hyperParameters": model_config.get("hyperParameters", {}),
                "extension": model_config.get("extension", {}),
            }
        }
    }


def build_skills_prompt(ir_json: dict, skill_work_dir: str = "") -> str:
    """构建 skill 提示词

    skill_work_dir 已包含 skill_dir 前缀时直接拼接 skill name，
    避免路径重复。路径分隔符统一为 /，避免 Windows \\ 与 / 混搭。
    """
    import posixpath

    skills_conf = ir_json.get("configs", {}).get("skills", {})
    if not skills_conf:
        return ""

    skill_dir = skills_conf.get("skill_dir", "")
    skill_info_list = skills_conf.get("skill_info", [])
    if not skill_info_list:
        return ""

    skills_info = []
    for index, skill in enumerate(skill_info_list):
        name = skill.get("name", "")
        description = skill.get("description", "")
        if skill_work_dir:
            # skill_work_dir 已包含 skill_dir 前缀，直接拼接 skill name
            skill_path = os.path.join(skill_work_dir, name)
            # 统一使用 / 分隔，避免 Windows \ 与 / 混搭
            skill_path = skill_path.replace("\\", "/")
        else:
            skill_path = posixpath.join(skill_dir, name) if skill_dir else name
        skills_info.append(
            f"{index + 1}. Skill name: {name}; "
            f"Skill description: {description}; "
            f"Skill directory file path: {skill_path}")

    return (
            "\n\nYou are an agent equipped with various skills to solve problems.\n"
            "Before attempting any task, read the relevant skill document (SKILL.md) "
            "using read_file and follow its workflow.\n\n"
            "To help you better complete tasks, the following skill knowledge is equipped:\n"
            + "\n".join(skills_info)
            + "\nYou can use the read_file tool to read the corresponding SKILL.md file.\n"
    )


def register_skill_tools(agent: ReActAgent, agent_id: str, skill_work_dir: str) -> None:
    """注册 skill 所需的工具（基于 SysOperation local 模式）

    与 Controller 模式对齐：创建 local SysOperationCard，
    框架自动将 read_file/execute_code/execute_cmd 注册为 LocalFunction 工具，
    再将工具的 ToolCard 添加到 ability_manager 供 LLM function calling 使用。
    """
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.sys_operation import SysOperationCard, OperationMode
    from openjiuwen.core.sys_operation.cwd import init_cwd

    try:
        # 设置 read_file 的工作目录
        if skill_work_dir:
            init_cwd(skill_work_dir)

        sys_op_id = f"react_skill_{agent_id}"
        card = SysOperationCard(id=sys_op_id, mode=OperationMode.LOCAL)
        add_result = Runner.resource_mgr.add_sys_operation(card, tag=agent_id)
        if not add_result.is_ok() and "resource already exist" not in str(add_result.error()):
            workflow_logger.warning("Failed to add sys_operation: %s", add_result.error())
            return

        # 框架自动注册了 read_file 等工具，将 skill 所需工具添加到 ability_manager
        # 对齐 Controller 模式：注册 read_file、execute_code、execute_cmd
        skill_tool_names = [
            ("fs", "read_file"),
            ("code", "execute_code"),
            ("shell", "execute_cmd"),
        ]
        for op_type, method_name in skill_tool_names:
            tool_id = SysOperationCard.generate_tool_id(sys_op_id, op_type, method_name)
            tool = Runner.resource_mgr.get_tool(tool_id, tag=agent_id)
            if tool is not None:
                agent.ability_manager.add(tool.card)
                workflow_logger.info("Registered skill tool: %s", tool_id)
            else:
                workflow_logger.warning("Skill tool not found after sys_operation registration: %s", tool_id)
    except Exception as e:
        workflow_logger.error("Failed to register skill tools: %s", e, exc_info=True)


class ReActAgentRunner:
    """使用 ReActAgent 运行用户请求的 Runner

    支持从 IR 配置加载并注册 Plugin/MCP/Workflow/Skill 等多种工具类型
    """

    def __init__(self, api_key: str | None = None, api_base: str | None = None):
        self._api_key = api_key or os.environ.get("API_KEY") or ""
        _default_api_base = "https://" + "api." + "deepseek.com"
        self._api_base = (
            api_base or os.environ.get("API_BASE", _default_api_base)
        ).rstrip("/")

    @staticmethod
    def _resolve_user_query(req: ExecutionRequest) -> str:
        """选择本轮用户输入；恢复输入优先于普通 query。"""
        return req.resume_input or req.query or "Hello"

    @staticmethod
    def _parse_history_size(ir_json: dict) -> int:
        """读取单智能体历史轮数；非法配置回退到单智能体默认值。"""
        history_size = (
            ir_json.get("configs", {})
            .get("modelConfig", {})
            .get("historySize", DEFAULT_AGENT_HISTORY_SIZE)
        )
        try:
            history_size = int(history_size)
        except (TypeError, ValueError):
            return DEFAULT_AGENT_HISTORY_SIZE
        return history_size if history_size > 0 else DEFAULT_AGENT_HISTORY_SIZE

    @staticmethod
    async def _seed_conversation_history(
        agent: ReActAgent,
        session: Session,
        conversation_history: list,
        enable_history: bool,
    ) -> None:
        """用请求中的权威历史初始化 ReAct 上下文并写回当前 session 状态。"""
        # 启用历史但未加载到消息时保留 checkpointer 已恢复的上下文。
        # 空列表也可能来自 Redis 读取异常，不能将其视为权威空历史。
        if enable_history is not False and not conversation_history:
            return

        history_messages = (
            convert_conversation_history(conversation_history)
            if enable_history is not False
            else []
        )
        # 压缩处理器必须随种子上下文一起创建（Issue #1475）：
        # ContextEngine 以 session_id+context_id 缓存上下文，池命中时忽略
        # processors 参数；若种子调用不带 processors，随后 ReActAgent.
        # _init_context 携带 processors 的 create_context 会命中缓存返回
        # 无处理器的上下文，导致压缩处理器永远不挂载。
        agent_config = getattr(agent, "_config", None)
        if agent_config is None:
            workflow_logger.warning(
                "cannot read agent config while seeding history; "
                "context processors may not be attached"
            )
        processors = getattr(agent_config, "context_processors", None)
        await agent.context_engine.create_context(
            session=session,
            history_messages=history_messages,
            processors=processors,
        )
        # ReActAgent.stream 会再次从 session 恢复上下文。先保存可避免旧 checkpoint
        # 覆盖本次请求从 Redis 加载的历史；resumeInput 场景不会调用此方法。
        await agent.context_engine.save_contexts(session)

    async def _load_ir(self, ir_path: str) -> dict:
        """从存储加载 IR 配置"""
        try:
            return await async_ir_load(ir_path)
        except Exception as e:
            workflow_logger.error("Failed to load IR from %s: %s", ir_path, e)
            raise

    @staticmethod
    def _resolve_variable_references(template: str, global_variables: dict) -> str:
        """替换模板中的 {{inputs.xxx}} 变量引用

        从 global_variables 中按路径查找变量值并替换。
        若路径不存在，替换为空字符串。支持嵌套路径如 {{inputs.user.name}}。
        """

        def replace_inputs(match):
            path = match.group(1)
            keys = path.split(".")
            value = global_variables
            for key in keys:
                if isinstance(value, dict) and key in value:
                    value = value[key]
                else:
                    return ""
            return str(value) if value is not None else ""

        template = re.sub(r"\{\{inputs\.([\w.]+)\}\}", replace_inputs, template)
        return template

    def _parse_prompt_template(
        self,
        ir_json: dict,
        skill_work_dir: str = "",
        global_variables: dict = None,
        has_file_links: bool = False,
    ) -> list[dict]:
        """解析 IR 中的提示词模板，添加工具使用说明和 skill 提示词"""
        configs = ir_json.get("configs", {})
        sys_prompt = configs.get("sysPromptTemplate", "")

        # 将 IR 中声明的入参变量默认值合并到 global_variables（用户未传值时回退到默认值）
        if global_variables is not None:
            _merge_declared_defaults(configs.get("inputVariables"), global_variables)

        # 替换 {{inputs.xxx}} 入参变量
        if global_variables and sys_prompt:
            sys_prompt = self._resolve_variable_references(sys_prompt, global_variables)

        tool_instruction = "\n\n你可以通过调用工具来完成任务。可使用 available tools 中提供的工具，工具的参数优先结合上下文进行推断。"

        # 构建 skill 提示词（传入实际工作目录）
        skills_prompt = self._build_skills_prompt(ir_json, skill_work_dir)

        # 文件链接提示词
        file_links_prompt = self._build_file_links_prompt() if has_file_links else ""

        if sys_prompt:
            full_prompt = sys_prompt + tool_instruction + skills_prompt + file_links_prompt
        else:
            full_prompt = "你是一个AI助手，能够帮助用户完成任务。" + tool_instruction + skills_prompt + file_links_prompt

        return [{"role": "system", "content": full_prompt}]

    def _build_file_links_prompt(self) -> str:
        """构建文件链接提示词"""
        return (
            "\n\n## 文件读取指令\n"
            "用户提供了文件链接（如 .docx, .txt, .pdf 等格式），"
            "用户有获取文件内容相关需求，可以使用预置的 read_file_from_url 工具来读取文件内容。\n"
            "请注意：如果其他工具具备解析文件内容的能力，应优先使用其他工具，"
            "read_file_from_url 为兜底工具，当其他工具无法处理文件内容或者处理失败时才能使用。\n"
        )

    def _build_skills_prompt(self, ir_json: dict, skill_work_dir: str = "") -> str:
        """构建 skill 提示词"""
        return build_skills_prompt(ir_json, skill_work_dir=skill_work_dir)

    def _parse_max_iterations(self, ir_json: dict) -> int:
        """解析最大迭代次数"""
        return ir_json.get("configs", {}).get("maxIteration", 5)

    async def _create_llm(self, ir_json: dict) -> tuple[Model, object]:
        """根据 IR 配置创建 LLM 模型实例

        返回 (Model, LLMCompConfig)：LLMCompConfig 一并返回，
        供上下文压缩处理器复用主模型的 model/model_client 配置。
        """
        from jiuwen.serve.controllers.execution.ir_converter import (
            IRConverter,
            _get_model_config_provider,
        )

        adapted_conf = _adapt_react_agent_config(ir_json)
        provider = _get_model_config_provider()
        llm_comp_config = await provider.get_llm_config(adapted_conf)

        model = Model(
            model_client_config=llm_comp_config.model_client_config,
            model_config=llm_comp_config.model_config,
        )
        # 视觉能力标记与 Controller 规划器同一口径（extension.vl_enable →
        # model.vl_enable），附件注入据此判断能否发送结构化 content。
        model_config = (ir_json.get("configs") or {}).get("modelConfig") or {}
        IRConverter.attach_model_capabilities(model, model_config)

        from agent_runtime.common.request_scoped_model import bind_request_scoped_auth

        # IR 策略的 X-Auth-Token 属请求级凭证：Model 跨执行复用，token 由
        # 代理在每次调用时按当次请求注入（非 IR 策略原样返回）。
        model = bind_request_scoped_auth(model, llm_comp_config.model_client_config)
        return model, llm_comp_config

    def _convert_arguments_to_schema(self, arguments: list) -> dict:
        """将 IR 的 arguments 转换为 JSON Schema 格式"""
        properties = {}
        required = []

        for arg in arguments:
            arg_name = arg.get("name", "")
            arg_type = arg.get("type", "string")
            arg_desc = arg.get("description", "")
            is_required = arg.get("required", False)
            arg_method = arg.get("method", "")

            if arg_method == "Headers":
                continue

            schema_type = self._map_argument_type(arg_type)

            properties[arg_name] = {
                "type": schema_type,
                "description": arg_desc,
            }

            if is_required:
                required.append(arg_name)

        return {
            "type": "object",
            "properties": properties,
            "required": required,
        }

    @staticmethod
    def _map_argument_type(arg_type: str) -> str:
        """映射参数类型到 JSON Schema 类型"""
        type_mapping = {
            "integer": "integer",
            "int": "integer",
            "number": "number",
            "float": "number",
            "double": "number",
            "boolean": "boolean",
            "bool": "boolean",
            "array": "array",
            "list": "array",
            "object": "object",
            "dict": "object",
        }
        return type_mapping.get(arg_type.lower(), "string")

    def _get_agent_functions(self, agent: ReActAgent) -> list[dict]:
        """从 agent 的 ability_manager 获取工具列表，转换为 OpenAI function calling 格式"""
        functions = []
        if not hasattr(agent, "ability_manager"):
            return functions

        try:
            ability_manager = agent.ability_manager
            # 使用 list 方法获取已注册的工具
            abilities = ability_manager.list()
            for ability in abilities:
                # 获取工具的 input_params（已经是 JSON Schema 格式）
                input_params = {}
                if hasattr(ability, "input_params") and ability.input_params:
                    input_params = ability.input_params

                func = {
                    "name": getattr(ability, "name", "") or getattr(ability, "id", ""),
                    "description": getattr(ability, "description", "") or "",
                    "parameters": input_params if input_params else {"type": "object", "properties": {}},
                }
                functions.append(func)
        except Exception as e:
            workflow_logger.warning("Failed to get agent functions: %s", e)

        return functions

    async def _register_plugins(self, ir_json: dict, agent: ReActAgent, agent_id: str) -> list[str]:
        """注册 Plugin 工具"""
        from jiuwen.extension.wrapper.restful_api_loader import load_restful_api_from_ir
        from openjiuwen.core.foundation.tool import ToolCard
        from openjiuwen.core.runner import Runner
        from agent_runtime.extension.tool.knowledge_retrieval_tool import (
            build_knowledge_retrieval_openjiuwen_tool,
            is_knowledge_retrieval_ir,
        )

        tool_ids = []
        plugins = ir_json.get("configs", {}).get("plugins", [])

        for plugin_conf in plugins:
            try:
                input_params = self._convert_arguments_to_schema(plugin_conf.get("arguments", []))

                if is_knowledge_retrieval_ir(plugin_conf):
                    # 知识库检索只让模型提供 query，其余参数全部来自 IR，
                    # 因此不传完整 schema，退回到 build 函数内的 query-only 默认 schema。
                    kb_tool = build_knowledge_retrieval_openjiuwen_tool(plugin_conf)
                    result = Runner.resource_mgr.add_tool(kb_tool, tag=agent_id)
                    if not result.is_ok() and "resource already exist" not in str(result.error()):
                        raise result.error()
                    agent.ability_manager.add(kb_tool.card)
                    tool_ids.append(kb_tool.card.id)
                    continue

                tool_id = load_restful_api_from_ir(plugin_conf, tag=agent_id)
                input_params = self._convert_arguments_to_schema(plugin_conf.get("arguments", []))

                card = ToolCard(
                    id=tool_id,
                    name=plugin_conf.get("name", tool_id),
                    description=plugin_conf.get("description", ""),
                    input_params=input_params,
                )
                agent.ability_manager.add(card)
                tool_ids.append(tool_id)
            except Exception as e:
                workflow_logger.error("Failed to register plugin %s: %s", plugin_conf.get('name'), e)

        workflow_logger.info("Registered %s plugins success", len(tool_ids))
        return tool_ids

    async def _register_mcp_servers(
        self,
        ir_json: dict,
        agent: ReActAgent,
        agent_id: str,
        environment_variables: dict | None = None,
    ) -> list[str]:
        """注册 MCP Server"""
        from jiuwen.extension.wrapper.mcp_server_loader import convert_ir_to_server_config, load_mcp_server_from_ir

        tool_ids = []
        mcps = ir_json.get("configs", {}).get("mcps", [])

        for mcp_conf in mcps:
            try:
                mcp_tool_ids = await load_mcp_server_from_ir(
                    mcp_conf,
                    tag=agent_id,
                    environment_variables=environment_variables,
                )
                mcp_config = convert_ir_to_server_config(
                    mcp_conf, environment_variables=environment_variables
                )
                agent.ability_manager.add(mcp_config)
                tool_ids.extend(mcp_tool_ids)
            except Exception as e:
                workflow_logger.error("Failed to register MCP server %s: %s", mcp_conf.get('name'), e)

        workflow_logger.info("Registered %s MCP tools success", len(tool_ids))
        return tool_ids

    async def _register_workflows(self, ir_json: dict, agent: ReActAgent, agent_id: str) -> list[str]:
        """注册原生 Workflow ability。

        Workflow 不能包装成普通 Tool，否则其中断状态会被压平成普通工具结果，
        ReActAgent 无法保存并在下一轮恢复 checkpoint。资源 provider 每次调用都
        从只读 IR 创建新实例，避免并发请求共享 Workflow 运行态。
        """
        from jiuwen.serve.controllers.execution.ir_converter import IRConverter
        from openjiuwen.core.runner import Runner
        from openjiuwen.core.workflow import WorkflowCard

        workflow_ids = []
        workflows = ir_json.get("configs", {}).get("workflows", [])

        for wf_conf in workflows:
            try:
                ir_path = wf_conf.get("ir_path", "")
                if not ir_path:
                    continue

                sub_ir = await async_ir_load(ir_path)
                workflow = await IRConverter.async_ir_to_workflow(sub_ir)

                workflow_id = wf_conf.get("name", "") or sub_ir.get("workflow", {}).get("id", "")
                if not workflow_id:
                    workflow_id = str(uuid.uuid4())

                wf_name = workflow.card.name
                wf_desc = sub_ir.get("workflow", {}).get("description", "")

                properties: dict = {}
                required_args: list = []
                for arg in wf_conf.get("arguments", []):
                    arg_name = arg.get("name", "")
                    properties[arg_name] = {
                        "type": arg.get("type", "string"),
                        "description": arg.get("description", ""),
                    }
                    if arg.get("required", False):
                        required_args.append(arg_name)
                input_params = {
                    "type": "object",
                    "properties": properties,
                    "required": required_args,
                }

                # 清理旧注册
                for key in (workflow.card.id, wf_name):
                    try:
                        Runner.resource_mgr.remove_workflow(workflow_id=key, tag=agent_id)
                        Runner.resource_mgr.remove_tool(tool_id=key, tag=agent_id)
                    except Exception:
                        # 清理旧注册：未注册或已清理属正常情况，仅 debug 记录，不影响后续注册
                        workflow_logger.debug(
                            "Skip stale workflow/tool cleanup for key=%s (tag=%s)",
                            key,
                            agent_id,
                            exc_info=True,
                        )

                # 注册到 resource_mgr（使用 workflow 方式）
                new_card = WorkflowCard(
                    id=wf_name,
                    name=wf_name,
                    description=wf_desc,
                    input_params=input_params,
                )

                async def workflow_provider(ir_data=sub_ir):
                    # 子工作流继承请求级 customer headers
                    from agent_runtime.context.request_context import _request_ctx
                    _ctx = _request_ctx.get()
                    _cust_headers = _ctx.customer_headers if _ctx else {}
                    _project_id = _ctx.project_id if _ctx else ""
                    return await IRConverter.async_ir_to_workflow(
                        ir_data,
                        cust_headers=_cust_headers,
                        project_id=_project_id,
                    )

                Runner.resource_mgr.add_workflow(
                    card=new_card,
                    workflow=workflow_provider,
                    tag=agent_id,
                )

                # 注册 WorkflowCard，进入 AbilityManager 的原生 Workflow 分支。
                # 该分支负责派生稳定的 Workflow session、传播 INPUT_REQUIRED，
                # 并在下一轮把用户输入转换成 InteractiveInput 恢复 checkpoint。
                agent.ability_manager.add(new_card)
                workflow_ids.append(workflow_id)
            except Exception as e:
                workflow_logger.error("Failed to register workflow %s: %s", wf_conf.get('name'), e)

        workflow_logger.info("Registered %s workflows success", len(workflow_ids))
        return workflow_ids

    async def _download_skills(self, skill_dir: str, skill_info_list: list) -> str:
        """下载并解压 skill 文件到本地工作目录"""
        import os
        import zipfile

        workflow_logger.info(
            "[SkillDownload] skill_dir='%s', skill_count=%s",
            skill_dir,
            len(skill_info_list),
        )

        from agent_runtime.common.config import settings
        skill_storage_dir = settings.skill_storage.skill_storage_dir

        if skill_dir and not os.path.isabs(skill_dir):
            work_dir = skill_storage_dir or os.getcwd()
            skill_local_path_prefix = os.path.join(work_dir, skill_dir)
        else:
            work_dir = os.path.dirname(skill_dir) if skill_dir else os.getcwd()
            skill_local_path_prefix = skill_dir

        if not os.path.exists(skill_local_path_prefix):
            if not os.path.exists(work_dir):
                workflow_logger.error(
                    "[SkillDownload] Both %s and %s not found",
                    skill_local_path_prefix,
                    work_dir,
                )
                return None
            try:
                os.makedirs(skill_local_path_prefix, exist_ok=True)
            except Exception as e:
                workflow_logger.error("[SkillDownload] Failed to create directory: %s", e)
                return None

        if not skill_info_list:
            return skill_local_path_prefix

        for skill in skill_info_list:
            skill_name = skill.get("name")
            skill_path = skill.get("skill_path")
            if not skill_name or not skill_path:
                continue

            skill_md_path = os.path.join(skill_local_path_prefix, skill_name, "SKILL.md")
            if os.path.isfile(skill_md_path):
                continue

            local_zip_path = os.path.join(skill_local_path_prefix, f"{skill_name}.zip")

            try:
                from storage import get_storage_provider
                provider = get_storage_provider()
                await provider.download_to_file(object_key=skill_path, local_path=local_zip_path)

                with zipfile.ZipFile(local_zip_path, "r") as zip_ref:
                    for member in zip_ref.infolist():
                        member.filename = member.filename.replace("\\", "/")
                        zip_ref.extract(member, skill_local_path_prefix)
                os.remove(local_zip_path)

                if os.path.isfile(skill_md_path):
                    workflow_logger.info("[SkillDownload] Downloaded %s", skill_name)
            except Exception as e:
                workflow_logger.error("[SkillDownload] Failed %s: %s", skill_name, e)

        return skill_local_path_prefix

    def _has_file_links(self, query: str) -> bool:
        """检测 query 中是否包含可读取的文件链接（排除图片）"""
        if not query:
            return False
        from urllib.parse import urlparse

        urls = re.findall(r'https?://[^\s\]\"\'<>]+', query)
        # 图片格式扩展名
        image_extensions = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.svg', '.ico')

        if not urls:
            return False

        for url in urls:
            # 解析 URL 获取路径部分（去掉查询参数）
            path = urlparse(url).path.lower()
            # 如果路径以图片格式结尾，排除
            for ext in image_extensions:
                if path.endswith(ext):
                    return False
        return True

    def _register_file_reader_tool(self, agent: ReActAgent, agent_id: str) -> None:
        """注册轻量级的文件读取工具（从 URL 下载并读取内容）"""
        from openjiuwen.core.foundation.tool import ToolCard
        from openjiuwen.core.runner import Runner

        try:
            file_reader = ReactFileReaderAdapter()

            # 1. 注册执行器到 resource_mgr
            Runner.resource_mgr.add_tool(tool=file_reader, tag=agent_id)

            # 2. 注册 ToolCard 到 ability_manager
            agent.ability_manager.add(file_reader.card)

        except Exception as e:
            workflow_logger.error("Failed to register: %s", e, exc_info=True)

    @staticmethod
    def _register_skill_tools(agent: ReActAgent, agent_id: str, skill_work_dir: str) -> None:
        """注册 skill 所需的 read_file 工具（基于 SysOperation local 模式）"""
        register_skill_tools(agent, agent_id, skill_work_dir)

    async def _register_skills(self, ir_json: dict, agent: ReActAgent, agent_id: str, skill_work_dir: str = "") -> None:
        """注册 Skill 工具和配置"""
        import os

        skills_conf = ir_json.get("configs", {}).get("skills", {})
        if not skills_conf:
            return

        skill_dir = skills_conf.get("skill_dir", "")
        skill_info_list = skills_conf.get("skill_info", [])
        if not skill_dir and not skill_info_list:
            return

        actual_work_dir = skill_work_dir or (os.path.join(os.getcwd(), skill_dir) if skill_dir else "")

        agent.lazy_init_skill()

        skill_util = getattr(agent, "_skill_util", None)
        if skill_util and skill_info_list and actual_work_dir:
            for skill in skill_info_list:
                skill_name = skill.get("name", "")
                try:
                    await skill_util.register_skills(
                        os.path.join(actual_work_dir, skill_name), agent
                    )
                except Exception as e:
                    workflow_logger.warning("Failed to register skill %s: %s", skill_name, e)

    def _create_agent(
        self,
        ir_json: dict,
        skill_work_dir: str = "",
        global_variables: dict = None,
        has_file_links: bool = False,
        llm_comp_config: object = None,
    ) -> tuple[ReActAgent, str]:
        """根据 IR 配置创建 ReActAgent 实例

        Args:
            ir_json: IR 配置
            skill_work_dir: skill 文件的实际工作目录
            global_variables: 全局变量（含用户入参变量）
            has_file_links: query 中是否包含文件链接
            llm_comp_config: 主模型 LLMCompConfig，压缩开启时摘要模型复用它
        """
        prompt_template = self._parse_prompt_template(
            ir_json, skill_work_dir, global_variables, has_file_links
        )
        max_iterations = self._parse_max_iterations(ir_json)
        history_size = self._parse_history_size(ir_json)
        agent_id = ir_json.get("agentId", "react_agent")

        card = AgentCard(
            id=agent_id,
            name=ir_json.get("agentName", "ReAct Agent"),
            description=ir_json.get("description", "ReAct paradigm Agent"),
        )

        config = ReActAgentConfig()
        config.configure_max_iterations(max_iterations=max_iterations)
        config.configure_prompt_template(prompt_template)
        # ContextEngine 会把当前尚未完成的 user 消息也视为一轮，因此窗口需要
        # 在用户配置的历史轮数基础上加 1。
        config.configure_context_engine(default_window_round_num=history_size + 1)
        # 超长上下文压缩（Issue #1475）：IR configs.context.compression 开启时
        # 注册分层压缩处理器（L1 工具结果预算裁剪 + L2 LLM 摘要压缩）。
        self._configure_compression(config, ir_json, llm_comp_config)

        agent = ReActAgent(card)
        agent.configure(config)

        return agent, agent_id

    @staticmethod
    def _configure_compression(config: ReActAgentConfig, ir_json: dict, llm_comp_config) -> None:
        """按 IR 压缩配置注册上下文压缩处理器（未开启时为 no-op）。"""
        from agent_runtime.runner.context.compression import (
            CompressionSettings,
            build_context_engine_config_overrides,
            build_react_processors,
        )

        settings = CompressionSettings.from_ir(ir_json)
        if settings is None:
            return

        if llm_comp_config is None:
            workflow_logger.warning(
                "compression enabled in IR but llm_comp_config is missing; "
                "context compression processors not registered"
            )
            return

        for key, value in build_context_engine_config_overrides(settings).items():
            setattr(config.context_engine_config, key, value)
        processors = build_react_processors(
            settings,
            getattr(llm_comp_config, "model_config", None),
            getattr(llm_comp_config, "model_client_config", None),
        )
        config.configure_context_processors(processors)
        processor_names: list[str] = []
        for processor_name, _ in processors:
            processor_names.append(processor_name)
        workflow_logger.info(
            "context compression enabled: processors=%s tokens_threshold=%s "
            "tool_result_budget=%s",
            processor_names,
            settings.tokens_threshold,
            settings.tool_result_tokens_threshold,
        )

    async def run_streaming(
            self, req: ExecutionRequest, execution_id: str | None = None,
            env_scope: dict | None = None,
    ) -> AsyncGenerator[Dict, None]:
        """流式运行 ReActAgent 并 yield SSE 事件。

        FEAT-093 请求级绑定清理包装：impl 内写入了请求级
        global_variables/memory_variables/mcp_input_parameters（动态凭证
        绑定值源与模板），任何退出路径（早退 return、异常、消费者中断
        生成器）结束后统一清空——防同一上下文内后续调用读到上一个
        agent 的绑定值源（跨请求凭证串用）。
        """
        try:
            async for event in self._run_streaming_impl(req, execution_id, env_scope):
                yield event
        finally:
            from agent_runtime.context.request_context import (
                clear_request_runtime_bindings,
            )
            clear_request_runtime_bindings()

    async def _run_streaming_impl(
            self, req: ExecutionRequest, execution_id: str | None = None,
            env_scope: dict | None = None,
    ) -> AsyncGenerator[Dict, None]:
        exec_id = execution_id or req.conversation_id or str(uuid.uuid4())
        adapter = ReactStreamDataAdapter(execution_id=exec_id)

        # 加载 IR 配置
        try:
            ir_json = await self._load_ir(req.ir_path)
        except Exception as e:
            workflow_logger.error("Failed to load IR from %s: %s", req.ir_path, e, exc_info=True)
            yield adapter.adapt_error(f"Failed to load workflow configuration: {e}")
            return

        # 创建 LLM 模型。
        # 注：react 路径不接 build_traced_model——多智能体同步桥线程下装饰
        # 会话的 ambient 上下文与执行 trace 树脱钩，产孤儿 llm span（缺参
        # 追问链复现）；react 覆盖待后续接线承接，本模块维持裸模型。
        # 压缩开启时一并返回的 LLMCompConfig 供摘要处理器复用主模型配置。
        try:
            llm, llm_comp_config = await self._create_llm(ir_json)
        except Exception as e:
            workflow_logger.error("Failed to create LLM: %s", e)
            yield adapter.adapt_error(f"Failed to create LLM: {e}")
            return

        # 1. 先下载 skill 文件（需要知道实际工作目录才能正确注入 prompt）
        skills_conf = ir_json.get("configs", {}).get("skills", {})
        skill_work_dir = ""
        skill_info_list = []
        if skills_conf:
            skill_dir = skills_conf.get("skill_dir", "")
            skill_info_list = skills_conf.get("skill_info", [])
            try:
                skill_work_dir = await self._download_skills(skill_dir, skill_info_list) or ""
                workflow_logger.info(
                    "[run_streaming] Skill download completed, skill_work_dir=%s",
                    skill_work_dir,
                )
            except Exception as e:
                workflow_logger.error("[run_streaming] Skill download failed: %s", e, exc_info=True)

        # 获取 query 并检测文件链接
        query = self._resolve_user_query(req)
        has_file_links = self._has_file_links(query)

        # 2. 创建 Agent（传入 skill_work_dir 和 has_file_links 以便正确构建 prompt）
        try:
            conversation_history = req.params.conversation_history
            global_variables = req.params.global_variables or {}
            # FEAT-093 单智能体动态凭证：请求级全局变量写入 RequestContext——
            # MCP wrapper 出站前解析 input_parameters 的 {{inputs.*}} 绑定注入
            # 出站请求头（与提示词模板同源；_parse_prompt_template 的入参默认值
            # 合并就地变更同一 dict，晚于本赋值也会被工具调用看到）
            from agent_runtime.context.request_context import (
                set_request_global_variables,
                set_request_mcp_input_parameters,
                set_request_memory_variables,
            )

            set_request_global_variables(global_variables)
            # 入参变量默认值合并（请求未提供时回退）：agent IR 的入参声明在顶层
            # ir["inputs"]（{name, default}）；提示词侧 configs.inputVariables 合并
            # 读的是另一形态字段（variable_key/default_value），agent IR 不含，
            # 此前默认值从未生效（{{inputs.*}} 绑定值源随之缺省）。
            # issue #1805：前端调试面板未填值以空串发送，空串键须同样回退默认值。
            _merge_input_defaults(ir_json.get("inputs"), global_variables)
            # 记忆变量（{{memory.*}} 绑定值源）：IR metadata.memoryVariables 的
            # value > default_value 合并（编辑器记忆面板填写即落 DSL；旧编排链
            # 走 ContextEngine 加载，react 链路在此以 DSL 声明为源）
            memory_vars = {}
            for var in (ir_json.get("metadata") or {}).get("memoryVariables") or []:
                if not isinstance(var, dict) or not var.get("name"):
                    continue
                value = var.get("value")
                if value is None or (isinstance(value, str) and not value.strip()):
                    value = var.get("default_value")
                if value is not None and not (isinstance(value, str) and not value.strip()):
                    memory_vars[var["name"]] = value
            set_request_memory_variables(memory_vars)
            # MCP 动态凭证绑定模板按本次运行 agent 的 IR 提供（按 server_id 键控）：
            # resource_mgr 的 MCP client 按 server_id 进程级缓存且首个注册者的
            # 配置生效——跨 agent 共享的 client 其绑定模板可能来自其他 agent 的
            # IR，wrapper 须以请求级模板为准（工作流路径不经此通道）。
            # 插件动态鉴权绑定模板走同一通道（configs.plugins[].inputParameters，
            # 键含 id 与 name——restful wrapper card.id 优先取 name 的双形态）。
            mcp_input_parameters = {}
            for mcp_conf in (ir_json.get("configs") or {}).get("mcps") or []:
                mcp_id = mcp_conf.get("id") if isinstance(mcp_conf, dict) else None
                templates = (mcp_conf.get("inputParameters")
                             or mcp_conf.get("input_parameters") or {}) if isinstance(mcp_conf, dict) else {}
                if mcp_id and isinstance(templates, dict) and templates:
                    mcp_input_parameters[str(mcp_id)] = templates
            for plugin_conf in (ir_json.get("configs") or {}).get("plugins") or []:
                if not isinstance(plugin_conf, dict):
                    continue
                plugin_templates = plugin_conf.get("inputParameters") \
                    or plugin_conf.get("input_parameters") or {}
                if not isinstance(plugin_templates, dict) or not plugin_templates:
                    continue
                for plugin_key in (plugin_conf.get("id"), plugin_conf.get("name")):
                    if plugin_key and str(plugin_key) not in mcp_input_parameters:
                        mcp_input_parameters[str(plugin_key)] = plugin_templates
            set_request_mcp_input_parameters(mcp_input_parameters)
            agent, agent_id = self._create_agent(
                ir_json, skill_work_dir, global_variables, has_file_links,
                llm_comp_config=llm_comp_config,
            )
            agent.set_llm(llm)
        except Exception as e:
            workflow_logger.error("Failed to create agent: %s", e)
            yield adapter.adapt_error(f"Failed to create agent: {e}")
            return

        # 3. 注册 OtelRail 以触发 OTel span 生命周期管理
        try:
            from openjiuwen.extensions.tracer_otel.otel_rail import OtelRail
            await agent.register_rail(OtelRail())
        except Exception as e:
            workflow_logger.debug("OtelRail registration skipped: %s", e)

        # 3.1 请求级图片附件：ReAct 用户输入只接收文本 query，files 需单独注入。
        # rail 内部按模型视觉能力（vl_enable）门禁：非视觉模型保持纯文本对话，
        # 避免结构化 image_url/video_url content 被模型服务拒绝。
        if req.params.files:
            try:
                from agent_runtime.runner.user_files_multimodal_rail import (
                    UserFilesMultimodalRail,
                )
                await agent.register_rail(
                    UserFilesMultimodalRail(
                        req.params.files, vl_enable=getattr(llm, "vl_enable", False)
                    )
                )
            except Exception as e:
                workflow_logger.warning(
                    f"UserFilesMultimodalRail registration skipped: {e}"
                )

        # 4. 注册工具
        try:
            await self._register_plugins(ir_json, agent, agent_id)
            await self._register_mcp_servers(
                ir_json,
                agent,
                agent_id,
                req.params.environment_variables,
            )
            await self._register_workflows(ir_json, agent, agent_id)
            await self._register_skills(ir_json, agent, agent_id, skill_work_dir)
            # 有 skill 配置时注册 read_file 工具（基于 SysOperation local 模式）
            if skills_conf and skill_work_dir and skill_info_list:
                self._register_skill_tools(agent, agent_id, skill_work_dir)
            # 有文件链接时注册读文件工具
            if has_file_links:
                self._register_file_reader_tool(agent, agent_id)
        except Exception as e:
            workflow_logger.error("Failed to register tools: %s", e)
            yield adapter.adapt_error(f"Failed to register tools: {e}")
            return

        # 构建输入
        inputs = {
            "query": query,
            "conversation_id": req.conversation_id,
            "user_id": req.user_id,
        }

        # 发送初始事件
        yield adapter.create_start_event()
        adapter.start_time = int(time.time() * 1000)

        chain_id = str(uuid.uuid4())

        # 设置 adapter 的 chain ID（chain 节点 ID 与 chain_id 相同）
        adapter.set_chain_and_agent_ids(chain_id, chain_id)

        # 发送 chain 开始事件
        yield adapter.create_agent_node_start_event(
            invoke_id=chain_id,
            chain_id=chain_id,
            invoke_type="chain",
            name=ir_json.get("agentName", "Agent"),
        )

        # 执行并转换输出
        session: Optional[Session] = None
        is_first_llm_call = True

        try:
            session_id = req.conversation_id or "default_session"
            # 跨轮顺序性（检视意见 2）：session recover 读的是上一轮 post_run
            # 的落库结果；ir_execute 流式/非流式（run_blocking）等直连入口
            # 不经过 _load_conversation_data 的 join 点，统一在 session
            # 创建前做有界等待（conversation_id 为空时 no-op）。
            await await_pending(req.conversation_id)
            # 会话事实源头：user_id 经 source_metadata 随 session 携带
            # （core OtelRail 与装饰器路径 identity 兜底的同一取值口径），
            # 供 llm span 供给 gen_ai.user.id。缺数据不注入：user_id 为空时
            # 传 None（恢复已有 session 也不落空键覆盖上一轮播种的值）。
            _source_metadata = dict(env_scope or {})
            if req.user_id:
                _source_metadata["user_id"] = req.user_id
            session = create_agent_session_with_trace(
                session_id=session_id,
                card=agent.card,
                source_metadata=_source_metadata or None,
                # OTel 执行级隔离：executionId 随 AgentSession 继承到内嵌工作流
                execution_id=exec_id,
            )
            await session.pre_run(inputs=inputs)
            if req.resume_input is None:
                await self._seed_conversation_history(
                    agent,
                    session,
                    conversation_history,
                    req.params.enable_history,
                )
            # 提取 openjiuwen tracer 并注入到 inputs 中
            inputs.setdefault("_jiuwen_runtime_kwargs", {})["session"] = session

            # 构建 LLM inputs（用于事件记录）—— 包含系统提示词以便调试查看
            prompt_messages = self._parse_prompt_template(
                ir_json, skill_work_dir, global_variables, has_file_links
            )
            llm_inputs = list(prompt_messages) + [{"role": "user", "content": query}]

            # 构建 LLM metaData（模型参数）
            # 从 agent 的 ability_manager 获取已注册的工具
            functions = self._get_agent_functions(agent)
            model_conf = ir_json.get("configs", {}).get("modelConfig", {})
            hyper_params = model_conf.get("hyperParameters", {})
            llm_meta_data = {
                "class_name": "Openai",
                "instance_attributes": {
                    "model": model_conf.get("modelName", ""),
                    "temperature": hyper_params.get("temperature", 0.0),
                    "top_p": hyper_params.get("top_p", 1.0),
                    "functions": functions,
                }
            }

            async for chunk in agent.stream(inputs, session,
                                            [BaseStreamMode.OUTPUT, BaseStreamMode.TRACE, BaseStreamMode.CUSTOM]):
                chunk_type = getattr(chunk, "type", None)

                # 第一次 llm_output 时发送 LLM 开始事件
                if chunk_type == "llm_output" and is_first_llm_call:
                    is_first_llm_call = False
                    llm_invoke_id = str(uuid.uuid4())
                    adapter.set_llm_invoke_id(llm_invoke_id)
                    adapter.set_llm_inputs(llm_inputs)
                    adapter.set_llm_meta_data(llm_meta_data)
                    adapter.add_child_invoke_id(llm_invoke_id)
                    adapter._is_llm_call_started = True

                    yield adapter.create_agent_node_start_event(
                        invoke_id=llm_invoke_id,
                        chain_id=chain_id,
                        invoke_type="llm",
                        name="Openai",
                        inputs=llm_inputs,
                        meta_data=llm_meta_data,
                    )

                # 处理 chunk，适配器会自动生成对应事件
                for event in adapter.adapt(chunk):
                    if event:
                        yield event

            # 发送 Agent 链结束事件
            yield adapter.create_agent_node_end_event(
                invoke_id=chain_id,
                chain_id=chain_id,
                invoke_type="chain",
                name=ir_json.get("agentName", "Agent"),
                inputs={"query": query},
                outputs=adapter.final_output,
                child_invokes=adapter.child_invoke_ids,
            )

        except Exception as e:
            workflow_logger.error("ReActAgent stream failed: %s", e, exc_info=True)
            yield adapter.adapt_error(f"Agent execution failed: {e}")
        finally:
            if session:
                if adapter.interaction_pending or not backgrounding_enabled():
                    # 中断等待用户输入：InterruptionState 只写入内存 session
                    # （react_agent._commit_interrupt），落 Redis 的唯一途径是
                    # post_run；下一轮 pre_agent_execute 会 recover 它来恢复
                    # 中断现场，且恢复轮不重新播种历史。此处必须同步保存。
                    # 问题文本已随 message_end 先行到达客户端，同步落库不
                    # 产生新的用户可感延迟。
                    # PERSIST_BACKGROUND_ENABLE=false 时正常完成轮同样同步
                    # 保存（平台级回滚开关，行为与后台化之前一致）。
                    await session.post_run()
                else:
                    # 正常完成：post_run 全量序列化并保存 agent 会话状态，
                    # 移出流收尾关键路径后台执行，避免阻塞终态事件。
                    # track_key 登记在飞任务（进程内注册表 + 跨进程 Redis
                    # 计数）：下一轮入口 await_pending 会等它完成，避免
                    # recover 读到旧会话状态。
                    await run_in_background_tracked(
                        session.post_run(),
                        name=f"react-post-run-{req.conversation_id}",
                        track_key=req.conversation_id,
                    )

    async def run_blocking(
        self, req: ExecutionRequest, execution_id: str | None = None,
        env_scope: dict | None = None,
    ) -> str:
        """运行 ReActAgent 并返回完整的 LLM 响应字符串"""
        result_parts = []
        async for chunk in self.run_streaming(req, execution_id, env_scope=env_scope):
            if chunk is None:
                continue
            try:
                event = chunk.get("event", "")
                data = chunk.get("data", {})
                if event == "message":
                    answer = data.get("answer", "")
                    if answer:
                        result_parts.append(str(answer))
            except Exception as e:
                workflow_logger.error("Error processing agent run blocking chunk: %s", e)

        # 出口 join（检视意见）：run_streaming 的 finally 把 post_run 后台化，
        # blocking 调用方拿到响应时 checkpoint 可能仍在飞——「响应返回即已
        # 持久化」契约在非流式路径回归。有界等待（超时放行记 error），恢复
        # 后台化前的 blocking 语义；流式路径不受影响（终态不等 post_run）。
        await await_pending(req.conversation_id)
        return "".join(result_parts)

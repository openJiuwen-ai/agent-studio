# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""
新版 Streamable HTTP Client

设计要点：
- __client_name__ = "streamable_http_new" 用于自动注册
- 每次调用新建 client/session（参考 mcpapi.py）
- 通过 headers 参数传入认证信息
- 支持 mcp_choose_tools 参数过滤工具列表
"""

import copy
import os
import re
from builtins import ExceptionGroup
from typing import Any, List, Optional
from urllib.parse import urlencode

from agent_runtime.context.request_context import (
    get_request_global_variables,
    get_request_mcp_input_parameters,
    get_request_memory_variables,
    strip_correlation_headers,
)
from jiuwen.extension.wrapper.outbound_header_guard import (
    is_valid_outbound_header_name,
    is_valid_outbound_header_value,
    overwrite_headers_case_insensitive,
)
from jiuwen.common.configs.env_constants import PLUGIN_SSL_API_CERT_KEY
from jiuwen.extension.wrapper.mcp_tool_wrapper import JIUWEN_RUNTIME_KWARGS
from jiuwen.orchestration.flow.mcp_timeout import parse_mcp_time_out_seconds
from jiuwen.orchestration.flow.string_utils import is_boolean_string, string_to_bool
from jiuwen.plugin.common import exception
from jiuwen.plugin.models.api_utils import ApiUtils
from jiuwen.plugin.models.request_params import RequestParamsCreator, RequestParams
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from openjiuwen.core.common.logging import logger
from openjiuwen.core.foundation.tool.mcp.base import (
    McpServerConfig,
    NO_TIMEOUT,
    McpToolCard,
)
from openjiuwen.core.foundation.tool.mcp.client.mcp_client import McpClient

mcp_time_out_seconds = parse_mcp_time_out_seconds()


def flatten_exception_group(eg: ExceptionGroup | BaseException) -> list[BaseException]:
    """将所有嵌套异常展开为平面列表"""
    if not isinstance(eg, ExceptionGroup):
        return [eg]
    result = []
    for exc in eg.exceptions:
        if isinstance(exc, ExceptionGroup):
            result.extend(flatten_exception_group(exc))
        else:
            result.append(exc)
    return result


def exception_group_to_str_simple(eg: ExceptionGroup) -> str:
    """将所有异常转为字符串列表并合并"""
    return "\n".join(
        f"{type(e).__name__}: {str(e)}" for e in flatten_exception_group(eg)
    )


def _normalize_choose_tools(value):
    """归一化 mcp_choose_tools：None 保持放行，序列转为 frozenset，
    字符串/其他非法形态按空集处理（防子串匹配绕过白名单）。"""
    if value is None:
        return None
    if isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(value)
    logger.error(
        "invalid mcp_choose_tools type %s, treat as empty (reject all tools)",
        type(value).__name__,
    )
    return frozenset()


class StreamableHttpClientNew(McpClient):
    """
    新版 Streamable HTTP Client

    设计要点：
    - __client_name__ = "streamable_http_new" 用于自动注册到 ClientRegistry
    - 每次调用新建 client/session（参考 mcpapi.py 模式）
    - 通过 headers 参数传入认证信息
    - 支持 mcp_choose_tools 参数过滤工具列表
    """

    __client_name__ = "streamable_http_new"

    def __init__(self, config: McpServerConfig):
        super().__init__(config)
        self._config = config
        self._server_path = config.server_path
        self._name = config.server_name

        self._plugin_dependency = config.params.get("plugin_dependency", {})
        self._tool_params = config.params.get("tool_params", [])
        self._mcp_choose_tools = _normalize_choose_tools(
            config.params.get("mcp_choose_tools")
        )
        self._auth = config.params.get("auth", {})
        self._input_parameters = config.params.get("input_parameters", {})

        self._auth_headers = dict(config.auth_headers or {})
        self._auth_query_params = dict(config.auth_query_params or {})

        cert = os.environ.get(PLUGIN_SSL_API_CERT_KEY)
        if cert and is_boolean_string(cert):
            cert = string_to_bool(cert)
        if cert is None:
            cert = True
        self._cert = cert

    async def connect(
        self, *, retry_times: int = 1, timeout: float = NO_TIMEOUT
    ) -> bool:
        """
        连接方法（保持接口兼容，实际每次调用都新建 session）

        注意：此方法仅用于 list_tools 获取工具列表，
        实际 call_tool 每次都会新建 client/session
        """
        return True

    async def disconnect(self, *, timeout: float = NO_TIMEOUT) -> bool:
        """断开连接（保持接口兼容）"""
        return True

    def _get_auth_scope(self) -> str:
        """IR auth 的 scope（大小写归一；auth 缺失或无 scope 返回空串）。"""
        auth = self._auth
        if isinstance(auth, dict):
            return str(auth.get("scope") or "").strip().upper()
        return ""

    def _dynamic_auth_headers(self, kwargs) -> Optional[dict]:
        """scope 允许且 kwargs.dynamic_auth_headers（FlowMcp 独立通道下传的
        method=Headers 参数值）为 dict 时返回合法子集，否则 None。

        仅 auth 无 scope 或 scope=DYNAMIC 时放行；通道内容严格限于已声明
        method=Headers 的参数值（session 级凭据走 runtime_auth，由
        _add_auth_params 的 USER 映射消费，不经本通道）。
        头名+头值双校验（RFC 7230 token + 逐跳敏感头 + 保留关联头 +
        Latin-1 无控制字符），保护空 scope 服务的存量 Header 参数绕过
        及上游校验被绕过后的注入/走私面（与 Java 侧名单同构）。
        """
        if self._get_auth_scope() not in ("", "DYNAMIC"):
            return None
        headers = kwargs.get("dynamic_auth_headers")
        if not isinstance(headers, dict) or not headers:
            return None
        # G.EXP.04：三条件过滤不放推导式，显式循环表达
        resolved = {}
        for k, v in headers.items():
            if not isinstance(k, str):
                continue
            if not is_valid_outbound_header_name(k) or not is_valid_outbound_header_value(v):
                continue
            resolved[k] = v
        return resolved or None

    def _resolve_dynamic_credential_headers(self) -> dict:
        """FEAT-093 单智能体（react）链路：绑定模板解析为出站头。

        值源先行：{{inputs.*}}→global_variables、{{memory.*}}→memory_variables
        均为 react 执行器写入（工作流链路不写，互不重叠）——sources 非空
        ⟹ react 链路，模板只认请求级映射（get_request_mcp_input_parameters，
        react 执行器按本次运行 agent 的 IR 提供，按 server_id 键控）：
        resource_mgr 的 MCP client 按 server_id 进程级缓存且首个注册者的
        配置生效，跨 agent 共享的 client 其绑定模板可能来自别的 agent 的
        IR——本 server 无条目即无模板，不回退 client 自身 input_parameters
        （跨 agent 凭证污染面）。sources 空（工作流链路或无值可解析）时
        整体跳过；工作流链路的模板消费走 FlowMcp 每节点自有 config。

        仅 auth 无 scope 或 scope=DYNAMIC 时放行（与 kwargs 独立通道同门控）；
        头已存在（server_config 头/已映射鉴权头）不覆盖——同名替换属
        _replace_mcp_headers_extra 的既有职责；名+值双校验
        （outbound_header_guard），非法条目打 WARNING（带参数名）后跳过。
        """
        if self._get_auth_scope() not in ("", "DYNAMIC"):
            return {}
        sources = {}
        global_variables = get_request_global_variables()
        if global_variables:
            sources["inputs"] = global_variables
        memory_variables = get_request_memory_variables()
        if memory_variables:
            sources["memory"] = memory_variables
        if not sources:
            return {}
        input_parameters = get_request_mcp_input_parameters().get(self._name)
        if not input_parameters:
            return {}
        resolved = {}
        for name, template in input_parameters.items():
            if not isinstance(name, str) or not isinstance(template, str):
                continue
            if not name or not template.startswith("{{") or not template.endswith("}}"):
                continue
            inner = template[2:-2].strip()
            matched = False
            for namespace, variables in sources.items():
                prefix = namespace + "."
                if inner.startswith(prefix) and len(inner) > len(prefix):
                    matched = True
                    value = variables
                    for key in inner[len(prefix):].split("."):
                        if isinstance(value, dict) and key in value:
                            value = value[key]
                        else:
                            value = None
                            break
                    if value is None or (isinstance(value, str) and not value.strip()):
                        continue
                    value_str = str(value)
                    if not is_valid_outbound_header_name(name) or not is_valid_outbound_header_value(value_str):
                        logger.warning(
                            "dynamic credential header '%s' rejected: invalid name or value "
                            "characters, server_name is %s", name, self._name,
                        )
                        continue
                    resolved[name] = value_str
                    break
            if not matched:
                continue
        return resolved

    def _prepare_request_params(self, inputs: dict = None, **kwargs) -> RequestParams:
        """
        准备请求参数

        包括：
        - 创建请求参数对象
        - 注入请求ID和执行ID
        - 执行自定义鉴权钩子
        """
        inputs = inputs or {}
        request_params_creator = RequestParamsCreator(
            api_name=kwargs.get("name", ""),
            api_headers=self._auth_headers,
            api_input_params=self._tool_params,
            api_url=self._server_path,
            api_auth=self._auth,
            api_error_handler=self._raise_error,
            ignore_default_not_exit=False,
            api_cert=self._cert,
            plugin_dependency=self._plugin_dependency,
        )
        inputs = inputs or {}
        request_params = request_params_creator.create(inputs, **kwargs)

        # FEAT-093 动态凭证：FlowMcp 把 method=Headers 参数值经独立通道
        # kwargs["dynamic_auth_headers"] 下传（与 session 级 runtime_auth 分离）。
        # 仅当 IR auth 无 scope 或 scope=DYNAMIC 时并入出站 headers：USER/SERVICE
        # 作用域下 _add_auth_params 已按 auth_keys 的 source→target 映射消费
        # session 级 runtime_auth，此处透传会外发未映射凭据并覆盖已映射头
        dynamic_headers = self._dynamic_auth_headers(kwargs)
        if dynamic_headers:
            overwrite_headers_case_insensitive(request_params.headers, dynamic_headers)

        self._replace_mcp_headers_extra(request_params, **kwargs)

        # FEAT-093 单智能体（react）链路：input_parameters 的 {{inputs.*}} 绑定
        # 注入出站头。强制覆盖（检视修复：LLM 同名参数覆盖）——IrAdapter 会把
        # 动态头名追加为 method=Headers 工具入参下发给 LLM，LLM 可能编造同名
        # 值经 RequestParamsCreator 先写入 headers；绑定值是权威配置，
        # 必须胜出（与插件链路 test_bound_value_overwrites_llm_given 同语义。
        # server_config 固定头与动态头允许同名（#1806 保存侧不再拒绝、参数面
        # 以动态条目替换固定条目），运行期由绑定值覆盖固定值；覆盖对象含
        # LLM 编造值与固定头值，大小写不敏感移除变体键）
        overwrite_headers_case_insensitive(
            request_params.headers, self._resolve_dynamic_credential_headers())

        self._execute_auth_hook(request_params, kwargs.get("name"))

        #  同构：MCP 出站剥 auth_keys 的 cust- 前缀 + captured 覆盖（auth_hook 后、出站前）
        from jiuwen.extension.wrapper.customer_header_inject import inject_customer_headers_to_mcp
        inject_customer_headers_to_mcp(request_params)

        # D-02/B07（SYNC-01 P3.4）：最终第三方发送边界——全部钩子后剥离平台保留
        # 关联 Header（含预置/钩子重引入的伪造值，大小写不敏感）；鉴权/客户 Header 保留。
        strip_correlation_headers(request_params.headers)

        return request_params

    def _build_mcp_url(self, request_params: RequestParams) -> str:
        """构建MCP请求URL"""
        tmp_url = copy.copy(request_params.ip_address_url)
        if request_params.query_params_in_inputs.items():
            if "?" in tmp_url:
                tmp_url = (
                    f"{tmp_url}&{urlencode(request_params.query_params_in_inputs)}"
                )
            else:
                tmp_url = (
                    f"{tmp_url}?{urlencode(request_params.query_params_in_inputs)}"
                )
        logger.info(f"MCP Request url {tmp_url}")
        return tmp_url

    def _execute_auth_hook(self, request_params: RequestParams, name: str):
        """执行认证钩子函数"""
        hook_function = self._plugin_dependency.get("hook_function", {}).get("mcp_auth")
        if not hook_function:
            return

        auth_provider = None
        try:
            auth_provider = ApiUtils.get_hook_func(hook_function)
        except Exception as e:
            logger.error(f"根据路径{hook_function}获取函数失败")
            logger.error(e)

        if not auth_provider:
            return

        try:
            auth_provider(
                self._auth,
                request_params.headers,
                request_params.query_params_in_inputs,
                name=name,
            )
        except Exception as e:
            logger.error(f"执行函数{hook_function}失败")
            logger.error(e)

    def _replace_mcp_headers_extra(self, request_params: RequestParams, **kwargs):
        """
        动态替换 headers 中的变量引用

        支持在 MCP 请求头中使用变量引用语法 {{inputs.xxx}}
        从 runtime_context 中获取全局变量进行替换

        Args:
            request_params: 请求参数对象
            **kwargs: 包含 runtime_context 的参数（通过 jiuwen_kwargs 传入）
        """
        headers = request_params.headers
        updates = {}

        input_parameters = self._input_parameters

        runtime_context = kwargs.get("runtime_context")
        if runtime_context and hasattr(runtime_context, "agent_workflow_context"):
            from jiuwen.controller.common.constants import WorkflowConstants

            agent_workflow_context = runtime_context.get("agent_workflow_context", {})
            req_params = agent_workflow_context.get(
                WorkflowConstants.WORKFLOW_REQ_PARAMS_KEY, {}
            )
            updates = req_params.get("global_variables", {})

        if not input_parameters:
            return

        for key, value in input_parameters.items():
            if not isinstance(value, str):
                continue
            if len(value) > 4 and value.startswith("{{") and value.endswith("}}"):
                inner = value[2:-2].strip()
                if inner.startswith("inputs.") and len(inner) > 7:
                    path_in_inputs = inner[7:]
                    actual_value = updates.get(path_in_inputs, "")
                    if (
                        actual_value is not None
                        and actual_value != ""
                        and key in headers
                    ):
                        headers[key] = actual_value

    async def list_tools(self, *, timeout: float = NO_TIMEOUT) -> List[Any]:
        """
        获取工具列表

        每次调用新建 client/session，执行完毕后自动释放
        """
        request_params = self._prepare_request_params(inputs={}, name=self._name)
        tmp_url = self._build_mcp_url(request_params)

        try:
            async with streamablehttp_client(
                tmp_url,
                headers=request_params.headers,
                sse_read_timeout=mcp_time_out_seconds,
                timeout=mcp_time_out_seconds,
            ) as (read_stream, write_stream, _):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    return self._process_tools_result(result)
        except ExceptionGroup as eg:
            eg_str = exception_group_to_str_simple(eg)
            logger.warning(f"get mcp tools list error, {eg_str}")
            return []
        except Exception:
            logger.warning("get mcp tools list error, please check mcp server.")
            return []

    def _process_tools_result(self, result) -> List[McpToolCard]:
        """处理工具列表结果，支持 mcp_choose_tools 过滤"""
        tools_list = []
        tools = result.tools if result else []

        if self._mcp_choose_tools is not None:
            tools = [t for t in tools if t.name in self._mcp_choose_tools]

        for tool in tools:
            input_schema = getattr(tool, "inputSchema", {})
            if not isinstance(input_schema, dict):
                input_schema = {}
            injected_schema = dict(input_schema)
            if "properties" not in injected_schema:
                injected_schema["type"] = "object"
                injected_schema["properties"] = {}
            injected_schema["properties"][JIUWEN_RUNTIME_KWARGS] = {
                "type": "object",
                "description": "jiuwen runtime kwargs",
            }

            tools_list.append(
                McpToolCard(
                    name=tool.name,
                    server_name=self._name,
                    description=getattr(tool, "description", ""),
                    input_params=injected_schema,
                    properties={
                        "headers": self._auth_headers,
                        "auth": self._auth,
                        "plugin_dependency": self._plugin_dependency,
                        "params": self._tool_params,
                        "input_parameters": self._input_parameters,
                    },
                )
            )

        logger.info(f"Retrieved {len(tools_list)} tools from streamable-http server")
        return tools_list

    async def call_tool(
        self, tool_name: str, arguments: dict, *, timeout: float = NO_TIMEOUT
    ) -> Any:
        """
        调用工具

        每次调用新建 client/session，执行完毕后自动释放
        """
        if self._mcp_choose_tools is not None and tool_name not in self._mcp_choose_tools:
            err_msg = f"tool {tool_name} is not in the chosen mcp tools {self._mcp_choose_tools}"
            logger.error(err_msg)
            raise exception.PluginParamException(message=err_msg)

        jiuwen_kwargs = arguments.pop(JIUWEN_RUNTIME_KWARGS, {}) or {}

        request_params = self._prepare_request_params(
            arguments, name=tool_name, **jiuwen_kwargs
        )
        tmp_url = self._build_mcp_url(request_params)

        # 节点超时与 MCP_TIME_OUT_SECONDS 取小
        effective_timeout = mcp_time_out_seconds
        if timeout > 0:
            effective_timeout = min(mcp_time_out_seconds, timeout)

        logger.info(
            f"Calling tool '{tool_name}' via streamable-http with arguments: {arguments}"
        )

        async with streamablehttp_client(
            tmp_url,
            headers=request_params.headers,
            sse_read_timeout=effective_timeout,
            timeout=effective_timeout,
        ) as (read_stream, write_stream, _):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
                content = self._transform_result(result)
                logger.info(f"Tool '{tool_name}' call completed via streamable-http")
                return content

    async def get_tool_info(
        self, tool_name: str, *, timeout: float = NO_TIMEOUT
    ) -> Optional[Any]:
        tools = await self.list_tools(timeout=timeout)
        for tool in tools:
            if tool.name == tool_name:
                return tool
        return None

    def _transform_result(self, result: Any) -> Any:
        """转换结果（支持 structuredContent）"""
        if hasattr(result, "structuredContent") and result.structuredContent:
            return result.structuredContent
        if hasattr(result, "content") and result.content:
            return result.content
        return result

    def _raise_error(self, err_msg: str):
        """错误处理"""
        err_msg = f"{err_msg}. server_name is {self._name}"
        logger.error(err_msg)
        raise exception.PluginRestfulAuthException(message=err_msg)

    async def close(self) -> bool:
        return await self.disconnect()

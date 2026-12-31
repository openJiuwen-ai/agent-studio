# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""
OLE FastAPI server — lightweight version of jiwen-server/serve/server.py
"""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

import opentelemetry.context as _otel_context
_otel_runtime_ctx = getattr(_otel_context, '_RUNTIME_CONTEXT')


def _silent_detach(token):
    try:
        _otel_runtime_ctx.detach(token)
    except ValueError:
        pass


_otel_context.detach = _silent_detach

# 在所有 jiuwen import 之前，先接管日志配置
# 这样 jiuwen SingletonLogger 检测到标志后不再添加自己的 handler，避免重复日志
from agent_runtime.common.logging_context import (
    install_log_formatter_patch,
    install_request_id_log_record_factory,
)
install_request_id_log_record_factory()
install_log_formatter_patch()

from storage import S3StorageProvider, set_settings as set_storage_settings
from redis_spi import ScriptingCapability, accessor
from redis_spi.exceptions import (
    RedisClusterError,
    RedisCommandError,
    RedisConfigError,
    RedisConnectionError,
    RedisError,
    RedisTimeoutError,
)

from agent_runtime.serve import asset_snapshot

from agent_runtime.common import settings
from agent_runtime.common.checkpointer_config import build_redis_checkpointer_config
from agent_runtime.common.exception.errors import AgentBuilderError
from agent_runtime.event_handler.base.mappers import ErrorContextBuilder
from agent_runtime.error_contract import factory as error_factory
from agent_runtime.common.llm_call_logging import register_llm_call_logging_callbacks
from agent_runtime.common.logging_context import COMMON_LOG_FORMAT
from common_utils.common_config import RedisSettings
from common_utils.redis_manager import RedisClientManager
from agent_runtime.serve.execution_registry import get_execution_registry
from agent_runtime.serve.redis_bootstrap import init_redis_provider
from agent_runtime.context.middleware import RequestContextMiddleware
from agent_runtime.observability import setup_otel_tracer
from agent_runtime.memory.adapter.ltm_manager import init_ltm
from agent_runtime.memory.internal_routes import memory_internal_router
from agent_runtime.serve.apis.orchestration import execution_app
from agent_runtime.serve.apis.app_run import app_run_app
from agent_runtime.serve.apis.web_run import web_run_app
from agent_runtime.serve.apis.user_variable_api import user_variable_router
from agent_runtime.serve.apis.conversation_variable_api import conversation_variable_router
from agent_runtime.serve.apis.inner_tools import inner_tools_router
from agent_runtime.serve.apis.release_api import release_api_router
from agent_runtime.serve.apis.openjiuwen_kb_api import openjiuwen_kb_router
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from agent_runtime.serve.error_rsp import build_error_response

# 初始化 prompt 模板
from jiuwen.common.init import init_prompt
from openjiuwen.core.common.logging import workflow_logger as logger
from openjiuwen.core.common.logging.log_config import configure_log_config
from openjiuwen.core.runner import Runner
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerFactory
from openjiuwen.core.sys_operation import SysOperationCard, OperationMode
from openjiuwen.core.sys_operation.config import (
    SandboxGatewayConfig,
    SandboxIsolationConfig,
    ContainerScope,
    PreDeployLauncherConfig,
)

from openjiuwen.extensions.sys_operation.sandbox import providers as _  # noqa: F401

# 导入 redis checkpointer 模块以触发 @CheckpointerFactory.register("redis") 装饰器
from openjiuwen.extensions.checkpointer.redis import checkpointer as _redis_checkpointer  # noqa: F401
from agent_runtime.runner.fast_redis_checkpointer import FastRedisCheckpointer

prompt_dir = os.path.join(
    os.path.dirname(__file__), "..", "..", "jiuwen", "prompt", "template", "default"
)
if os.path.exists(prompt_dir):
    init_prompt(prompt_dir=prompt_dir)
    logger.info(f"Initialized prompt templates from {prompt_dir}")
else:
    logger.warning(f"Prompt template directory not found: {prompt_dir}")

# 注册工作流组件到组件池
from jiuwen.orchestration.flow.component_class_pool import component_class_pool
from agent_runtime.extension.workflow_node.flow_code import FlowCode, JIUWEN_CODE_TYPE
from agent_runtime.extension.workflow_node.flow_template_transform import (
    FlowTemplateTransform,
    JIUWEN_TEMPLATE_TRANSFORM_TYPE,
)

component_class_pool.register_component_class(JIUWEN_CODE_TYPE, FlowCode)
logger.info("Registered workflow component: jiuwen.code")
component_class_pool.register_component_class(JIUWEN_TEMPLATE_TRANSFORM_TYPE, FlowTemplateTransform)
logger.info("Registered workflow component: jiuwen.templateTransform")

# 加载自定义插件组件
from jiuwen.common.init import load_components

try:
    load_components()
    logger.info("Custom plugin components loaded")
except Exception as e:
    logger.warning(f"Failed to load custom components: {e}")

# FastAPI routers must be included BEFORE Flask app mount (Flask catches all routes)
# 注：prompt_manage_app（agent_builder.app）已随 agent_builder 抽离到 studio-builder 镜像，runtime 不含。
apps_map = [
    execution_app, app_run_app, web_run_app, user_variable_router,
    conversation_variable_router, memory_internal_router, inner_tools_router,
    release_api_router, openjiuwen_kb_router,
]


def _load_customer_header_profile() -> None:
    """从环境变量加载客户 Header 配置"""
    from common_utils.customer_header import load_from_env, set_config
    cfg = load_from_env()
    set_config(cfg)
    logger.info(f"[customer-header] Config loaded from env, enabled={cfg.enabled}, mappings={list(cfg.mappings)}")


def _register_customer_header_provider() -> None:
    """注册 customer Header / 试运行用户与 invoke-mode 到 model_service ports。"""
    from model_service import ports
    from agent_runtime.context.request_context import _request_ctx

    def _get_customer_headers():
        ctx = _request_ctx.get()
        return ctx.customer_headers if ctx else {}

    def _get_request_user_id():
        ctx = _request_ctx.get()
        return (ctx.user_id if ctx else "") or ""

    def _get_invoke_mode():
        ctx = _request_ctx.get()
        if not ctx:
            return ""
        platform = getattr(ctx, "platform_headers", None) or {}
        return platform.get("X-Invoke-Mode") or platform.get("x-invoke-mode") or ""

    ports.set_request_customer_headers(_get_customer_headers)
    ports.set_request_user_id(_get_request_user_id)
    ports.set_invoke_mode(_get_invoke_mode)


def _build_log_config(
    workflow_level: str,
    graph_level: str,
    llm_level: str,
    performance_level: str,
) -> dict:
    """装配 runtime 各日志器级别配置（供 configure_log_config 使用）。"""
    return {
        "backend": "default",
        "level": "INFO",  # 全局默认级别保持 INFO
        "format": COMMON_LOG_FORMAT,
        "loggers": {
            "workflow": {"level": workflow_level},
            "graph": {"level": graph_level},
            "llm": {"level": llm_level},
            "performance": {"level": performance_level},
            "sys_operation": {
                "level": "WARNING"
            },  # 关闭 sys_operation 的 INFO 日志
        },
    }


def _retryable_asset_cache_error(exc):
    if isinstance(exc, (RedisConnectionError, RedisTimeoutError)):
        return True
    closed_transport = "unable to perform operation on <TCPTransport closed=True"
    if isinstance(exc, RuntimeError) and str(exc).startswith(closed_transport):
        return True
    if not isinstance(exc, (RedisClusterError, RedisCommandError)):
        return False
    # Redis Cluster and EVAL can wrap connection or permission errors.
    cause = exc.__cause__
    while cause is not None:
        if type(cause).__name__ in {"ConnectionError", "TimeoutError", "ClusterDownError",
                                    "NoPermissionError", "AuthenticationError", "AuthorizationError"}:
            return True
        cause = cause.__cause__
    detail = (getattr(exc, "detail", None) or "").casefold()
    return detail.startswith(("noperm ", "noauth ")) or "acl failure" in detail


async def _probe_asset_cache(redis, entries, limit):
    hits = 0
    for start in range(0, len(entries), limit):
        batch = entries[start:start + limit]
        results = await asyncio.gather(*(entry.run(redis, "probe") for entry in batch), return_exceptions=True)
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            raise next((error for error in errors if not _retryable_asset_cache_error(error)), errors[0])
        hits += sum(results)
    return hits


async def _init_runtime_redis(snapshot):
    if snapshot is None:
        client = await init_redis_provider()
        if client is None:
            raise RuntimeError("Redis client initialization failed, please check REDIS_* configuration")
        try:
            await client.ping()
        except Exception as exc:
            raise RuntimeError(f"Redis connection check failed: {exc}") from exc
        return client

    entries = tuple(snapshot.entries())
    probe_limit = min(32, max(1, RedisSettings().max_connections))
    delay = 1
    while True:
        try:
            client = await init_redis_provider()
        except RuntimeError as exc:
            # The shared bootstrap wraps connection/ACL errors for existing callers.
            if not _retryable_asset_cache_error(exc.__cause__):
                raise exc
            reason = type(exc.__cause__).__name__
        else:
            if client is None:
                raise RedisConfigError("Redis is not configured for local asset cache")
            redis = accessor.get_redis()
            if not redis.supports(ScriptingCapability):
                raise RedisConfigError("Local asset cache requires Redis scripting support")
            try:
                if not await redis.ping():
                    raise RedisConnectionError("Redis ping returned false")
                hits = await _probe_asset_cache(redis, entries, probe_limit)
            except (RedisError, RuntimeError) as exc:
                if not _retryable_asset_cache_error(exc):
                    if not isinstance(exc, RedisError):
                        raise exc
                    raise RuntimeError("Cannot probe local asset cache; check Redis 7+ and cache key types") from None
                reason = type(exc).__name__
                # Reconnect serially after a transport failure during concurrent Cluster probing.
                if isinstance(exc, (RedisConnectionError, RedisClusterError, RuntimeError)):
                    probe_limit = 1
            else:
                logger.info("Local asset cache checked: entries=%s, hits=%s", len(entries), hits)
                return client
        logger.warning("Local asset cache not ready: %s; retrying in %ss", reason, delay)
        await asyncio.sleep(delay)
        delay = min(2 * delay, 10)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """define startup and shutdown logic here"""
    # 初始化 workflow_logger 日志级别（从环境变量 WORKFLOW_LOG_LEVEL 读取）
    workflow_log_level = settings.workflow_log.level.upper()
    graph_log_level = settings.workflow_log.graph_level.upper()
    llm_log_level = settings.workflow_log.llm_level.upper()
    performance_log_level = settings.server.performance_log_level.upper()

    configure_log_config(
        _build_log_config(workflow_log_level, graph_log_level, llm_log_level, performance_log_level)
    )
    logger.info(
        f"Logger level set - workflow: {workflow_log_level}, graph: {graph_log_level}, "
        f"llm: {llm_log_level}, performance: {performance_log_level}"
    )

    # 初始化 OpenTelemetry tracer（当 OTEL_ENABLED=true 时生效）
    setup_otel_tracer()

    # 注册 LLM 调用日志回调 — 打印模型请求体和响应内容
    register_llm_call_logging_callbacks()

    # 加载客户 Header Profile 配置 + 注册 customer Header provider
    _load_customer_header_profile()
    _register_customer_header_provider()

    storage_settings = settings.object_storage
    set_storage_settings(lambda: settings.object_storage)
    snapshot = None
    if storage_settings.type.upper() == "LOCAL" and not os.getenv("AGENT_MANAGER_ENDPOINT", "").strip():
        root = Path(storage_settings.local_base_path, storage_settings.local_bucket).resolve()
        snapshot = await asyncio.to_thread(asset_snapshot.load_snapshot, root)
    redis_client = await _init_runtime_redis(snapshot)

    # 启动终止广播订阅（终止接口：多实例取消信令，持有实例本地 task.cancel 尽力即时取消）
    cancel_subscriber_task = asyncio.create_task(
        get_execution_registry().subscribe_runtime_cancel()
    )
    logger.info("Runtime cancel subscriber started")

    # Initialize memory library (LTM) — non-critical, degrades gracefully
    memory_ok = await init_ltm(redis_client)
    if memory_ok:
        logger.info("Memory library enabled")
    else:
        logger.info("Memory library not available (non-critical)")

    # 创建并设置 Redis Checkpointer 为默认
    checkpointer_config = build_redis_checkpointer_config()
    redis_checkpointer = await CheckpointerFactory.create(checkpointer_config)

    if settings.checkpointer.fast_checkpointer_enabled:
        fast_checkpointer = FastRedisCheckpointer(
            delegate=redis_checkpointer,
            redis_client=redis_client,
            ttl_seconds=settings.checkpointer.sentinel_ttl_seconds,
        )
        CheckpointerFactory.set_default_checkpointer(fast_checkpointer)
        logger.info("FastRedisCheckpointer initialized and set as default (scan_iter bypass enabled)")
    else:
        CheckpointerFactory.set_default_checkpointer(redis_checkpointer)
        logger.info("Redis checkpointer initialized and set as default (fast checkpointer disabled)")

    # Initialize the async S3 client; local assets use the storage settings registered above.
    try:
        s3_provider = S3StorageProvider.instance()
        await s3_provider.initialize()
        logger.info("S3 async storage client initialized")
    except Exception as exc:
        logger.warning(f"S3 async storage client initialization failed (non-critical): {exc}")

    # 初始化外部记忆凭证解析器（从 OBS auth 文件惰性取 api_key，镜像 model-auth 约定）
    try:
        from agent_runtime.memory.backend.instance_credential_resolver import get_resolver
        resolver = get_resolver()
        resolver.set_storage_provider(S3StorageProvider.instance())
        logger.info("Memory instance credential resolver initialized")
    except Exception as exc:
        logger.warning(f"Memory instance credential resolver init failed (non-critical): {exc}")

    # 注册 flow_code 专用的 SysOperation（local mode）
    # 注意：当 LOCAL_CODE_EXEC_MODE=inprocess（默认）时，代码节点使用进程内 exec() 执行，
    # 不依赖此 sys_operation。仅 LOCAL_CODE_EXEC_MODE=subprocess 时才会使用。
    sys_op_id = "flow_code_sys_op"
    if Runner.resource_mgr.get_sys_operation(sys_op_id) is None:
        card = SysOperationCard(id=sys_op_id, mode=OperationMode.LOCAL)
        add_res = Runner.resource_mgr.add_sys_operation(card)
        if add_res.is_ok():
            logger.info(
                f"Registered SysOperation: {sys_op_id} (mode={OperationMode.LOCAL})"
            )
        else:
            logger.error(f"Failed to register flow_code_sys_op: {add_res}")

    # 注册 SANDBOX SysOperation（根据 SECURITY_SANDBOX_SERVER 配置）
    sandbox_server = settings.security_sandbox.server
    if sandbox_server:
        sandbox_sys_op_id = "flow_code_sandbox_sys_op"
        if Runner.resource_mgr.get_sys_operation(sandbox_sys_op_id) is None:
            scope = ContainerScope.SYSTEM
            if settings.security_sandbox.scope == "session":
                scope = ContainerScope.SESSION
            sandbox_card = SysOperationCard(
                id=sandbox_sys_op_id,
                mode=OperationMode.SANDBOX,
                gateway_config=SandboxGatewayConfig(
                    isolation=SandboxIsolationConfig(container_scope=scope),
                    launcher_config=PreDeployLauncherConfig(
                        base_url=sandbox_server,
                        sandbox_type=settings.security_sandbox.sandbox_type,
                        idle_ttl_seconds=settings.security_sandbox.idle_ttl_seconds,
                    ),
                    timeout_seconds=settings.security_sandbox.timeout_seconds,
                ),
            )
            sandbox_res = Runner.resource_mgr.add_sys_operation(sandbox_card)
            if sandbox_res.is_ok():
                sb = settings.security_sandbox
                logger.info(
                    f"Registered SysOperation: {sandbox_sys_op_id} (mode={OperationMode.SANDBOX}) | "
                    f"server={sb.server} type={sb.sandbox_type} scope={sb.scope} "
                    f"ssl_verify={sb.ssl_verify} idle_ttl={sb.idle_ttl_seconds}s "
                    f"timeout={sb.timeout_seconds}s"
                )
            else:
                logger.error(f"Failed to register sandbox SysOperation: {sandbox_res}")
    else:
        if settings.code_execution.allow_local_exec:
            logger.warning(
                "SECURITY_SANDBOX_SERVER is not configured. "
                "Default code nodes (exec_env=sandbox) will REFUSE to execute. "
                "Only nodes explicitly configured with exec_env=local will execute "
                "locally (ALLOW_LOCAL_CODE_EXEC=true). "
                "⚠️ Local execution is insecure for public/untrusted networks. "
                "Configure SECURITY_SANDBOX_SERVER for production deployments."
            )
        else:
            logger.warning(
                "SECURITY_SANDBOX_SERVER is not configured and "
                "ALLOW_LOCAL_CODE_EXEC=false. "
                "All code nodes (sandbox and local) will refuse to execute "
                "until sandbox is configured "
                "or ALLOW_LOCAL_CODE_EXEC=true is set for trusted networks."
            )

    if settings.server.docs_enabled:
        from agent_runtime.serve.openapi_archiver import archive_openapi_docs
        archive_openapi_docs(_app)

    if snapshot is not None:
        from model_service import ports
        from storage import get_storage_provider

        ports.set_storage_provider(lambda: asset_snapshot.asset_storage(get_storage_provider()))
        asset_snapshot.set_snapshot(snapshot)
    try:
        yield
    finally:
        if snapshot is not None:
            asset_snapshot.set_snapshot(None)
            ports.set_storage_provider(None)
        # 停止终止广播订阅（先于 Redis 关闭）
        cancel_subscriber_task.cancel()
        try:
            await cancel_subscriber_task
        except asyncio.CancelledError:
            pass
        logger.info("Runtime cancel subscriber stopped")

        # 关闭异步 S3 存储客户端
        try:
            s3_provider = S3StorageProvider.instance()
            await s3_provider.close()
        except Exception as exc:
            logger.warning(f"S3 storage client close failed (non-critical): {exc}")

        # 关闭 Redis 客户端（Provider 适配层 + legacy 单例，manager.close 幂等收口）
        await RedisClientManager.get_instance().close()
        logger.info("Redis client closed")
        logger.info("OLE shutdown")


def instance_app(config: dict | None = None):
    """instance FastAPI server"""
    _docs = settings.server.docs_enabled
    _app = FastAPI(
        lifespan=lifespan,
        docs_url="/runtime/docs" if _docs else None,
        redoc_url="/runtime/redoc" if _docs else None,
        openapi_url="/runtime/openapi.json" if _docs else None,
        title="Agent Runtime API",
        version="v1",
        description="智能体运行时 API 文档（对话/推理/执行）",
    )
    _app.add_middleware(RequestContextMiddleware)

    for i in apps_map:
        _app.include_router(i)

    @_app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        """COM-03 §7.2 第 1 点：框架校验 → descriptor → HTTP builder。

        SYNC-01 P5-R3 落地（2026-09-21）：从 sync_01 ErrorContextBuilder(02001003)
        升级为 error_factory.from_validation（openjiuwen.12100001 canonical8 五字段）。
        """
        detail_parts = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", []))
            msg = err.get("msg", "")
            detail_parts.append(f"{loc}: {msg}" if loc else msg)
        logger.warning(f"Request validation error: {'; '.join(detail_parts)}")
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_validation(
            exc, getattr(request.state, "request_id", None) if request else None)
        return error_factory.build_json_response(descriptor, language)

    # 注册到 starlette 父类：路由级 404/405 抛 starlette.HTTPException（父类），
    # fastapi.HTTPException（子类）实例同样命中本 handler；若只注册 fastapi 子类，
    # 父类异常会落回 FastAPI 默认 {"detail":...} 出口。
    # SYNC-01 P5-R3 落地：sync_01 原无此 handler（404/405 走 FastAPI 默认），从老分支迁入。
    # StarletteHTTPException 已在模块级 import（:77），不在此重复 import 避免 G.VAR.03 覆盖
    @_app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        """COM-03 §7.2 第 1 点：HTTPException 统一 adapter（404/405/4xx/5xx）。"""
        if exc.status_code >= 500:
            logger.error(f"HTTPException {exc.status_code}", exc_info=exc)
        else:
            logger.warning(f"HTTPException {exc.status_code}")
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_http_exception(
            exc, getattr(request.state, "request_id", None) if request else None)
        return error_factory.build_json_response(descriptor, language, extra_headers=exc.headers)  # 意见1: 透传 Allow

    @_app.exception_handler(AgentBuilderError)
    async def agent_builder_error_handler(request: Request, exc: AgentBuilderError):
        """COM-03：下游 Builder 失败统一映射为 DOWNSTREAM_BUILDER_FAILED(502)。

        不解析/回显下游原始错误码与 body；精细沿用规则由 COM-04 接入。
        SYNC-01 P5-R3 落地：从 sync_01 ErrorContextBuilder(188xxx) 升级为
        error_factory.from_downstream_builder（openjiuwen.12100005 canonical8）。
        """
        exec_id = getattr(request.state, "execution_id", "unknown")
        req_id = getattr(request.state, "request_id", "unknown")
        # COM-08 §4.6/§4.7B: 不把 str(exc)（下游原文/token）写入日志 message；
        # 固定基础事件 + exc_info（traceback 两种配置都保留）。
        logger.error(
            f"AgentBuilderError: execution_id={exec_id}, request_id={req_id}",
            exc_info=True,
        )
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_downstream_builder(exc, req_id)
        return error_factory.build_json_response(descriptor, language)

    # Storage 异常已迁移至共享包 storage（不再是 AgentBuilderError 子类），
    # 这里单独兜底，保持未捕获 storage 错误的结构化 500 响应（COM-03 from_internal → openjiuwen.12100004）。
    from storage.exceptions import StorageConfigError, StorageReadError

    @_app.exception_handler(StorageReadError)
    async def storage_read_error_handler(request: Request, exc: StorageReadError):
        # COM-08 §4.6/§4.7B: 不写 str(exc)，固定基础事件 + exc_info
        logger.error(f"StorageReadError[{getattr(exc, 'code', 188911)}]", exc_info=True)
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_internal(
            exc, getattr(request.state, "request_id", None) if request else None)
        return error_factory.build_json_response(descriptor, language)

    @_app.exception_handler(StorageConfigError)
    async def storage_config_error_handler(request: Request, exc: StorageConfigError):
        # COM-08 §4.6/§4.7B: 不写 str(exc)，固定基础事件 + exc_info
        logger.error(f"StorageConfigError[{getattr(exc, 'code', 188910)}]", exc_info=True)
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_internal(
            exc, getattr(request.state, "request_id", None) if request else None)
        return error_factory.build_json_response(descriptor, language)

    from jiuwen.common.exception import JiuWenBaseException

    @_app.exception_handler(JiuWenBaseException)
    async def jiuwen_exception_handler(request: Request, exc: JiuWenBaseException):
        """框架业务异常 — 透传异常自身携带的 error_code，并通过 i18n 查询对应的错误消息.

        SYNC-01 新业务（老分支无此 handler）。sync_01 保留业务 error_code 透传
        （ErrorContextBuilder）。P5-R3 Phase 3 决策 A：error_code==105015
        （PLUGIN_RESPONSE_FORMAT_ERROR，未发布）→ from_plugin_exception 映射到
        canonical openjiuwen.12100006（不外露 105015）；其余业务码仍 ErrorContextBuilder 透传。
        COM-08 §4.6：日志不写 str(exc)/exc.message（防哨兵泄漏），固定基础事件 + exc_info。
        """
        exec_id = getattr(request.state, "execution_id", "unknown")
        req_id = getattr(request.state, "request_id", "unknown")
        logger.error(
            f"JiuWenBaseException: [{exc.error_code}], "
            f"execution_id={exec_id}, request_id={req_id}",
            exc_info=True,
        )
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        # 决策 A: 105015(未发布)→canonical openjiuwen.12100006，不外露 105015
        # P5-R3a: 用公共判定(直接 + __cause__ 链)——与 from_plugin_exception/
        # workflow_runner 三分支同一入口;JiuWenBaseException 直接场景与原判定等价。
        if error_factory.is_plugin_response_format_error(exc):
            descriptor = error_factory.from_plugin_exception(exc, req_id)
            return error_factory.build_json_response(descriptor, language)
        error_code, error_msg, error_reason, error_suggestion = (
            ErrorContextBuilder.get_language_context(language, str(exc.error_code))
        )
        return JSONResponse(
            status_code=500,
            content={
                "error_code": error_code,
                "error_msg": error_msg,
                "error_reason": error_reason,
                "error_suggestion": error_suggestion,
            },
        )

    @_app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception):
        """COM-03 §7.2：未处理异常统一映射 INTERNAL_ERROR(openjiuwen.12100004) 标准五字段。

        正常路由未处理异常由 RequestContextMiddleware token 有效期内经
        error_response.build_unhandled_error_response 收口；此处到达时 finally
        已 reset，只读 request.state ID 拼入 message。
        SYNC-01 P5-R3 落地：从 sync_01 裸 2-field 升级为 error_factory.from_internal
        （canonical8 五字段 + request_id）。
        P5-R3a：非流式 run_blocking re-raise 的 ExecutionError(cause=
        JiuWenBaseException(105015)) 由本 handler 兜底——改用 from_plugin_exception
        （safe superset：105015 直接/__cause__ 链→12100006，其余→from_internal
        12100004 行为不变），否则包装路径 105015 达不到 12100006。
        """
        exec_id = getattr(request.state, "execution_id", "unknown")
        req_id = getattr(request.state, "request_id", "unknown")
        # COM-08 §4.6/§4.7B: 不写 str(exc)/类型名正文，固定基础事件 + exc_info
        logger.error(
            f"Unhandled exception: execution_id={exec_id}, request_id={req_id}",
            exc_info=True,
        )
        language = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
        descriptor = error_factory.from_plugin_exception(exc, req_id)
        return error_factory.build_json_response(descriptor, language)

    return _app


# Create the app instance at module level
app = instance_app()

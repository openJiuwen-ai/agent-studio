# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import threading
from typing import Any, Optional

from agent_runtime.common.config import settings
from openjiuwen.core.common.logging import workflow_logger as logger

# Core 的 init_otel_tracer 故意不设置全局 TracerProvider（handler 持有 tracer 引用），
# 因此请求级根 span 必须复用同一个 tracer 实例，否则拿到 NoOp tracer 导致 span 不导出。
_otel_tracer: Optional[Any] = None
_setup_lock = threading.Lock()


def setup_otel_tracer() -> Optional[Any]:
    """Return the process-wide OTel tracer, initializing it once on first use.

    Reads configuration from ``settings.otel``.  When ``OTEL_ENABLED`` is
    ``True`` and the ``openjiuwen[tracer-otel]`` extension is installed,
    creates an OTel TracerProvider + exporter and registers
    ``OtelAgentHandler`` / ``OtelWorkflowHandler`` into
    ``TracerHandlerRegistry`` so that all subsequent ``Tracer`` instances
    automatically emit OTel spans.

    This function is idempotent and thread-safe; repeated calls return the
    tracer created by the first successful call.  Returns ``None`` when OTel
    is disabled or the extension is unavailable, so callers can skip creating
    their own spans.
    """
    if _otel_tracer is not None:
        return _otel_tracer
    with _setup_lock:
        if _otel_tracer is not None:
            return _otel_tracer
        return _create_otel_tracer()


def _create_otel_tracer() -> Optional[Any]:
    global _otel_tracer
    if not settings.otel.enabled:
        logger.info("OpenTelemetry tracer is disabled (OTEL_ENABLED=false)")
        return None

    try:
        from openjiuwen.core.session.tracer import TracerHandlerRegistry
        from openjiuwen.extensions.tracer_otel import (
            OtelAgentHandler,
            OtelTracerConfig,
            OtelWorkflowHandler,
            init_otel_tracer,
        )
    except ImportError:
        logger.warning(
            "OpenTelemetry tracer extension not installed. "
            "Install with: pip install openjiuwen[tracer-otel]"
        )
        return None

    try:
        # 本仓子类依赖上游扩展的私有符号（升级可能缺失/改名），与上游导入隔离，
        # 失败时回退官方 handler，避免 OTel 整体静默停用并被误报为"未安装扩展"
        from agent_runtime.observability.tracer_otel_studio import (
            StudioOtelWorkflowHandler,
        )

        _workflow_handler_cls = StudioOtelWorkflowHandler
    except ImportError as import_exc:
        logger.warning(
            "StudioOtelWorkflowHandler unavailable (%s), "
            "fallback to official OtelWorkflowHandler",
            import_exc,
        )
        _workflow_handler_cls = OtelWorkflowHandler

    if _handlers_already_registered():
        logger.info("OpenTelemetry tracer handlers already registered, skipping")
        return _otel_tracer

    # #1713：覆写上游 _explicit_parent_context 缺省 SAMPLED，使 manager
    # embedded refs 在 OTEL_SAMPLE_RATE=0 时不再静默绕过采样开关。
    try:
        from agent_runtime.observability.otel_explicit_parent_bridge import (
            install_explicit_parent_bridge,
        )

        install_explicit_parent_bridge()
    except Exception as bridge_exc:  # noqa: BLE001 — 桥接失败不阻断 OTel 启动
        logger.warning("otel explicit-parent bridge install failed: %s", bridge_exc)

    otel_settings = settings.otel

    config = OtelTracerConfig(
        exporter_type=otel_settings.exporter_type,
        exporter_endpoint=otel_settings.exporter_endpoint or None,
        protocol=otel_settings.protocol,
        headers=otel_settings.headers,
        service_name=otel_settings.service_name,
        service_version=otel_settings.service_version or None,
        sample_rate=otel_settings.sample_rate,
        schedule_delay_millis=otel_settings.schedule_delay_millis,
        export_timeout_ms=otel_settings.export_timeout_ms,
        max_export_batch_size=otel_settings.max_export_batch_size,
        redaction_enabled=otel_settings.redaction_enabled,
        redact_prompts=otel_settings.redact_prompts,
        redact_completions=otel_settings.redact_completions,
        max_attr_length=otel_settings.max_attr_length,
    )

    otel_tracer = init_otel_tracer(config)

    registered: list[str] = []
    try:
        TracerHandlerRegistry.register_handler(
            "otel_agent", OtelAgentHandler(otel_tracer, config)
        )
        registered.append("otel_agent")
        TracerHandlerRegistry.register_handler(
            "otel_workflow", _workflow_handler_cls(otel_tracer, config)
        )
        registered.append("otel_workflow")
    except Exception:
        # 回滚本次半注册：否则 otel_agent 残留会让后续调用被
        # _handlers_already_registered 判定为"已注册"而永久返回 None，
        # 请求根 Span 与工作流 Span 在整个进程生命周期内静默缺失。
        for name in registered:
            TracerHandlerRegistry.unregister_handler(name)
        # 释放 init_otel_tracer 已创建的 Provider/Exporter：初始化失败会被
        # 调用方按请求重试，不关闭会持续累积 BatchSpanProcessor 导出线程与连接。
        _shutdown_partial_tracer(otel_tracer)
        raise

    # 注册全部成功后再写入单例：否则注册抛异常会留下半初始化缓存，
    # 后续调用直接返回 tracer 而跳过注册，agent/workflow span 静默不再导出。
    _otel_tracer = otel_tracer

    logger.info(
        f"OpenTelemetry tracer initialized: "
        f"exporter_type={config.exporter_type}, "
        f"endpoint={config.exporter_endpoint or 'N/A'}, "
        f"protocol={config.protocol}, "
        f"service_name={config.service_name}, "
        f"sample_rate={config.sample_rate}"
    )
    return _otel_tracer


def get_otel_tracer() -> Optional[Any]:
    """Return the tracer singleton created by :func:`setup_otel_tracer`."""
    return _otel_tracer


def _shutdown_partial_tracer(otel_tracer: Any) -> None:
    """释放注册失败时已创建的 tracer 资源。

    Core ``init_otel_tracer`` 仅返回 Tracer（不暴露私有 TracerProvider），
    其 ``span_processor`` 即 Provider 的活动处理器聚合器，shutdown 会停止
    BatchSpanProcessor 等导出线程；释放失败仅告警，不掩盖原始注册异常。
    """
    processor = getattr(otel_tracer, "span_processor", None)
    shutdown = getattr(processor, "shutdown", None)
    if not callable(shutdown):
        return
    try:
        shutdown()
    except Exception as exc:  # noqa: BLE001 — 清理失败不掩盖原始异常
        logger.warning("Failed to shutdown partial OTel tracer: %s", exc)


def _handlers_already_registered() -> bool:
    from openjiuwen.core.session.tracer import TracerHandlerRegistry
    agent_handlers = TracerHandlerRegistry.get_agent_handlers()
    workflow_handlers = TracerHandlerRegistry.get_workflow_handlers()
    # 须两个 handler 都已注册才算初始化完成：仅 otel_agent 存在时视为半注册
    return "otel_agent" in agent_handlers and "otel_workflow" in workflow_handlers

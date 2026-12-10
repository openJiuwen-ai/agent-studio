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

    # #1789：用 RequestDerivedIdGenerator 替换 SDK 默认随机 id_generator——
    # 无上游 traceparent 时，真实根 Span 的 trace_id 由 X-Request-Id 派生（可按
    # 业务请求 ID 检索），根 Span 无悬空父（不再注入 NonRecordingSpan 虚拟父）。
    # EntrySpanCaptureProcessor 捕获本服务首个 Span 上下文（无上游=真实根，有上游
    # =入口子 Span，父在上游非悬空），经可变 holder 回传父任务，供响应头
    # traceresponse + X-OTel-Trace-Id 回写（与实际 trace_id 一致，可检索）。
    # 挂载后置 derived-id-generator-active flag——middleware 据此判断 X-OTel-Trace-Id
    # 是否可信（挂载失败则根 Span 用随机 trace_id，header 会误导，须抑制，#1789）。
    try:
        from agent_runtime.observability.otel_id_generator import (
            EntrySpanCaptureProcessor,
            RequestDerivedIdGenerator,
        )
        from agent_runtime.observability.otel_trace_context import (
            set_derived_id_generator_active,
        )

        otel_tracer.id_generator = RequestDerivedIdGenerator()
        otel_tracer.span_processor.add_span_processor(EntrySpanCaptureProcessor())
        # 验证挂载确实生效（防 otel_tracer 非标准 SDK Tracer / 属性赋值被忽略）：
        # id_generator 未替换 → 根 Span 用随机 trace_id → X-OTel-Trace-Id 会误导。
        if isinstance(otel_tracer.id_generator, RequestDerivedIdGenerator):
            set_derived_id_generator_active(True)
        else:
            logger.error(
                "otel request-derived id generator mount verification failed: "
                "id_generator not replaced (type=%s); X-OTel-Trace-Id headers suppressed",
                type(otel_tracer.id_generator).__name__,
            )
    except Exception as idgen_exc:  # noqa: BLE001 — 不阻断 OTel 启动
        logger.warning("otel request-derived id generator install failed: %s", idgen_exc)

    TracerHandlerRegistry.register_handler(
        "otel_agent", OtelAgentHandler(otel_tracer, config)
    )
    TracerHandlerRegistry.register_handler(
        "otel_workflow", _workflow_handler_cls(otel_tracer, config)
    )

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


def _handlers_already_registered() -> bool:
    from openjiuwen.core.session.tracer import TracerHandlerRegistry
    agent_handlers = TracerHandlerRegistry.get_agent_handlers()
    return "otel_agent" in agent_handlers

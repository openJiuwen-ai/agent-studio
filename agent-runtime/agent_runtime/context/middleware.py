#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.

"""
请求上下文中间件 — 在整个请求生命周期内管理 RequestContext

DEF-03（SYNC-01 P3.2 移植自旧分支 debug_log_20260818）：在可能写日志的请求
解析逻辑之前确定 request_id、trace_id、execution_id 并建立基础上下文；
trace_id 只来自合法 TraceID，缺失/非法时使用 request_id；finally 用 token
逆序 reset 恢复（不再 set_session_id("default_trace_id") 假清理）。

COM-05：conversation_id 按声明式路由来源矩阵解析（路径段 / 直接编排请求体 /
非会话留空），删除任意 JSON body 误绑定；路径与 body 冲突集中安全拒绝；
响应回写 X-Request-Id；未处理异常在 token 有效期内于 try 内收口（固定外层
关联字段由当前 ContextVar 注入），不再依赖外层 ServerErrorMiddleware。

SYNC-01 P3.2 adapt（2026-09-19）：
- 保留新分支 sync_01 独有能力：OTel trace_id 派生（_to_otel_trace_id +
  RequestDerivedIdGenerator 经 ContextVar 绑定，无上游 traceparent 时真实根 Span
  沿用派生 trace_id；不再注入 NonRecordingSpan 虚拟父以避免链路缺根）、jiuwen
  request_ctx（set_x_request_id/execution_id）、IR 加载缓存（ir_load_cache）、
  客户 header 分仓（customer_headers）、env_variables 占位、effective userId
  配置覆盖。
- OTel trace_id 从 request_id 派生（D-A 决策 a：保留新 OTel 行为，业务
  trace_id 独立选值；两者映射可核查，不假定字面同）。有上游 traceparent 时
  优先沿用上游 trace_id 与父关系（#1789 契约③，跨服务贯通）。
- 入站业务关联 ID（X-Correlation-Id / TraceID）经 set_business_trace_id 写入
  ContextVar，供根 Span 写 openjiuwen.correlation.id；响应头按请求级登记
  （conversation_id/execution_id）回写真实 OTel trace/span（issue 1754）。
- error 收口（build_unhandled_error_response / _conflict_response）P5-R3
  （2026-09-21）已落地 COM-03 error_factory：build_unhandled_error_response
  → from_internal/build_json_response（openjiuwen.12100004 INTERNAL_ERROR 500），
  _conflict_response → from_request_conflict/build_json_response（12100001
  REQUEST_VALIDATION_FAILED 400）；均 canonical8 五字段 + X-Request-Id。P3.2
  时用裸 JSONResponse 延后（规划 L148 S3），P5-R3 升级完毕。

改造：
- capture cust-* header（白名单，不含 x-auth-token）
- ctx.customer_headers / ctx.platform_headers 独立分仓
- 配置启用 + cust-userid 非空 → 覆盖 ctx.user_id（effective userId）
"""

import hashlib
import json
import uuid

from agent_runtime.context.conversation_source import (
    SOURCE_BODY,
    SOURCE_PATH,
    resolve_conversation_source,
)
from agent_runtime.context.request_context import RequestContext, _request_ctx
from agent_runtime.serve.error_response import build_unhandled_error_response
from common_utils.customer_header import get_capture_keys, get_config
from jiuwen.common.exception import JiuWenBaseException
from jiuwen.common.log.base import set_x_execution_id, set_x_request_id
from jiuwen.serve.common.context import request_ctx as _jiuwen_request_ctx
from openjiuwen.core.common.logging import set_session_id, workflow_logger
try:
    from openjiuwen.core.common.logging import reset_session_id
except ImportError:
    # 兼容 agent-core 未合入 DEF-03：reset_session_id 不存在
    # set_session_id 旧版不返回 token → trace_token=None → reset 跳过（middleware 已检查 None）
    def reset_session_id(_token):
        pass
from agent_runtime.common.config import settings
from agent_runtime.observability.otel_explicit_parent_bridge import (
    resolve_explicit_parent_trace_flags,
)
from agent_runtime.observability.otel_trace_context import (
    get_captured_entry_span_context,
    get_effective_trace_id_hex,
    is_derived_id_generator_active,
    reset_entry_capture_holder,
    reset_effective_trace_id_holder,
    reset_request_derived_trace_id,
    set_entry_capture_holder,
    set_effective_trace_id_holder,
    set_request_derived_trace_id,
)
from opentelemetry import context as otel_context, trace as otel_trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceState
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

X_EXECUTION_ID = "x-execution-id"
X_REQUEST_ID = "x-request-id"
TRACE_ID_HEADER = "traceid"
DEFAULT_USER = "testUser"

_HEX_CHARS = set("0123456789abcdefABCDEF")

# Header 关联 ID 合法字符集（协议 §3.2：[A-Za-z0-9._:-]，长度 1-64）
_ALLOWED_HEADER_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-"
)


def _valid_header(value: str | None) -> bool:
    """Header 关联 ID 合法性：非空、长度 1-64、字符集 [A-Za-z0-9._:-]。"""
    if not value or len(value) > 64:
        return False
    return frozenset(value) <= _ALLOWED_HEADER_CHARS


def _to_otel_trace_id(trace_id_str: str) -> int:
    """Convert a string to a valid OTel 128-bit trace_id.

    OTel trace_id must be 32 hex chars (128-bit). If the input is already
    32 hex, use it directly; otherwise hash with md5 to get 32 hex chars.
    """
    if len(trace_id_str) == 32 and all(c in _HEX_CHARS for c in trace_id_str):
        val = int(trace_id_str, 16)
        if val != 0:
            return val
    return int(hashlib.md5(trace_id_str.encode()).hexdigest(), 16)


def _extract_upstream_traceparent(request: Request):
    """提取 W3C traceparent（+ tracestate）为 OTel 上下文；缺失/非法返回 None（#1789 契约③）。

    有合法上游 traceparent 时作 ambient，SDK 创建的真实根 Span 沿用上游
    trace_id 与父关系（父 Span 存在于上游，非悬空），保持跨服务链路贯通。
    非法/缺失回退到无上游路径（X-Request-Id 派生根）。

    tracestate 一并携带（W3C）：传播器 extract 只读 carrier 里给定的键，
    只传 traceparent 会丢弃上游 vendor 采样/传播状态，跨服务传播不完整。
    """
    raw_traceparent = request.headers.get("traceparent")
    if not raw_traceparent:
        return None
    # tracestate 可选；W3C 规范允许缺失。仅传实际存在的键，避免传播器收到空值。
    carrier = {"traceparent": raw_traceparent}
    raw_tracestate = request.headers.get("tracestate")
    if raw_tracestate:
        carrier["tracestate"] = raw_tracestate
    try:
        # 传入空 Context（#1789 review）：传播器默认用当前 ambient context 作基底，
        # 非法/截断/多余段 traceparent 时原样返回该 ambient（而非 INVALID），若外层已有
        # 有效 ambient span 会误判为合法上游。传入空 Context 使基底无 span，提取失败
        # 时返回空 Context（get_current_span 为 INVALID），与下游 is_valid 校验一致。
        ctx = TraceContextTextMapPropagator().extract(carrier, context=otel_context.Context())
    except Exception:  # noqa: BLE001 — 传播器解析边界，非法值降级为无上游
        return None
    span_context = otel_trace.get_current_span(ctx).get_span_context()
    if span_context is None or not span_context.is_valid:
        return None
    # 校验提取结果确为 remote span（#1789 review）：传播器返回的合法上游 traceparent
    # 解析出的 SpanContext 是 is_remote=True；非 remote（本地 ambient 误入）不算上游。
    if not span_context.is_remote:
        return None
    # #1789 评论2 + Medium：上游 traceparent 的 trace_flags 按 OTEL_SAMPLE_RATE 归一化——
    # SDK ParentBased 对 remote parent 用 remote_parent_sampled(默认 ALWAYS_ON)，
    # 不经过 root TraceIdRatioBased(rate)；若直接 attach 上游 flags(sampled=01)，
    # rate=0 被绕过（#1644/#1713 契约④回退）。归一化规则（与
    # otel_explicit_parent_bridge.resolve_explicit_parent_trace_flags 一致）：
    # ① rate<=0 → 未采样（防绕过，采样开关控制权留运维侧）；
    # ② 上游显式未采样(flags=00) → 保持未采样（尊重上游决策，不违背 ParentBased
    #    remote_parent_not_sampled=ALWAYS_OFF 语义，避免上游明确未采样的 Trace 被导出）；
    # ③ 上游采样(flags=01)且 rate>0 → 透传采样（rate=0 已被①覆盖为未采样）。
    upstream_flags_hex = format(int(span_context.trace_flags), "02x")
    normalized_flags = resolve_explicit_parent_trace_flags(
        span_context.trace_id, upstream_flags_hex
    )
    # #1789 review Low:两条分支均基于当前 context 构造,保留 baggage 等其它 OTel 键
    # (flags 未变分支原返回基于空 Context 的提取结果 ctx,attach 后丢弃当前 context
    # 的 baggage;flags 变化分支用 set_span_in_context 默认当前 context 保留 baggage。
    # 统一基于当前 context,语义一致)。
    final_sc = SpanContext(
        trace_id=span_context.trace_id,
        span_id=span_context.span_id,
        is_remote=True,
        trace_flags=normalized_flags,
        trace_state=span_context.trace_state,
    )
    return otel_trace.set_span_in_context(
        NonRecordingSpan(final_sc), context=otel_context.get_current()
    )


def _write_trace_response_headers(response, fallback_trace_id_hex: str) -> None:
    """响应头回写 trace_id（#1754/#1789）。

    X-OTel-Trace-Id（可检索契约，硬保证）= 本服务首个 Span 的实际 trace_id：
      - QA 恢复段在 call_next 子任务内 record_effective_trace_id_hex 覆盖 fallback
        （saved 派生 ≠ 本次 request_id 派生），优先读它。注意：仅非流式（run_blocking
        body 在 call_next 内消费）有效，X-OTel-Trace-Id = saved 派生；流式（SSE body 在
        call_next 返回后才消费）record 在生成器体内执行，写头时 holder 空，走 fallback
        （本次 request_id 派生），非 saved 派生——Starlette BaseHTTPMiddleware+
        StreamingResponse 固有时序限制（见 middleware.py:392-397 注释）。
      - 取 ``EntrySpanCaptureProcessor`` 经可变 holder 回传的入口 Span trace_id
        （与 traceresponse 同源），非流式路径可用。
      - 无捕获（采样率 0 DROP / 流式 body 未消费 Span 未创建）时降级回 fallback
        （本次 X-Request-Id 派生值 / 上游 trace_id）。
    采样导出（rate>0 且命中）时可检索；rate=0 或比例采样 DROP 时根 Span 不导出，
    后端无此 trace，按 X-OTel-Trace-Id 检索为 0 条（OTel 采样固有特性，非契约违背）。

    traceresponse（W3C，尽力而为，非硬契约）= 本服务首个 Span 的完整上下文
    （trace_id + span_id + trace_flags），仅非流式路径（entry_sc 有值）回写。
    流式（SSE）响应头在 body 消费前写入，此时 Span 尚未创建（entry_sc None），
    traceresponse 不回写；X-OTel-Trace-Id 仍可检索（走 effective/fallback）。
    """
    # 优先级：entry_sc（非流式，同源 traceresponse）> effective（流式 QA 恢复）> fallback。
    entry_sc = get_captured_entry_span_context()
    if entry_sc is not None:
        effective_trace_id_hex = format(entry_sc.trace_id, "032x")
    else:
        effective_hex = get_effective_trace_id_hex()
        if effective_hex:
            effective_trace_id_hex = effective_hex
        elif fallback_trace_id_hex:
            effective_trace_id_hex = fallback_trace_id_hex
        else:
            return
    response.headers["X-OTel-Trace-Id"] = effective_trace_id_hex
    if entry_sc is not None:
        response.headers["traceresponse"] = (
            f"00-{effective_trace_id_hex}"
            f"-{format(entry_sc.span_id, '016x')}"
            f"-{format(int(entry_sc.trace_flags), '02x')}"
        )


def _capture_customer_headers(request: Request) -> dict[str, str]:
    """按白名单捕获客户 header（cust-*，不含 x-auth-token）。

    受 customer-header 总开关约束：关闭时返回空，避免公开网页/短链接口
    伪造入站 cust-userid 写入 customer_headers（#1728/#1761）。
    """
    cfg = get_config()
    if not cfg.enabled:
        return {}

    allow_list = get_capture_keys()
    result = {}
    for name in allow_list:
        value = request.headers.get(name) or request.headers.get(name.lower())
        if value:
            result[name.lower()] = value
    return result


def _capture_platform_headers(request: Request) -> dict:
    """捕获平台 header（X-Auth-Token 等）"""
    return {
        "X-Auth-Token": request.headers.get("x-auth-token", ""),
        "X-Execution-Id": request.headers.get("x-execution-id", ""),
        "X-Invoke-Mode": request.headers.get("x-invoke-mode", ""),
        "Cookie": request.headers.get("cookie", ""),
        "x-language": request.headers.get("x-language", ""),
        "accept-language": request.headers.get("accept-language", ""),
    }


def _body_conversation_id(body_json: dict) -> str:
    """body 来源会话 ID 的类型守卫（复审 §2.2）。

    只接受非空字符串；数字/字典/列表/null 等无效类型一律返回空——
    不做 ``str()`` 强制转换，不得把业务对象内容带进统一日志槽位。
    无效输入由下游 Pydantic 模型产生参数错误。
    """
    value = body_json.get("conversationId")
    if isinstance(value, str) and value:
        return value
    return ""


def _request_conversation_id(request: Request) -> str:
    """读取 dispatch 阶段解析出的会话 ID（issue 1754 关联 OTel 登记表）。

    异常早退（未走到解析分支）时为空串，下游按“无会话”保守跳过。
    """
    value = getattr(request.state, "conversation_id", "")
    return value if isinstance(value, str) else ""


def _conflict_response(request_id: str, language: str = "zh-cn") -> JSONResponse:
    """路径与请求体会话冲突的集中拒绝出口（400，不回显任何原值）。

    COM-03 §7.2 第 3 点：通过 descriptor/HTTP builder 构建，
    继续使用入口已选定 request ID。

    SYNC-01 P5-R3 落地（2026-09-21）：旧分支 COM-03 用 error_factory
    .from_request_conflict 构建 canonical8（REQUEST_VALIDATION_FAILED
    12100001）；sync_01 P3.2 时无 COM-03，用裸 400 JSONResponse 延后。
    P5-R3 升级为 canonical8 五字段。机制（不回显原值 + 入口 request_id）不变。
    """
    from agent_runtime.error_contract import factory as error_factory

    descriptor = error_factory.from_request_conflict(request_id)
    return error_factory.build_json_response(descriptor, language)


async def _read_delete_body_conversation_id(request: Request) -> str:
    """DELETE 会话来源路由的请求体读取（只取 conversationId 字段）。

    不读取 userId / secretEnvKeys——这两个字段的既有适用方法保持
    POST/PUT/PATCH 不变（规划 §3.4.7）。
    """
    try:
        body = await request.body()
        if not body:
            return ""
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            return _body_conversation_id(parsed)
    except Exception as e:  # JSON 解析边界，所有异常都需安全降级
        workflow_logger.warning(
            f"Failed to parse DELETE request body as JSON: {e}", exc_info=True
        )
    return ""


class RequestContextMiddleware(BaseHTTPMiddleware):
    """请求上下文中间件 — 在整个请求生命周期内管理 RequestContext"""

    async def dispatch(self, request: Request, call_next):
        """请求上下文唯一建立点。先选值、后 set、立即进 try、finally 逆序 reset。"""
        # 1. 读+校验三个 Header，记非法标志，缺失/非法生成替代值
        raw_exec = request.headers.get(X_EXECUTION_ID)
        if _valid_header(raw_exec):
            execution_id, illegal_exec = raw_exec, False
        else:
            execution_id, illegal_exec = uuid.uuid4().hex, bool(raw_exec)

        raw_req = request.headers.get(X_REQUEST_ID)
        if _valid_header(raw_req):
            request_id, illegal_req = raw_req, False
        else:
            request_id, illegal_req = uuid.uuid4().hex, bool(raw_req)

        # issue 1754 复审：入站优先规范名 X-Correlation-Id，TraceID 过渡期兼容
        raw_trace = request.headers.get("X-Correlation-Id")
        if not _valid_header(raw_trace):
            raw_trace = request.headers.get(TRACE_ID_HEADER)
        if _valid_header(raw_trace):
            trace_id, illegal_trace = raw_trace, False
        else:
            # 缺失/非法以 request_id 回退，禁止派生
            trace_id, illegal_trace = request_id, bool(raw_trace)

        # 2. 构造基础 ctx + 同步写 request.state（sync_01 保留 ir_load_cache 占位）
        ctx = RequestContext(
            execution_id=execution_id,
            request_id=request_id,
            trace_id=trace_id,
            ir_load_cache={},
        )
        request.state.execution_id = execution_id
        request.state.request_id = request_id
        request.state.trace_id = trace_id

        # 3. set ContextVar 集合进入 try：建立期任一 set 抛错（OTel attach / core
        # set_session_id 等）时，已得 token 由 finally 条件逆序恢复，不泄漏。
        # （DEF-03 §3.2：set 与 try 之间零操作——sets 本身即 try 的首段。）
        _jiuwen_ctx_token = None
        _otel_token = None
        _upstream_ctx = None  # #1789 review:声明前置,防 except 读未定义变量 NameError
        _derived_trace_id_token = None
        _entry_capture_token = None
        _effective_trace_id_token = None
        request_token = None
        trace_token = None
        _business_token = None
        # call_next 前定格的 trace_id（无上游=X-Request-Id 派生；有上游=上游
        # trace_id）。作响应头 X-OTel-Trace-Id 的 fallback——未采样（entry_sc None）
        # 时用此值；已采样时 entry_sc 经可变 holder 回传，X-OTel-Trace-Id 取实际值。
        _fallback_trace_id_hex = ""
        try:
            _jiuwen_ctx_token = _jiuwen_request_ctx.set({})
            set_x_request_id(request_id)
            set_x_execution_id(execution_id)
            # OTel 上下文处理（#1789）：不再注入 NonRecordingSpan 虚拟父——
            # 虚拟父永不导出，使本地 Trace 首个 Span 带一个不存在的 parent_span_id，
            # 后端链路缺根。改为解耦两件事：
            # ① 有合法上游 traceparent：提取 W3C 上下文作 ambient，SDK 真实根 Span
            #    沿用上游 trace_id 与父关系（父存在于上游，非悬空），跨服务贯通；
            # ② 无 traceparent：不注入父，SDK 以 INVALID ambient 创建真实根 Span
            #    （parent_span_id 为空），trace_id 由 RequestDerivedIdGenerator 从
            #    X-Request-Id 派生（32 hex 直接用，否则 md5），可按业务请求 ID 检索。
            #    已知权衡（#1789 Low）：不注入 ambient 覆盖，若外层已有合法 OTel span
            #    （未来接入 ASGI instrumentation / 其它中间件），本服务首个 Span 成该
            #    外层 span 的子 Span，trace_id 不再由 X-Request-Id 派生（契约②失效）。
            #    旧实现注入 NonRecordingSpan 显式覆盖外层 ambient，但导致缺根（#1789
            #    修复目标）。本仓库已 grep 确认无外层 OTel 插桩依赖；未来接入时需评估。
            # 采样 flags 仍由 OTEL_SAMPLE_RATE 决策：有上游 traceparent 时在
            # _extract_upstream_traceparent 内按 rate 归一化 flags(rate<=0 清未采样)，
            # 无 traceparent 时真实根走 ParentBased 根采样器(TraceIdRatioBased)，
            # 两种分支均不被父 flags 绕过(#1644/#1713 契约④不回退)。
            _upstream_ctx = _extract_upstream_traceparent(request)
            if _upstream_ctx is not None:
                _otel_token = otel_context.attach(_upstream_ctx)
                _fallback_trace_id_hex = format(
                    otel_trace.get_current_span(_upstream_ctx)
                    .get_span_context()
                    .trace_id,
                    "032x",
                )
            else:
                _derived_trace_id_int = _to_otel_trace_id(request_id)
                _derived_trace_id_token = set_request_derived_trace_id(_derived_trace_id_int)
                _fallback_trace_id_hex = format(_derived_trace_id_int, "032x")
            # 设可变 holder（#1789）：call_next 子任务里 EntrySpanCaptureProcessor
            # .on_start 向此 holder in-place append，父任务 call_next 后读回——
            # 子→父回传的唯一通道（ContextVar .set 在子任务不回传父任务）。
            _entry_capture_token = set_entry_capture_holder()
            # #1789 warning1：QA 恢复段在 call_next 子任务内 record_effective_trace_id_hex
            # 覆盖 fallback（saved 派生 ≠ 本次 request_id 派生）。注意：仅非流式
            # （run_blocking body 在 call_next 内消费）holder 有效，X-OTel-Trace-Id =
            # saved 派生；流式（SSE body 在 call_next 返回后才消费）record 在生成器
            # 体内执行，写头时 holder 空，走 fallback（本次 request_id 派生），非 saved
            # 派生——Starlette BaseHTTPMiddleware+StreamingResponse 固有时序限制。
            _effective_trace_id_token = set_effective_trace_id_holder()
            request_token = _request_ctx.set(ctx)
            trace_token = set_session_id(trace_id)
            # 业务关联 ID（TraceID 头）：供根 Span 写 openjiuwen.correlation.id。
            # 仅入站显式携带合法 TraceID 时写入；缺省回退的 request_id 不得冒充
            # 调用方关联 ID（否则 correlation.id 与 X-Request-Id 语义混淆）。
            from agent_runtime.common.otel_trace_context import (
                reset_business_trace_id,
                set_business_trace_id,
            )

            if _valid_header(raw_trace):
                _business_token = set_business_trace_id(trace_id)

            # 非法 Header 告警（含替代 ID，不含非法原值）
            if illegal_exec:
                workflow_logger.warning(
                    f"header {X_EXECUTION_ID} is illegal; "
                    f"regenerated execution_id={execution_id}"
                )
            if illegal_req:
                workflow_logger.warning(
                    f"header {X_REQUEST_ID} is illegal; "
                    f"regenerated request_id={request_id}"
                )
            if illegal_trace:
                workflow_logger.warning(
                    f"header TraceID is illegal; fell back to trace_id={trace_id}"
                )

            # COM-05: 会话来源声明式匹配（只需 method+path，先于 body 读取）
            source, path_cid = resolve_conversation_source(
                request.method, request.url.path
            )

            # 读取请求体
            body = None
            if request.method in ("POST", "PUT", "PATCH"):
                body = await request.body()

            # 捕获平台 header 和客户 header
            platform_headers = _capture_platform_headers(request)
            customer_headers = _capture_customer_headers(request)
            ctx.headers = {
                "X-Auth-Token": platform_headers.get("X-Auth-Token", ""),
                "Cookie": platform_headers.get("Cookie", ""),
                "x-language": platform_headers.get("x-language", ""),
                "accept-language": platform_headers.get("accept-language", ""),
            }
            ctx.customer_headers = customer_headers
            ctx.platform_headers = platform_headers

            # 从 X-Auth-Token 或 AGENT_SID cookie 解析 user_id（格式: userId|projectId）
            auth_token = ctx.headers.get("X-Auth-Token", "")
            if not auth_token:
                cookie_header = ctx.headers.get("Cookie", "")
                for cookie_part in cookie_header.split(";"):
                    cookie_part = cookie_part.strip()
                    if cookie_part.startswith("AGENT_SID="):
                        auth_token = cookie_part.split("=", 1)[1]
                        break

            if auth_token and "|" in auth_token:
                parts = auth_token.split("|", 1)
                ctx.user_id = parts[0]
                ctx.project_id = parts[1] if len(parts) > 1 else ""

            # 请求体 JSON 解析：只保留 userId / secretEnvKeys（POST/PUT/PATCH
            # 既有语义）；conversationId 全局误绑定已删除，改由下方来源矩阵解析
            body_json = None
            if body:
                try:
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        body_json = parsed
                        if not ctx.user_id:
                            ctx.user_id = body_json.get("userId", DEFAULT_USER)
                        params = body_json.get("params") or {}
                        ctx.secret_env_keys = params.get("secretEnvKeys", [])
                except Exception as e:  # JSON 解析边界
                    workflow_logger.warning(
                        f"Failed to parse request body as JSON: {e}", exc_info=True
                    )

            # COM-05: 会话来源矩阵解析（无值也显式写空，避免读取旧属性）
            if source == SOURCE_PATH:
                # 兼容请求体冲突（复审 §3.1 冻结矩阵）：
                #   键缺失                          → 用路径值
                #   字符串且等于路径值              → 用路径值
                #   字符串但与路径值不同            → 400
                #   键存在但值非字符串（含 null）   → 400
                if body_json is not None and \
                        "conversationId" in body_json:
                    body_value = body_json["conversationId"]
                    if not isinstance(body_value, str) or body_value != path_cid:
                        lang = request.headers.get("x-language", "zh-cn") if request else "zh-cn"
                        return _conflict_response(request_id, lang)
                conversation_id = path_cid
            elif source == SOURCE_BODY:
                if body_json is not None:
                    conversation_id = _body_conversation_id(body_json)
                elif request.method == "DELETE":
                    # DELETE body 来源单独读取，只取会话字段（§3.4.7）
                    conversation_id = await _read_delete_body_conversation_id(request)
                else:
                    conversation_id = ""
            else:
                conversation_id = ""
            ctx.conversation_id = conversation_id
            request.state.conversation_id = conversation_id

            # 配置启用时，覆盖 effective userId
            cfg = get_config()
            if cfg.enabled:
                cust_userid = ctx.customer_headers.get("cust-userid")
                if cust_userid:
                    ctx.user_id = cust_userid

            response = await call_next(request)
            # COM-05: 响应回写本次 X-Request-Id（成功/404/校验/业务响应统一）
            response.headers[X_REQUEST_ID] = request_id
            # issue 1754：根 Span 已建立（预取早于根 Span），body 尚未发送，
            # 按 conversation_id + execution_id 从请求级登记读取真实 OTel trace/span
            # 并补头（与 SSE 帧 / 非流式 body 同源）。有登记时以登记为准；
            # 无登记且响应头尚未由 orchestration 按登记写入时，回退 #1789 的
            # 入口 Span 捕获 / fallback 头（响应已带 X-OTel-Trace-Id 时保留同源头）。
            from agent_runtime.common.otel_trace_context import build_otel_trace_headers_for

            _registered_otel_headers = build_otel_trace_headers_for(
                _request_conversation_id(request),
                getattr(request.state, "execution_id", ""),
            )
            # #1789 Low：有上游 traceparent 时真实 trace_id 来自上游（不需
            # id_generator 派生），fallback=上游 trace_id=实际，即使 generator
            # 挂载失败也应写头；无上游时 trace_id 依赖 generator 派生，
            # generator 失败则头误导须抑制。
            _fallback_headers_allowed = settings.otel.enabled and (
                is_derived_id_generator_active() or _upstream_ctx is not None
            )
            _need_fallback_headers = (
                "X-OTel-Trace-Id" not in response.headers and _fallback_headers_allowed
            )
            if _registered_otel_headers:
                for _otel_key, _otel_value in _registered_otel_headers.items():
                    response.headers[_otel_key] = _otel_value
            elif _need_fallback_headers:
                _write_trace_response_headers(response, _fallback_trace_id_hex)
            return response
        except JiuWenBaseException:
            # 框架业务异常透传至 server.py 的 i18n handler（保 error_code），
            # 不在此收口——其响应契约由 server.py JiuWenBaseException handler 处理。
            # finally 仍逆序 reset；handler 读 request.state（非 ContextVar）不受影响。
            # X-OTel-Trace-Id / traceresponse 响应头不在本分支写（响应由 server.py handler
            # 构造）；如需业务异常响应带 trace 头，须在 server.py handler 补写（#1789 review 建议）。
            raise
        except Exception as exc:  # 请求级异常边界，需收口全部未处理异常
            # COM-05: token 有效期内收口未处理异常——固定外层关联字段由当前
            # ContextVar 注入（而非仅拼进 message）；finally 仍逆序 reset
            err_response = build_unhandled_error_response(request, exc)
            err_response.headers[X_REQUEST_ID] = request_id
            from agent_runtime.common.otel_trace_context import build_otel_trace_headers_for

            _registered_otel_headers = build_otel_trace_headers_for(
                _request_conversation_id(request),
                getattr(request.state, "execution_id", ""),
            )
            _fallback_headers_allowed = settings.otel.enabled and (
                is_derived_id_generator_active() or _upstream_ctx is not None
            )
            if _registered_otel_headers:
                for _otel_key, _otel_value in _registered_otel_headers.items():
                    err_response.headers[_otel_key] = _otel_value
            elif _fallback_headers_allowed:
                _write_trace_response_headers(err_response, _fallback_trace_id_hex)
            return err_response
        finally:
            # LIFO 逆序、条件 reset：建立期任一 set 抛错时，已得 token 仍尝试恢复
            # （token 为 None 表示该层未建立，跳过）；恢复期任一 reset 抛错时，嵌套
            # try/finally 保证其余 reset 仍被尝试。reset 异常不吞，异常链 Python 保留。
            try:
                if trace_token is not None:
                    reset_session_id(trace_token)
            finally:
                try:
                    if request_token is not None:
                        _request_ctx.reset(request_token)
                finally:
                    try:
                        if _business_token is not None:
                            reset_business_trace_id(_business_token)
                    finally:
                        try:
                            if _otel_token is not None:
                                otel_context.detach(_otel_token)
                        except Exception as exc:
                            workflow_logger.debug("Failed to detach OTel token: %s", exc)
                        finally:
                            try:
                                if _derived_trace_id_token is not None:
                                    reset_request_derived_trace_id(_derived_trace_id_token)
                            finally:
                                try:
                                    if _jiuwen_ctx_token is not None:
                                        _jiuwen_request_ctx.reset(_jiuwen_ctx_token)
                                finally:
                                    # #1789：reset 入口 Span 捕获 holder（token-based，恢复
                                    # 为 None）——holder 由本 middleware 在 call_next 前设，
                                    # call_next 后已读；reset 防泄漏给复用同一 async task 的下
                                    # 一请求。建立期未设（token None）则跳过。
                                    # #1789 review:逐层嵌套 try/finally（与本文件其他 reset
                                    # 一致），前一个抛异常时后一个仍执行，不跳过。
                                    try:
                                        if _entry_capture_token is not None:
                                            reset_entry_capture_holder(_entry_capture_token)
                                    finally:
                                        if _effective_trace_id_token is not None:
                                            reset_effective_trace_id_holder(_effective_trace_id_token)

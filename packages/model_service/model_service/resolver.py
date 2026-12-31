# -*- coding: utf-8 -*-
"""OBS 元数据与 auth 解析、三层缓存、refresh。

移植自 Java ``ModelStorageService`` 与 ``ModelAuthStorageService``（V2 直查；authId 在 IR 中
确定，不再遍历扫描）。

- ``model-service/ir/{modelServiceId}.json`` → ``ModelServiceBase``（{type, data}）
- ``model-auth/auth/{projectId}/{providerId}/{authId}.json`` → ``ProviderAuth``
- 三层缓存：L1 内存(60s) → L2 Redis → OBS；``refresh=True`` 时旁路缓存直读 OBS 并回填。
- 平台模型（``project_id`` 属于 ``PLATFORM_PROJECT_IDS``）Redis 无 TTL；其余使用默认 TTL。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Optional

from .env_resolver import has_env_placeholder, resolve_env_placeholders, ENV_PLACEHOLDER_PATTERN

# OBS 对象 key 模板（对应 Java ModelStorageService / ModelAuthStorageService 的路径规则）。
MODEL_PATH = "model-service/ir/%s.json"
AUTH_PATH = "model-auth/auth/%s/%s/%s.json"          # projectId / providerId / authId
AUTH_LIST_PATH = "model-auth/auth/%s/%s/"             # projectId / providerId（V1 列举回退）

# 平台模型判定：project_id == "SYSTEM"（对应 Java isPlatformModel）。
PLATFORM_PROJECT_IDS = {"SYSTEM"}

_logger = logging.getLogger("model_service.resolver")


class ModelServiceError(Exception):
    """模型服务粗粒度异常，code 复用 Java ``StudioError`` 名串。

    ``upstream_status`` / ``upstream_body`` 仅在 ``MD_INVOKE_MODEL_SERVICE_FAIL`` 等
    上游调用失败场景携带，用于在 facade 层无损重建旧 Java ``ErrorRsp`` 契约
    （透传上游真实 status、原始 body 进 ``details[0].error_msg``）。
    """

    def __init__(self, code: str, msg: str = "", *,
                 upstream_status: Optional[int] = None,
                 upstream_body: Optional[str] = None):
        self.code = code
        self.msg = msg
        self.upstream_status = upstream_status
        self.upstream_body = upstream_body
        super().__init__(f"[{code}] {msg}")


class InterfaceProtocol(str, Enum):
    """interfaceProtocol 归一为两种格式，由 ``dispatch.normalize_protocol`` 映射。"""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"


@dataclass
class ModelServiceBase:
    id: str
    model_name: str
    api_url: str
    provider_id: str
    interface_protocol: InterfaceProtocol
    project_id: str
    workspace_id: str
    auth_id: str
    throttling_policy: Optional[int] = None      # 限流字段，当前未使用
    # Python 侧补充字段（Java 无对应）：api_url 由哪些 ${_env.plugin_url_params.VAR}
    # 占位符解析而来（逗号分隔变量名；非占位符模型为 None）。供上游调用失败时在
    # MD_INVOKE_MODEL_SERVICE_FAIL 消息中提示用户检查环境变量取值，_build_detail 填充。
    api_url_env_placeholders: Optional[str] = None


@dataclass
class ProviderAuth:
    auth_id: str
    auth_type: str            # "API_KEY" | "CUSTOM_APIKEY"
    auth_info: dict           # API_KEY → {"api_key": ...}；CUSTOM_APIKEY → {header: value}


@dataclass
class ModelServiceDetail:
    model: ModelServiceBase
    auth: Optional[ProviderAuth]
    available: bool
    is_free_model: bool       # 保留字段，当前恒为 False


class StrategyType(str, Enum):
    MODEL = "model"           # 单模型
    ROUTER = "router"         # 多模型 failover


@dataclass
class ModelStrategy:
    type: StrategyType
    name: str
    models: list[ModelServiceDetail]
    retry_count: int = 0
    strategy_timeout_ms: int = 600_000          # 默认 10min，对应 Java defaultTimeout


@dataclass(frozen=True)
class ResolveCtx:
    """单次策略解析的共享上下文（``project_id`` / ``workspace_id`` / ``refresh`` / ``env_vars``）。

    将 ``_build_strategy`` / ``_build_detail`` 等 private 解析函数的关联参数收敛为一个具名对象，
    降低参数个数（G.FNM.03）。``auth_id`` 因路由场景下逐子模型不同（取自 ``auth_id_list``），
    不并入 ctx，仍作为独立参数传入。
    """
    project_id: str
    workspace_id: str
    refresh: bool = False
    env_vars: Optional[dict] = None


def _is_platform(project_id: str | None) -> bool:
    return project_id in PLATFORM_PROJECT_IDS


def auth_project_id(model_project_id: str | None, caller_project_id: str) -> str | None:
    """平台模型使用调用方项目，其他模型使用自身项目。"""
    return caller_project_id if _is_platform(model_project_id) else model_project_id


def router_model_ids(data: dict) -> list[str]:
    return [model_id for model_id in (data.get("service_id_list") or "").split(",") if model_id]


def auth_workspace_id(data: dict) -> str:
    workspace = data.get("workspace_id")
    return str(workspace if workspace is not None else data.get("workspaceId", ""))


def _cache_ttl_for_model(metadata: dict) -> Optional[int]:
    """计算 model-service 缓存 TTL：平台模型返回 -1（无 TTL），其余返回 None（用默认 TTL）。"""
    if metadata.get("type") == "router":
        return None
    data = metadata.get("data") or {}
    return -1 if _is_platform(str(data.get("project_id", ""))) else None


async def resolve_strategy(
    model_service_id: str,
    project_id: str,
    workspace_id: str,
    auth_id: str,
    *,
    refresh: bool = False,
    env_vars: Optional[dict] = None,
) -> Optional[ModelStrategy]:
    """解析模型服务策略（对应 Java ``ModelStorageService.queryModelStrategy``）。

    Args:
        model_service_id: 模型服务 ID（OBS 对象 key 的一部分）。
        project_id: 调用方 projectId，用于平台模型的 auth 查询路径。
        workspace_id: 工作空间 ID。
        auth_id: auth ID；为空时不解析 auth。
        refresh: 是否旁路缓存、强制读 OBS 并回填。
        env_vars: 环境变量 dict（``load_environment_variables`` 产出）。``api_url`` 含
            ``${_env.plugin_url_params.VAR}`` 占位符时用于替换为真实值；``None`` 时跳过
            解析（向后兼容，等价于历史 verbatim 行为）。

    Returns:
        ``ModelStrategy``；OBS 中不存在该对象时返回 None。
    """
    metadata = await _query_model_metadata(model_service_id, refresh)
    if metadata is None:
        return None
    ctx = ResolveCtx(project_id=project_id, workspace_id=workspace_id,
                     refresh=refresh, env_vars=env_vars)
    return await _build_strategy(metadata, ctx, auth_id)


async def _build_strategy(
    metadata: dict, ctx: ResolveCtx, auth_id: str = "",
) -> ModelStrategy:
    mtype = metadata.get("type")
    data = metadata.get("data") or {}
    if mtype == "router":
        return await _build_router_strategy(data, ctx)
    model = _model_from_data(data)
    detail = await _build_detail(model, ctx, auth_id)
    return ModelStrategy(type=StrategyType.MODEL, name=model.model_name, models=[detail])


async def _build_router_strategy(
    data: dict, ctx: ResolveCtx,
) -> ModelStrategy:
    """构造 ROUTER 策略（对应 Java ``getRouterStrategy``）。

    拆分 ``service_id_list`` / ``auth_id_list``，逐子模型解析，并携带 ``strategy_timeout`` /
    ``strategy_retry_count``。字段名对齐 Java ``RouterStrategyEntity``（全 snake_case）。
    """
    model_ids = router_model_ids(data)
    if not model_ids:
        raise ModelServiceError("UNEXPECTED_ERROR", "Router strategy config is invalid.")
    auth_id_list = data.get("auth_id_list") or ""
    auth_ids = [a for a in auth_id_list.split(",") if a] if auth_id_list else [""]

    details: list[ModelServiceDetail] = []
    for idx, mid in enumerate(model_ids):
        child = await _query_model_metadata(mid, ctx.refresh)
        if child is None:
            raise ModelServiceError("MD_MODEL_ROUTER_INVALID", f"router miss model {mid}")
        child_model = _model_from_data(child.get("data") or {})
        aid = auth_ids[min(idx, len(auth_ids) - 1)]
        details.append(await _build_detail(child_model, ctx, aid))

    return ModelStrategy(
        type=StrategyType.ROUTER,
        name=data.get("strategy_key") or "",
        models=details,
        retry_count=int(data.get("strategy_retry_count") or 0),
        strategy_timeout_ms=int(data.get("strategy_timeout") or 600_000),
    )


async def _build_detail(
    model: ModelServiceBase, ctx: ResolveCtx, auth_id: str = "",
) -> ModelServiceDetail:
    """构造单模型 detail（对应 Java ``getModelServiceDetail``）。

    解析 auth；``available`` 取决于 auth 是否存在（free model 当前恒为 False）。
    authId 为空时回退到 V1 列举（对应 Java ``queryProviderAuth`` → ``queryProviderAuthV1``），
    按 workspace 匹配取 auth，与 Java 网关"不传 authId 也能用"的行为一致。

    api_url 含 ``${_env.plugin_url_params.VAR}`` 占位符时，用 env_vars 替换为真实值
    （跨环境迁移的字面量 apiUrl 在此解析，与管理侧 ``UrlCheckUtils.validateEnvVarPlaceholders``
    校验同源）。用了占位符但当前环境未加载到任何变量（env_vars/plugin_url_params 为空；
    含未绑定环境且未回填默认环境、或默认环境未配置任何变量的情形）时，fail-fast 抛
    ``MD_ENV_VAR_UNRESOLVED``（对应 Java ``MODEL_ENV_VAR_UNRESOLVED`` / 1082，消息说明
    「当前/默认环境没有配置对应的环境变量」）；环境已配置部分变量但缺对应变量时由
    ``resolve_env_placeholders`` 抛同 code（消息说明「环境无对应变量」）。解析成功时在返回的
    model 上记录 ``api_url_env_placeholders``（变量名清单），供上游调用失败时追加「检查环境变量
    取值」提示（``env_resolver.env_url_error_hint``）。无占位符时跳过、保持 verbatim。
    """
    if has_env_placeholder(model.api_url):
        if not ctx.env_vars or not ctx.env_vars.get("plugin_url_params"):
            names = ", ".join(ENV_PLACEHOLDER_PATTERN.findall(model.api_url or ""))
            # 用户友好：占位符显示为 {ali} 而非后端格式 ${_env.plugin_url_params.ali}
            user_friendly_url = ENV_PLACEHOLDER_PATTERN.sub(
                lambda m: "{" + m.group(1) + "}", model.api_url or ""
            )
            raise ModelServiceError(
                "MD_ENV_VAR_UNRESOLVED",
                f"模型服务API地址配置有误：api_url 使用了环境变量占位符 {user_friendly_url!r}，"
                f"但当前环境（未显式绑定时为项目默认环境）下没有配置对应的环境变量：{names}。"
                f"请前往环境管理，为默认环境或所绑定的环境配置上述变量",
            )
        model = replace(
            model,
            # 环境变量值常带复制粘贴引入的前后空白（对 URL 无意义），剥掉避免拼出
            # 非法 URL（SDK 构造时直接抛异常）；连带剥掉模板自身边缘空白（导入的
            # " ${...}" 混合形态）。非占位符模型的 api_url 有前后端正则校验，不经此处。
            api_url=resolve_env_placeholders(model.api_url, ctx.env_vars).strip(),
            # 记录占位符来源（变量名清单），供上游调用失败（MD_INVOKE_MODEL_SERVICE_FAIL）
            # 时提示用户检查环境管理中对应变量的取值（详见 env_resolver.env_url_error_hint）
            api_url_env_placeholders=", ".join(
                ENV_PLACEHOLDER_PATTERN.findall(model.api_url or "")) or None,
        )
    auth_proj = auth_project_id(model.project_id, ctx.project_id)
    if auth_id:
        auth = await _query_auth(auth_proj, model.provider_id, auth_id, ctx.refresh)
    else:
        auth = await _query_auth_v1(
            auth_proj, model.provider_id, ctx.workspace_id, model.workspace_id, ctx.refresh
        )
    available = auth is not None
    return ModelServiceDetail(model=model, auth=auth, available=available, is_free_model=False)


def _model_from_data(data: dict) -> ModelServiceBase:
    # 延迟导入 normalize_protocol，避免与 dispatch 的循环依赖。
    from .dispatch import normalize_protocol
    return ModelServiceBase(
        id=str(data.get("id", "")),
        model_name=data.get("model_name", ""),
        # api_url 前后空白对 URL 无意义（复制粘贴常见引入），统一剥掉避免拼出非法
        # URL（如 " http://..." 会被 httpx 判为缺协议抛
        # "Request URL is missing an 'http://' or 'https://' protocol." 误导用户）。
        api_url=(data.get("api_url") or "").strip(),
        provider_id=str(data.get("provider_id", "")),
        interface_protocol=normalize_protocol(data.get("interface_protocol", "")),
        project_id=str(data.get("project_id", "")),
        workspace_id=str(data.get("workspace_id", "")),
        auth_id=str(data.get("auth_metadata_id", "")),
    )


async def query_model_display_name(model_id: str, refresh: bool = False) -> str:
    """按 modelServiceId 查模型显示名（元数据 ``model_name`` 字段，走既有缓存）。

    供遥测侧把 UUID 服务 id 映射成可读模型名（如 llm span 的
    ``gen_ai.request.model``）；未配置 / 读取失败一律返回空串——显示名
    缺失只意味着"不覆盖"，绝不构成调用方错误。
    """
    if not model_id:
        return ""
    try:
        metadata = await _query_model_metadata(model_id, refresh)
    except Exception as e:  # noqa: BLE001 - 显示名查询失败按未配置处理
        _logger.warning("query model display name failed id=%s: %s", model_id, e)
        return ""
    if not metadata:
        return ""
    # 与 _build_strategy 同层：元数据经 "data" 包装，模型名在 data.model_name
    data = metadata.get("data") or {}
    return str(data.get("model_name") or "")


async def _query_model_metadata(model_id: str, refresh: bool) -> Optional[dict]:
    """读取模型元数据：缓存 → OBS，带性能日志与降级。"""
    from openjiuwen.core.common.logging import performance_logger
    from .ports import get_storage_provider, get_model_cache, StorageNotFoundError

    key = MODEL_PATH % model_id
    t_start = time.perf_counter()
    cache = get_model_cache()
    if cache is not None and not refresh:
        try:
            cached, source = await cache.aget_with_source(key)
            if cached is not None:
                performance_logger.info(
                    f"model_service_load|{round((time.perf_counter() - t_start) * 1000)}|{source}")
                return cached
        except Exception as e:   # 缓存层异常，降级到 OBS 并告警
            _logger.warning("model-service cache read failed key=%s: %s", key, e)

    storage = get_storage_provider()
    try:
        content = await storage.get_content(key)
    except StorageNotFoundError:
        return None                       # 对象不存在视为未配置
    except Exception as e:                # 传输 / 解析失败视为 OBS 不可达
        raise ModelServiceError("MD_OBS_READ_ERROR", f"read model metadata {key}: {e}") from e
    try:
        metadata = json.loads(content)
    except Exception as e:
        raise ModelServiceError("MD_OBS_READ_ERROR", f"parse model metadata {key}: {e}") from e
    if cache is not None:
        try:
            await cache.aput(key, metadata, ttl=_cache_ttl_for_model(metadata))
        except Exception as e:
            _logger.warning("model-service cache write failed key=%s: %s", key, e)
    performance_logger.info(
        f"model_service_load|{round((time.perf_counter() - t_start) * 1000)}|obs")
    return metadata


async def _query_auth(project_id, provider_id, auth_id, refresh) -> Optional[ProviderAuth]:
    """读取 auth（V2 直查，对应 Java ``queryProviderAuthV2``）：缓存 → OBS，带性能日志与降级。"""
    from openjiuwen.core.common.logging import performance_logger
    from .ports import get_storage_provider, get_auth_cache, StorageNotFoundError

    key = AUTH_PATH % (project_id, provider_id, auth_id)
    t_start = time.perf_counter()
    cache = get_auth_cache()
    if cache is not None and not refresh:
        try:
            cached, source = await cache.aget_with_source(key)
            if cached is not None:
                performance_logger.info(
                    f"model_auth_load|{round((time.perf_counter() - t_start) * 1000)}|{source}")
                return _auth_from_data(cached)
        except Exception as e:
            _logger.warning("model-auth cache read failed key=%s: %s", key, e)

    storage = get_storage_provider()
    try:
        content = await storage.get_content(key)
    except StorageNotFoundError:
        return None                       # auth 不存在视为未配置
    except Exception as e:
        raise ModelServiceError("MD_OBS_READ_ERROR", f"read auth {key}: {e}") from e
    try:
        auth_data = json.loads(content)
    except Exception as e:
        raise ModelServiceError("MD_OBS_READ_ERROR", f"parse auth {key}: {e}") from e
    if cache is not None:
        try:
            # auth 缓存使用默认 TTL（5min），与 Java ModelAuthStorageService 一致。
            await cache.aput(key, auth_data)
        except Exception as e:
            _logger.warning("model-auth cache write failed key=%s: %s", key, e)
    performance_logger.info(
        f"model_auth_load|{round((time.perf_counter() - t_start) * 1000)}|obs")
    return _auth_from_data(auth_data)


async def _query_auth_v1(project_id, provider_id, workspace_id, model_workspace, refresh) -> Optional[ProviderAuth]:
    """V1 回退：authId 为空时列 ``model-auth/auth/{projectId}/{providerId}/`` 目录取 auth。

    移植自 Java ``ModelAuthStorageService.getProviderAuthFromObsV1``（旧数据兼容路径，
    Java 日志 "Query provider auth from old data."）。不写 L2 缓存（与 Java V1 仅用 localCache 一致，
    且 V1 是 rare/legacy 路径）。

    - 列举目录下对象；空 → None。
    - workspaceId 为空 → 取第一个 ``.json`` 对象。
    - 否则按 auth 的 workspaceId 匹配请求 workspaceId 或模型自带 workspaceId，命中即取。
    - 无命中 → None。
    """
    from openjiuwen.core.common.logging import performance_logger
    from .ports import get_storage_provider, StorageNotFoundError

    prefix = AUTH_LIST_PATH % (project_id, provider_id)
    t_start = time.perf_counter()
    storage = get_storage_provider()
    try:
        keys = await storage.list_keys(prefix)
    except Exception as e:
        raise ModelServiceError("MD_OBS_READ_ERROR", f"list auth {prefix}: {e}") from e
    keys = [k for k in keys if k.endswith(".json")]
    if not keys:
        return None

    async def _read(key):
        try:
            return await storage.get_content(key)
        except StorageNotFoundError:
            return None
        except Exception as e:
            raise ModelServiceError("MD_OBS_READ_ERROR", f"read auth {key}: {e}") from e

    selected = None
    if not workspace_id:
        selected = await _read(keys[0])
        if selected is None:
            return None
        data = json.loads(selected)
    else:
        for key in keys:
            content = await _read(key)
            if content is None:
                continue
            data = json.loads(content)
            aw = auth_workspace_id(data)
            if aw == workspace_id or (model_workspace and aw == model_workspace):
                selected = content
                break
        if selected is None:
            return None
        data = json.loads(selected)

    performance_logger.info(
        f"model_auth_load|{round((time.perf_counter() - t_start) * 1000)}|obs-v1")
    return _auth_from_data(data)


def _decrypt_auth_value(value: str) -> str:
    """解密 auth 字段值（明文兼容）。

    Java 侧 ``ApiKeyAuthInfo.convertToEncryptStr()`` / ``CustomApiKeyAuthInfo.convertToEncryptStr()``
    写入 OBS 时通过 ``CryptoUtils.encrypt()`` 加密；Python 侧读取时需对等解密。

    使用 ``common_utils.crypto_tool.decrypt``：未注册自定义加解密实现时默认为 ``PlainCrypt``
    （直接返回原文），加密未开启时自适应透传；客户注册自定义实现后自动走客户解密逻辑。
    解密异常时返回原文（与 ``CryptTool.decrypt`` 的明文容错策略一致）。
    """
    if not value:
        return value
    try:
        from common_utils.crypto_tool import decrypt
        return decrypt(value)
    except Exception:
        return value


def parse_auth_info(auth_data: dict) -> tuple[str, dict]:
    def _get(snake: str, camel: str):
        return auth_data.get(snake) if auth_data.get(snake) is not None else auth_data.get(camel)

    auth_type = _get("auth_type", "authType") or ""
    if auth_type not in ("API_KEY", "CUSTOM_APIKEY"):
        return auth_type, {}
    raw = _get("auth_info", "authInfo") or ""
    info = json.loads(raw) if raw else {}
    if not isinstance(info, dict):
        raise ValueError("expected credential JSON object")
    return auth_type, info


def _auth_from_data(auth_data: dict) -> Optional[ProviderAuth]:
    """由 auth JSON 构造 ``ProviderAuth``（对应 Java ``getProviderAuth``）。

    字段名兼容 camelCase（Java ``ProviderAuthData`` 实际写入格式）与 snake_case
    （ref-commit 测试 fixture 格式）两种，避免与 OBS 真实数据格式漂移。

    - ``API_KEY``：取 ``auth_info["API Key"]`` 解密后作为 api_key。
    - ``CUSTOM_APIKEY``：``auth_info`` 各项解密后作为自定义 header，**原样保留键**（含 ``cust-`` 前缀）；
      ``cust-`` 前缀剥离 + request-over-config 由调用点 ``resolve_outbound_headers`` 处理，非此处。
    """
    auth_id = str(auth_data.get("id", ""))
    auth_type, info = parse_auth_info(auth_data)
    if auth_type == "API_KEY":
        return ProviderAuth(auth_id=auth_id, auth_type="API_KEY",
                            auth_info={"api_key": _decrypt_auth_value(info.get("API Key", ""))})
    if auth_type == "CUSTOM_APIKEY":
        return ProviderAuth(auth_id=auth_id, auth_type="CUSTOM_APIKEY",
                            auth_info={k: _decrypt_auth_value(v) for k, v in info.items()})
    return ProviderAuth(auth_id=auth_id, auth_type=auth_type, auth_info={})

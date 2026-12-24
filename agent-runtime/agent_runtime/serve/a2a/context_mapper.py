# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Map A2A contextId to low-code conversation_id using Redis."""

import uuid

from redis_spi import accessor
from redis_spi.types import Duration, SetCondition

from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache

CONTEXT_KEY_PREFIX = "a2a:context:"
CONTEXT_TTL_SECONDS = 86400  # 24h, aligned with conversation TTL

# 网关未注入用户、无平台登录态且调用方未声明 callerId 时的兜底归属：
# 这些调用共享同一 contextId 命名空间
DEFAULT_OWNER_ID = "anonymous"

# appType values that indicate a stateless workflow
_WORKFLOW_APP_TYPES = frozenset({"WORKFLOW", "workflow", "CHAT", "chat", "TASK", "task"})


async def resolve_conversation_id(
    context_id: str, agent_id: str, metadata=None, owner_id: str = DEFAULT_OWNER_ID
) -> str:
    """Resolve contextId to conversation_id. Create new mapping if not exists.

    For WORKFLOW type: always return new UUID (stateless — no conversation reuse).
    For AGENT/MULTI_AGENTS: reuse mapped conversation_id across calls with same contextId.

    If ``metadata`` is provided (pre-fetched PublishMeta), the internal
    ``get_publish_metadata`` query is skipped to avoid a double lookup.

    The mapping key includes ``owner_id`` (the gateway-authenticated user), so a contextId
    is only resolved to the same conversation for the same user; a contextId known to
    another user maps to a new conversation and can never hit someone else's history.
    """
    if metadata is None:
        metadata = await PublishVersionCache.get_publish_metadata(agent_id)
    app_type = (metadata.app_type if metadata else "") or ""

    if app_type in _WORKFLOW_APP_TYPES:
        return str(uuid.uuid4())

    if not accessor.is_initialized():
        return str(uuid.uuid4())

    redis = accessor.get_redis()
    key = f"{CONTEXT_KEY_PREFIX}{agent_id}|{owner_id}|{context_id}"
    existing = await redis.get(key)
    if existing:
        return existing.decode() if isinstance(existing, bytes) else existing
    new_conv_id = str(uuid.uuid4())
    # SET NX 原子写入：同一 contextId 并发首调时只有一个请求能创建映射，
    # 其余请求回读已写入的 conversation_id，避免 get-then-set 覆盖导致会话上下文分裂
    acquired = await redis.set(
        key,
        new_conv_id,
        condition=SetCondition.NX,
        duration=Duration.seconds(CONTEXT_TTL_SECONDS),
    )
    if acquired:
        return new_conv_id
    existing = await redis.get(key)
    if existing:
        return existing.decode() if isinstance(existing, bytes) else existing
    return new_conv_id

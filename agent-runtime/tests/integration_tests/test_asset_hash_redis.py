# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import asyncio
import os
from uuid import uuid4

import pytest

from agent_runtime.serve.asset_hash import AssetHashEntry
from redis_spi.factory import RedisProviderFactory


@pytest.mark.skipif(os.getenv("RUN_ASSET_HASH_REDIS_TEST") != "1", reason="requires test Redis 7+")
@pytest.mark.asyncio
async def test_version_fields_are_isolated_in_real_redis():
    client = await RedisProviderFactory.create()
    logical_key = f"test:asset-hash:{uuid4().hex}"
    old = AssetHashEntry(logical_key, "1" * 64)
    new = AssetHashEntry(logical_key, "2" * 64)
    try:
        assert old.key == new.key
        assert await old.run(client, "probe") == 0
        assert await old.put(client, b"before", 1)
        assert await new.put(client, b"new", 30)
        assert await new.run(client, "probe") == 1
        await asyncio.sleep(1.1)
        assert await old.get(client) is None
        assert not await old.renew(client, 30)
        assert await old.put(client, b"late old write", 30)
        assert await old.get(client) == b"late old write"
        assert await new.get(client) == b"new"
        await old.delete(client)
        assert await old.get(client) is None
        assert await new.get(client) == b"new"
    finally:
        try:
            await client.delete(old.key)
        finally:
            await client.aclose()

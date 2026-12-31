# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
from dataclasses import dataclass

from redis_spi import ScriptingCapability


def runtime_cache_key(queue: str, path: str) -> str:
    return f"agent_runtime:{queue}:{path}"


# Redis 7 has no per-field TTL. The key TTL only reclaims an entirely idle hash.
_SCRIPT = """
local key, op, digest = KEYS[1], ARGV[1], ARGV[2]
local field, deadline = 'value:' .. digest, 'expires:' .. digest
if op == 'probe' then
    if not (redis.acl_check_cmd('HGET', key, deadline)
        and redis.acl_check_cmd('HEXISTS', key, field)
        and redis.acl_check_cmd('HDEL', key, field, deadline)
        and redis.acl_check_cmd('HKEYS', key)
        and redis.acl_check_cmd('HSET', key, field, '0', deadline, '0')
        and redis.acl_check_cmd('PTTL', key)
        and redis.acl_check_cmd('PEXPIRE', key, '1')
        and redis.acl_check_cmd('TIME')) then
        return redis.error_reply('NOPERM runtime asset cache')
    end
end
if op == 'delete' then
    return redis.call('HDEL', key, field, deadline)
end
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local expiry = tonumber(redis.call('HGET', key, deadline)) or 0
if op == 'probe' then
    if expiry > now and redis.call('HEXISTS', key, field) == 1 then
        return 1
    end
    return 0
end
if op == 'get' then
    if expiry > now then
        return redis.call('HGET', key, field)
    end
    return false
end
if op == 'renew' and (expiry <= now or redis.call('HEXISTS', key, field) == 0) then
    return 0
end
local count = 0
for _, name in ipairs(redis.call('HKEYS', key)) do
    if string.sub(name, 1, 8) == 'expires:' then
        if (tonumber(redis.call('HGET', key, name)) or 0) <= now then
            redis.call('HDEL', key, name, 'value:' .. string.sub(name, 9))
        else
            count = count + 1
        end
    end
end
local ttl = tonumber(ARGV[3]) * 1000
local expires = string.format('%.0f', now + ttl)
if op == 'put' then
    if count >= 64 and expiry <= now then
        return 0
    end
    redis.call('HSET', key, field, ARGV[4], deadline, expires)
elseif op == 'renew' then
    redis.call('HSET', key, deadline, expires)
end
if redis.call('PTTL', key) < ttl then
    redis.call('PEXPIRE', key, ttl)
end
return 1
"""


@dataclass(frozen=True)
class AssetHashEntry:
    logical_key: str
    digest: str

    @property
    def key(self) -> str:
        return f"agent_runtime:asset_hash:v1:{self.logical_key}"

    async def run(self, client, operation: str, *args):
        # A single declared key makes every operation Cluster-safe.
        scripting = client.as_capability(ScriptingCapability)
        return await scripting.eval(_SCRIPT, [self.key], [operation, self.digest, *args])

    async def get(self, client):
        return await self.run(client, "get")

    async def put(self, client, value, ttl: int | None) -> bool:
        return bool(await self.run(client, "put", ttl if ttl and ttl > 0 else 300, value))

    async def renew(self, client, ttl: int) -> bool:
        return bool(await self.run(client, "renew", ttl))

    async def delete(self, client) -> None:
        await self.run(client, "delete")

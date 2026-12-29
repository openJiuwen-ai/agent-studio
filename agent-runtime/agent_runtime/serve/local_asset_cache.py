# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

from redis_spi import accessor
from redis_spi.exceptions import RedisWrongTypeError
from redis_spi.types import Duration, SetCondition

from agent_runtime.common.config import settings
from storage.object_storage import set_local_asset_digests

_CACHE_TYPES = {
    "workflow_ir": ("ir", "workflow"),
    "agent_ir": ("ir", "agent", "agent_group"),
    "model_service": ("model_service",),
    "model_auth": ("model_auth",),
    "metadata": ("metadata",),
}
_DERIVED = {"workflow", "agent", "agent_group"}
_ASSET_CACHE_KINDS = {kind for kinds in _CACHE_TYPES.values() for kind in kinds}
_asset_digests: dict[str, str | None] | None = None
_execution_digests: dict[str, str] = {}
_startup_keys: tuple[tuple[str, str], ...] = ()


def cache_key(key: str, kind: str, path: str) -> str | None:
    if _asset_digests is None or kind not in _ASSET_CACHE_KINDS:
        return key
    index = _execution_digests if kind in _DERIVED else _asset_digests
    digest = index.get(path)
    return f"{key}:local-v1:{digest}" if digest else None


def _asset_error(path: str, reason: str) -> RuntimeError:
    return RuntimeError(f"Invalid local runtime asset {path!r}: {reason}")


def _read_json(data: bytes, path: str, nested: bool = False) -> dict:
    try:
        value = json.loads(data.decode("utf-8"))
        if nested and isinstance(value, str):
            value = json.loads(value)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise _asset_error(path, "expected a JSON object")


def _load_assets(root: Path):
    try:
        manifest_path = (root / "manifest.json").resolve()
        if not manifest_path.is_relative_to(root):
            raise _asset_error("manifest.json", "file is outside the asset directory")
        data = manifest_path.read_bytes()
    except FileNotFoundError:
        # LOCAL is also used by integrated deployments without exported assets.
        return None
    except OSError:
        raise _asset_error("manifest.json", "cannot read file") from None
    manifest = _read_json(data, "manifest.json")
    assets = manifest.get("assets")
    if not isinstance(assets, list):
        raise _asset_error("manifest.json", "expected an assets list")

    digests, kinds, documents = {}, {}, {}
    for asset in assets:
        path = asset.get("key") if isinstance(asset, dict) else None
        if (not isinstance(path, str) or not path or "\\" in path or "\0" in path
                or PurePosixPath(path).as_posix() != path or path == "."
                or path.startswith("/") or ".." in PurePosixPath(path).parts):
            raise _asset_error("manifest.json", "invalid relative asset key")
        if path in digests:
            raise _asset_error(path, "duplicate asset key")
        kind = asset.get("type")
        status = asset.get("status", "ok")
        digest = asset.get("sha256")
        if status == "missing" and not digest:
            # The exporter lists optional assets that were not included in the ZIP.
            digests[path] = None
            continue
        if (status != "ok" or not isinstance(kind, str) or not isinstance(digest, str)
                or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)):
            raise _asset_error(path, "invalid status or SHA-256")
        try:
            file = (root / path).resolve()
            if not file.is_relative_to(root):
                raise _asset_error(path, "file is outside the asset directory")
            if path.endswith(".json") or kind in _CACHE_TYPES:
                content = file.read_bytes()
                actual = hashlib.sha256(content).hexdigest()
            else:
                with file.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except (OSError, ValueError):
            raise _asset_error(path, "missing or unreadable file") from None
        if actual != digest.lower():
            raise _asset_error(path, "SHA-256 mismatch")
        if path.endswith(".json") or kind in _CACHE_TYPES:
            document = _read_json(content, path, nested=kind == "metadata")
            if kind in {"workflow_ir", "agent_ir", "model_service"}:
                documents[path] = document
        digests[path], kinds[path] = actual, kind
    return digests, kinds, documents


def _model_path(model_id: str) -> str:
    return f"model-service/ir/{model_id.split('|', 1)[0]}.json"


def _ir_dependencies(document: dict):
    todo = [document]
    while todo:
        node = todo.pop()
        if isinstance(node, list):
            todo.extend(node)
        elif isinstance(node, dict):
            if isinstance(node.get("ir_path"), str) and node["ir_path"]:
                yield node["ir_path"], ""
            if node.get("type") in ("jiuwen.subWorkflow", "jiuwen.workflowComposite"):
                path = ((node.get("configs") or {}).get("reference") or {}).get("path")
                if path:
                    yield path, ""
            model = node.get("modelName") or node.get("model_name")
            if isinstance(model, str) and model:
                extension = node.get("extension") or {}
                yield _model_path(model), extension.get("authId", "")
            todo.extend(node.values())


def _execution_index(digests, kinds, documents):
    auth_by_project_provider: dict[tuple[str, str], list[str]] = {}
    for path, kind in kinds.items():
        parts = path.split("/")
        if kind == "model_auth" and len(parts) == 5:
            auth_by_project_provider.setdefault((parts[2], parts[3]), []).append(path)

    def dependencies(path, auth_id, project_id):
        if kinds.get(path) in {"workflow_ir", "agent_ir"}:
            yield from _ir_dependencies(documents[path])
        elif kinds.get(path) == "model_service":
            model = documents[path]
            data = model.get("data") or {}
            if model.get("type") == "router":
                auth_ids = [x for x in (data.get("auth_id_list") or "").split(",") if x] or [""]
                models = [x for x in (data.get("service_id_list") or "").split(",") if x]
                for i, model_id in enumerate(models):
                    yield _model_path(model_id), auth_ids[min(i, len(auth_ids) - 1)]
            else:
                model_project = data.get("project_id")
                auth_project = project_id if model_project == "SYSTEM" else model_project
                provider = data.get("provider_id")
                for key in auth_by_project_provider.get((auth_project, provider), ()):
                    if not auth_id or key.endswith(f"/{auth_id}.json"):
                        yield key, ""

    result = {}
    for root, kind in kinds.items():
        if kind not in {"workflow_ir", "agent_ir"}:
            continue
        project_id = (documents[root].get("metadata") or {}).get("projectId", "")
        pending, seen, closure = [(root, "")], set(), {}
        while pending:
            path, auth = pending.pop()
            if (path, auth) in seen:
                continue
            seen.add((path, auth))
            if not digests.get(path):
                # A dependency outside the snapshot cannot safely use a shared derived cache.
                break
            closure[path] = digests[path]
            pending.extend(dependencies(path, auth, project_id))
        else:
            result[root] = hashlib.sha256(json.dumps(sorted(closure.items())).encode()).hexdigest()
    return result


def _redis_keys(kinds):
    for path, kind in kinds.items():
        for cache_kind in _CACHE_TYPES.get(kind, ()):
            if cache_kind == "metadata":
                resource_id = PurePosixPath(path).parent.name
                if path != f"metadata/{resource_id}/{resource_id}_latest.json":
                    continue
                key = f"agent-builder:agent:metadata:{resource_id}:latest"
            else:
                key = f"agent_runtime:{cache_kind}:{path}"
            scoped = cache_key(key, cache_kind, path)
            if scoped:
                yield cache_kind, scoped


async def prepare_local_asset_cache() -> bool:
    global _asset_digests, _execution_digests, _startup_keys
    if settings.object_storage.type.upper() != "LOCAL":
        return False
    root = (Path(settings.object_storage.local_base_path) / settings.object_storage.local_bucket).resolve()
    snapshot = await asyncio.to_thread(_load_assets, root)
    if snapshot is None:
        return False
    digests, kinds, documents = snapshot
    try:
        execution_digests = await asyncio.to_thread(_execution_index, digests, kinds, documents)
    except (TypeError, AttributeError, ValueError):
        raise _asset_error("manifest.json", "invalid asset dependency format") from None
    _asset_digests, _execution_digests = digests, execution_digests
    _startup_keys = tuple(_redis_keys(kinds))
    set_local_asset_digests(digests)
    return True


def clear_local_asset_cache():
    global _asset_digests, _execution_digests, _startup_keys
    _asset_digests, _execution_digests, _startup_keys = None, {}, ()
    set_local_asset_digests(None)


async def check_local_asset_cache():
    redis = accessor.get_redis()
    if not await redis.ping():
        raise RuntimeError("Redis ping failed")
    checked = set()
    for kind, key in _startup_keys:
        try:
            await redis.get(key)
        except RedisWrongTypeError:
            await redis.delete(key)
        if kind not in checked:
            # XX on a reserved, absent key checks write permissions without a cache write.
            await redis.set(
                f"{key}:startup-check", "1", condition=SetCondition.XX, duration=Duration.seconds(1)
            )
            checked.add(kind)

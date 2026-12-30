# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from model_service.resolver import MODEL_PATH, PLATFORM_PROJECT_IDS
from storage import StorageNotFoundError

from agent_runtime.serve.asset_hash import AssetHashEntry, runtime_cache_key


_IR_TYPES = {"workflow_ir", "agent_ir"}
_QUEUES = {
    "workflow_ir": ("ir", "workflow"),
    "agent_ir": ("ir", "agent", "agent_group"),
    "model_service": ("model_service",),
    "model_auth": ("model_auth",),
    "metadata": ("metadata",),
}
_DERIVED = {"workflow", "agent", "agent_group"}
_QUEUE_NAMES = {name for names in _QUEUES.values() for name in names}
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class InvalidAssetSnapshot(RuntimeError):
    pass


def _invalid(path: str, reason: str) -> InvalidAssetSnapshot:
    return InvalidAssetSnapshot(f"Invalid local asset {path!r}: {reason}")


def _asset_path(root: Path, key: str) -> Path:
    if (not isinstance(key, str) or not key or key == "." or "\\" in key or "\0" in key
            or PurePosixPath(key).as_posix() != key or key.startswith("/")
            or ".." in PurePosixPath(key).parts):
        raise _invalid("manifest.json", "invalid relative asset path")
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise _invalid(key, "asset is outside the storage directory")
    return path


def _json_object(content: bytes, path: str, *, nested: bool = False) -> dict:
    try:
        data = json.loads(content.decode("utf-8"))
        if nested and isinstance(data, str):
            data = json.loads(data)
        if isinstance(data, dict):
            return data
    except (ValueError, RecursionError):
        pass
    raise _invalid(path, "expected a JSON object")


def _references(document: dict):
    nodes = [document]
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes.extend(node)
        elif isinstance(node, dict):
            path = node.get("ir_path")
            if isinstance(path, str) and path:
                yield path
            if node.get("type") in ("jiuwen.subWorkflow", "jiuwen.workflowComposite"):
                config = node.get("configs") or {}
                path = (config.get("reference") or {}).get("path")
                if isinstance(path, str) and path:
                    yield path
            extension = node.get("extension")
            extension = extension if isinstance(extension, dict) else {}
            for model_id in (node.get("modelName"), node.get("model_name"), node.get("modelId"),
                             extension.get("agentCoreModelId"), extension.get("agent_core_model_id"),
                             extension.get("model_id")):
                if isinstance(model_id, str) and model_id:
                    yield MODEL_PATH % model_id.split("|", 1)[0]
            nodes.extend(node.values())


def _dependency_fields(assets: dict, documents: dict) -> dict[str, str]:
    model_auth = {}
    for path, asset in assets.items():
        if asset.kind == "model_auth":
            parts = path.split("/")
            if len(parts) == 5:
                model_auth.setdefault(parts[3], []).append((parts[2], path))

    edges = {}
    for path, document in documents.items():
        if assets[path].kind in _IR_TYPES:
            edges[path] = set(_references(document)) - {path}
        elif assets[path].kind == "model_service":
            data = document.get("data") or {}
            if document.get("type") == "router":
                ids = (data.get("service_id_list") or "").split(",")
                edges[path] = {MODEL_PATH % model_id for model_id in ids if model_id}
            else:
                project, provider = data.get("project_id"), data.get("provider_id")
                # Platform credentials are selected by caller project at invocation time.
                edges[path] = {
                    auth for owner, auth in model_auth.get(provider, ())
                    if project in PLATFORM_PROJECT_IDS or owner == project
                }

    fields = {}
    for root in edges.keys() & {path for path, asset in assets.items() if asset.kind in _IR_TYPES}:
        closure, stack = {}, [root]
        while stack:
            path = stack.pop()
            if path in closure:
                continue
            asset = assets.get(path)
            if asset is None:
                break
            # The manifest can explicitly mark a dependency absent. Do not cache
            # a partially built execution object or fall back to a legacy value.
            if asset.digest is None:
                break
            closure[path] = asset.digest
            stack.extend(edges.get(path, ()))
        else:
            encoded = json.dumps(closure, sort_keys=True, separators=(",", ":")).encode()
            fields[root] = hashlib.sha256(encoded).hexdigest()
    return fields


@dataclass(frozen=True)
class LocalAsset:
    kind: str
    digest: str | None
    content: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class AssetSnapshot:
    assets: dict[str, LocalAsset]
    dependency_fields: dict[str, str]

    def digest(self, queue: str, path: str) -> str | None:
        asset = self.assets.get(path)
        if asset is None or not asset.digest or queue not in _QUEUES.get(asset.kind, ()):
            return None
        return self.dependency_fields.get(path) if queue in _DERIVED else asset.digest

    def entries(self):
        from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache

        for path, asset in self.assets.items():
            for queue in _QUEUES.get(asset.kind, ()):
                digest = self.digest(queue, path)
                if queue == "metadata":
                    agent_id = PurePosixPath(path).parent.name
                    if path != PublishVersionCache._build_obs_key(agent_id):
                        continue
                    logical_key = PublishVersionCache._build_redis_key(agent_id)
                else:
                    logical_key = runtime_cache_key(queue, path)
                # A missing asset has no eligible field, but the key's permissions still matter.
                yield AssetHashEntry(logical_key, digest or "absent")


def _validate_root_irs(resources, documents, assets) -> None:
    from jiuwen.common.exception.base import JiuWenBaseException
    from jiuwen.serve.controllers.execution.ir_converter import IRConverter

    if not isinstance(resources, list):
        raise _invalid("manifest.json", "invalid resources list")
    for resource in resources:
        path = resource.get("ir_path") if isinstance(resource, dict) else None
        if not isinstance(path, str) or path not in documents or assets[path].kind not in _IR_TYPES:
            raise _invalid("manifest.json", "root resource IR missing")
        try:
            IRConverter.identify_ir(documents[path])
        except (JiuWenBaseException, TypeError, AttributeError):
            raise _invalid(path, "invalid root resource IR") from None


def load_snapshot(root: Path) -> AssetSnapshot:
    manifest = _asset_path(root, "manifest.json")
    try:
        manifest_bytes = manifest.read_bytes()
    except FileNotFoundError:
        raise _invalid("manifest.json", "file missing") from None
    except OSError:
        raise _invalid("manifest.json", "cannot read file") from None
    data = _json_object(manifest_bytes, "manifest.json")
    if not isinstance(data.get("assets"), list) or data.get("manifest_version", "1.0") != "1.0":
        raise _invalid("manifest.json", "invalid assets list or manifest version")

    assets, documents = {}, {}
    for item in data["assets"]:
        if not isinstance(item, dict):
            raise _invalid("manifest.json", "invalid asset entry")
        key, kind, digest = item.get("key"), item.get("type"), item.get("sha256")
        path = _asset_path(root, key)
        if key in assets or not isinstance(kind, str):
            raise _invalid(key, "duplicate path or invalid asset type")
        status = item.get("status", "ok")
        if status == "missing" and not digest:
            assets[key] = LocalAsset(kind, None)
            continue
        if status != "ok" or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
            raise _invalid(key, "invalid asset status or SHA-256")
        try:
            if kind in _QUEUES:
                content = path.read_bytes()
                actual = hashlib.sha256(content).hexdigest()
            else:
                with path.open("rb") as stream:
                    actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            raise _invalid(key, "file missing or unreadable") from None
        if actual != digest.lower():
            raise _invalid(key, "SHA-256 mismatch")
        text = None
        if kind in _QUEUES:
            parsed = _json_object(content, key, nested=kind == "metadata")
            text = content.decode("utf-8")
            if kind in _IR_TYPES or kind == "model_service":
                documents[key] = parsed
        assets[key] = LocalAsset(kind, actual, text)

    _validate_root_irs(data.get("resources", []), documents, assets)
    try:
        fields = _dependency_fields(assets, documents)
    except (TypeError, AttributeError):
        raise _invalid("manifest.json", "invalid dependency data") from None
    try:
        if manifest.read_bytes() != manifest_bytes:
            raise _invalid("manifest.json", "changed while loading assets")
    except OSError:
        raise _invalid("manifest.json", "cannot recheck file") from None
    return AssetSnapshot(assets, fields)


_snapshot: AssetSnapshot | None = None


def set_snapshot(snapshot: AssetSnapshot | None) -> None:
    global _snapshot
    _snapshot = snapshot


def manages(queue: str) -> bool:
    return _snapshot is not None and queue in _QUEUE_NAMES


def cache_entry(queue: str, path: str, logical_key: str) -> AssetHashEntry | None:
    digest = _snapshot.digest(queue, path) if _snapshot is not None else None
    return AssetHashEntry(logical_key, digest) if digest else None


class SnapshotStorage:
    def __init__(self, fallback, snapshot: AssetSnapshot):
        self._fallback = fallback
        self._snapshot = snapshot

    async def get_content(self, key: str) -> str:
        asset = self._snapshot.assets.get(key)
        if asset is not None:
            if asset.digest is None:
                raise StorageNotFoundError("Asset is absent from this release")
            if asset.content is not None:
                return asset.content
        return await self._fallback.get_content(key)

    async def list_keys(self, prefix: str) -> list[str]:
        if prefix.startswith("model-auth/"):
            known = [key for key in self._snapshot.assets if key.startswith(prefix)]
            if known:
                return sorted(key for key in known if self._snapshot.assets[key].digest is not None)
        return await self._fallback.list_keys(prefix)


def asset_storage(provider):
    return SnapshotStorage(provider, _snapshot) if _snapshot is not None else provider

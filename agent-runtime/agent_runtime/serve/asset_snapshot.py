# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import asyncio
import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from model_service.resolver import (
    AUTH_LIST_PATH,
    AUTH_PATH,
    MODEL_PATH,
    auth_project_id,
    auth_workspace_id,
    parse_auth_info,
    router_model_ids,
)
from storage import StorageNotFoundError, StorageReadError

from agent_runtime.common.config import ModelConfigStrategyType, settings
from agent_runtime.serve.asset_hash import AssetHashEntry, runtime_cache_key


_IR_TYPES = {"workflow_ir", "agent_ir"}
_SUB_WORKFLOW_TYPES = ("jiuwen.subWorkflow", "jiuwen.workflowComposite")
_LLM_CHAIN_TYPES = ("jiuwen.llm", "jiuwen.llm_chain", "jiuwen.llmChain", "jiuwen.LLMComponent")
_QUEUES = {
    "workflow_ir": ("ir", "workflow"),
    "agent_ir": ("ir", "agent", "agent_group"),
    "model_service": ("model_service",),
    "model_auth": ("model_auth",),
    "metadata": ("metadata",),
}
_DERIVED = {"workflow", "agent", "agent_group"}
_QUEUE_NAMES = {name for names in _QUEUES.values() for name in names}
_LAZY_QUEUES = {"ir", "model_service", "model_auth"}


class InvalidAssetSnapshot(RuntimeError):
    pass


def _invalid(path: str, reason: str) -> InvalidAssetSnapshot:
    return InvalidAssetSnapshot(f"Invalid local asset {path!r}: {reason}")


def _asset_path(root: Path, key: str) -> Path:
    if not isinstance(key, str) or key in ("", ".") or any(char in key for char in ("\\", "\0")):
        raise _invalid("LOCAL", "invalid relative asset path")
    posix_path = PurePosixPath(key)
    if posix_path.as_posix() != key or key.startswith("/") or ".." in posix_path.parts:
        raise _invalid(key, "invalid relative asset path")
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise _invalid(key, "asset is outside the storage directory")
    return path


def _decode_json_object(content: bytes, path: str, *, nested: bool = False) -> tuple[str, dict]:
    try:
        text = content.decode("utf-8")
        data = json.loads(text)
        if nested and isinstance(data, str):
            data = json.loads(data)
        if isinstance(data, dict):
            return text, data
    except (ValueError, RecursionError):
        pass
    raise _invalid(path, "expected a JSON object")


@dataclass(frozen=True)
class LocalAsset:
    kind: str
    digest: str
    content: str = field(repr=False)


def _read_asset(file: Path, path: str, kind: str) -> tuple[LocalAsset, dict]:
    content = file.read_bytes()
    text, document = _decode_json_object(content, path, nested=kind == "metadata")
    return LocalAsset(kind, hashlib.sha256(content).hexdigest(), text), document


def _workflow_components(document: dict):
    stack = list(document.get("components") or [])
    while stack:
        component = stack.pop()
        yield component
        if component.get("type") == "jiuwen.loop":
            body = (component.get("configs") or {}).get("loopBody") or []
            stack.extend(node for node in body if isinstance(node, dict))


def _required_ir_paths(document: dict, components):
    for node in components:
        configs = node.get("configs") or {}
        if node.get("type") in _SUB_WORKFLOW_TYPES:
            yield (configs.get("reference") or {}).get("path"), "workflow_ir"
        elif node.get("type") == "EI.ComplexIntentDetection":
            for branch in configs.get("branches") or []:
                path = (branch.get("configs") or {}).get("ir_path")
                if path:
                    yield path, "workflow_ir"
    if "agentId" in document:
        configs = document.get("configs") or {}
        for key, kind in (("agents", "agent_ir"), ("workflows", "workflow_ir")):
            for child in configs.get(key) or []:
                path = child.get("ir_path")
                if path or kind == "agent_ir":
                    yield path, kind


def _node_model(node, global_model):
    kind = node.get("type")
    configs = node.get("configs") or {}
    if kind in _LLM_CHAIN_TYPES:
        return configs.get("model", global_model or configs)
    if kind in ("jiuwen.intentDetection", "EI.ComplexIntentDetection"):
        return (configs.get("llm") or {}).get("model")
    if kind == "jiuwen.questioner":
        model = configs.get("model") or {}
        return {"modelName": model.get("modelName") or configs.get("modelName"),
                "extension": model.get("extension") or configs.get("extension")}
    if kind == "jiuwen.LLMReAct":
        return configs.get("model")
    return None


def _model_references(document: dict, components):
    if settings.llm.model_config_strategy != ModelConfigStrategyType.OBS:
        return
    configs = document.get("configs") or {}
    if "agentId" in document:
        models = [configs.get("modelConfig")]
    else:
        models = [_node_model(node, configs.get("model")) for node in components]
    for model in models:
        if not model:
            continue
        extension = model.get("extension") or {}
        model_id = (model.get("modelName") or model.get("model_name") or extension.get("agentCoreModelId")
                    or extension.get("agent_core_model_id") or extension.get("model_id") or model.get("modelId"))
        if model_id:
            yield MODEL_PATH % model_id.split("|", 1)[0], extension.get("authId") or ""


def _dependency_fields(assets, edges):
    fields = {}
    for root in edges:
        if assets[root].kind not in _IR_TYPES:
            continue
        closure, stack = {}, [root]
        while stack:
            path = stack.pop()
            if path in closure:
                continue
            closure[path] = assets[path].digest
            stack.extend(edges.get(path, ()))
        encoded = json.dumps(closure, sort_keys=True, separators=(",", ":")).encode()
        fields[root] = hashlib.sha256(encoded).hexdigest()
    return fields


def _latest_paths(root: Path) -> list[str]:
    from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache

    paths = []
    try:
        with os.scandir(_asset_path(root, "metadata")) as entries:
            for entry in entries:
                key = PublishVersionCache.build_obs_key(entry.name)
                try:
                    _asset_path(root, key).stat()
                except (FileNotFoundError, NotADirectoryError):
                    continue
                paths.append(key)
    except FileNotFoundError:
        if not root.is_dir():
            raise _invalid("LOCAL", "asset directory missing or unreadable") from None
    except OSError:
        raise _invalid("metadata", "cannot list latest metadata") from None
    return sorted(paths)


class _SnapshotLoader:
    def __init__(self, root: Path):
        self.root = root
        self.assets: dict[str, LocalAsset] = {}
        self.documents: dict[str, dict] = {}
        self.edges: dict[str, set[str]] = {}
        self.auth_prefixes: dict[str, tuple[str, ...]] = {}
        self.validated_auth: set[str] = set()

    def read(self, key: str, kind: str) -> dict:
        if key not in self.assets:
            try:
                asset, document = _read_asset(_asset_path(self.root, key), key, kind)
            except OSError:
                raise _invalid(key, "required file missing or unreadable") from None
            self.assets[key] = asset
            self.documents[key] = document
        if self.assets[key].kind != kind:
            raise _invalid(key, "conflicting asset types")
        return self.documents[key]

    def roots(self):
        from agent_runtime.serve.apis.app_run import build_agent_ir_path, build_workflow_ir_path
        from agent_runtime.serve.apis.publish_version_cache import AgentMetadata

        for key in _latest_paths(self.root):
            try:
                metadata = AgentMetadata.model_validate(self.read(key, "metadata"))
            except ValueError:
                raise _invalid(key, "invalid latest metadata") from None
            if not metadata.version_id.strip():
                raise _invalid(key, "latest version is empty")
            resource_id = PurePosixPath(key).parent.name
            candidates = [
                (build_workflow_ir_path(resource_id, metadata.version_id), "workflow_ir"),
                (build_agent_ir_path(resource_id, metadata.version_id), "agent_ir"),
            ]
            found = [(path, kind) for path, kind in candidates if _asset_path(self.root, path).is_file()]
            if len(found) != 1:
                raise _invalid(key, "latest version IR missing or ambiguous")
            path, kind = found[0]
            yield path, kind, metadata.project_id, metadata.workspace_id

    def validate_auth(self, key: str, document: dict):
        if key in self.validated_auth:
            return
        try:
            parse_auth_info(document)
        except (ValueError, TypeError, RecursionError):
            raise _invalid(key, "invalid credential format") from None
        self.validated_auth.add(key)

    def auth_candidates(self, prefix: str) -> tuple[str, ...]:
        if prefix not in self.auth_prefixes:
            directory = _asset_path(self.root, prefix.rstrip("/"))
            try:
                with os.scandir(directory) as entries:
                    keys = tuple(sorted(prefix + entry.name for entry in entries if entry.name.endswith(".json")))
            except FileNotFoundError:
                keys = ()
            except OSError:
                raise _invalid(prefix, "cannot list credentials") from None
            for key in keys:
                self.read(key, "model_auth")
            self.auth_prefixes[prefix] = keys
        return self.auth_prefixes[prefix]

    def auth(self, key: str, data: dict, auth_id: str, project: str, workspace: str):
        owner, provider = data.get("project_id"), data.get("provider_id")
        auth_project = auth_project_id(owner, project)
        if not auth_project or not provider:
            if auth_id:
                raise _invalid(key, "cannot determine required credential path")
            return
        if auth_id:
            auth_path = AUTH_PATH % (auth_project, provider, auth_id)
            self.validate_auth(auth_path, self.read(auth_path, "model_auth"))
            return
        for auth_path in self.auth_candidates(AUTH_LIST_PATH % (auth_project, provider)):
            credential = self.documents[auth_path]
            if not workspace or auth_workspace_id(credential) in (
                workspace, str(data.get("workspace_id") or workspace),
            ):
                self.validate_auth(auth_path, credential)
                break

    def model(self, key: str, auth_id: str, project: str, workspace: str):
        document = self.read(key, "model_service")
        data = document.get("data")
        if not isinstance(data, dict):
            raise _invalid(key, "invalid model service data")
        if document.get("type") != "router":
            self.auth(key, data, auth_id, project, workspace)
            return
        model_ids = router_model_ids(data)
        auth_ids = (data.get("auth_id_list") or "").split(",")
        if not model_ids:
            raise _invalid(key, "router has no model services")
        paths = [MODEL_PATH % model_id for model_id in model_ids]
        self.edges[key] = set(paths)
        for index, path in enumerate(paths):
            child = self.read(path, "model_service").get("data")
            if not isinstance(child, dict):
                raise _invalid(path, "invalid model service data")
            self.auth(path, child, auth_ids[min(index, len(auth_ids) - 1)], project, workspace)

    def walk(self):
        from jiuwen.common.exception.base import JiuWenBaseException
        from jiuwen.serve.controllers.execution.enum import IRType
        from jiuwen.serve.controllers.execution.ir_converter import IRConverter

        stack = list(self.roots())
        visited = set()
        while stack:
            path, kind, project, workspace = stack.pop()
            document = self.read(path, kind)
            try:
                metadata = document.get("metadata") or {}
                project = project or str(metadata.get("projectId") or "")
                workspace = workspace or str(metadata.get("workspaceId") or "")
                scope = (path, project, workspace)
                if scope in visited:
                    continue
                visited.add(scope)
                ir_type = IRConverter.identify_ir(document)
                components = list(_workflow_components(document)) if ir_type == IRType.Workflow else []
                children = list(_required_ir_paths(document, components))
                models = list(_model_references(document, components))
                for model_path, auth_id in models:
                    self.model(model_path, auth_id, project, workspace)
            except (JiuWenBaseException, TypeError, AttributeError):
                raise _invalid(path, "invalid IR or required dependency") from None
            if (ir_type == IRType.Workflow) != (kind == "workflow_ir"):
                raise _invalid(path, "IR type does not match the asset type")
            self.edges[path] = {model_path for model_path, _ in models}
            for child, child_kind in children:
                if not isinstance(child, str) or not child:
                    raise _invalid(path, "required child IR path missing")
                self.edges[path].add(child)
                stack.append((child, child_kind, project, workspace))


@dataclass(frozen=True)
class AssetSnapshot:
    root: Path
    assets: dict[str, LocalAsset]
    dependency_fields: dict[str, str]
    auth_prefixes: dict[str, tuple[str, ...]]
    lazy_assets: dict[str, LocalAsset] = field(default_factory=dict, repr=False)

    def asset(self, path: str) -> LocalAsset | None:
        return self.assets.get(path) or self.lazy_assets.get(path)

    def digest(self, queue: str, path: str) -> str | None:
        asset = self.asset(path)
        if asset is None or queue not in _QUEUES.get(asset.kind, ()):
            return None
        return self.dependency_fields.get(path) if queue in _DERIVED else asset.digest

    async def load_lazy(self, queue: str, path: str):
        if queue not in _LAZY_QUEUES or self.asset(path) is not None:
            return
        if queue == "model_auth" and f"{PurePosixPath(path).parent}/" in self.auth_prefixes:
            return
        kind = "agent_ir" if queue == "ir" else queue
        if queue == "ir" and path.startswith(f'{os.getenv("WORKFLOW_IR_OBS_PATH", "workflow/ir")}/'):
            kind = "workflow_ir"
        try:
            file = _asset_path(self.root, path)
            asset, _ = await asyncio.to_thread(_read_asset, file, path, kind)
        except (OSError, InvalidAssetSnapshot):
            return
        self.lazy_assets.setdefault(path, asset)

    def entries(self):
        from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache

        disabled_queues = {
            queue for queue, env in (("agent", "AGENT_CACHE_ENABLE"), ("agent_group", "AGENT_GROUP_CACHE_ENABLE"))
            if os.getenv(env, "false").lower() != "true"
        }
        for path, asset in self.assets.items():
            for queue in _QUEUES[asset.kind]:
                digest = self.digest(queue, path)
                if not digest or queue in disabled_queues:
                    continue
                key = (PublishVersionCache.build_redis_key(PurePosixPath(path).parent.name)
                       if queue == "metadata" else runtime_cache_key(queue, path))
                yield AssetHashEntry(key, digest)


def load_snapshot(root: Path) -> AssetSnapshot:
    root = root.resolve()
    loader = _SnapshotLoader(root)
    loader.walk()
    return AssetSnapshot(root, loader.assets, _dependency_fields(loader.assets, loader.edges), loader.auth_prefixes)


_snapshot: AssetSnapshot | None = None


def set_snapshot(snapshot: AssetSnapshot | None) -> None:
    global _snapshot
    _snapshot = snapshot


def manages(queue: str) -> bool:
    return _snapshot is not None and queue in _QUEUE_NAMES


def cache_entry(queue: str, path: str, logical_key: str) -> AssetHashEntry | None:
    digest = _snapshot.digest(queue, path) if _snapshot is not None else None
    return AssetHashEntry(logical_key, digest) if digest else None


async def prepare_cache_entry(queue: str, path: str, logical_key: str) -> AssetHashEntry | None:
    entry = cache_entry(queue, path, logical_key)
    if entry is not None or _snapshot is None or queue not in _LAZY_QUEUES:
        return entry
    await _snapshot.load_lazy(queue, path)
    return cache_entry(queue, path, logical_key)


class SnapshotStorage:
    def __init__(self, fallback, snapshot: AssetSnapshot):
        self._fallback = fallback
        self._snapshot = snapshot

    async def get_content(self, key: str) -> str:
        if key.startswith(("model-service/ir/", "model-auth/auth/")):
            queue = "model_service" if key.startswith("model-service/ir/") else "model_auth"
            await self._snapshot.load_lazy(queue, key)
        asset = self._snapshot.asset(key)
        if asset is not None:
            return asset.content
        auth_prefix = f"{PurePosixPath(key).parent}/"
        if key.startswith("metadata/") or auth_prefix in self._snapshot.auth_prefixes:
            raise StorageNotFoundError("Asset is absent from this release")
        try:
            _asset_path(self._snapshot.root, key)
        except InvalidAssetSnapshot:
            raise StorageReadError("Invalid local asset path") from None
        return await self._fallback.get_content(key)

    async def list_keys(self, prefix: str) -> list[str]:
        keys = self._snapshot.auth_prefixes.get(prefix)
        return list(keys) if keys is not None else await self._fallback.list_keys(prefix)


def asset_storage(provider):
    return SnapshotStorage(provider, _snapshot) if _snapshot is not None else provider

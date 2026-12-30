# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import hashlib
import json
from unittest.mock import AsyncMock, Mock

import pytest

from agent_runtime.serve import asset_snapshot
from agent_runtime.serve.asset_hash import AssetHashEntry
from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache
from jiuwen.serve.controllers.execution.open_utils import CacheUtils
from storage import StorageNotFoundError


_ROOT = "workflow/ir/root/root_1700000000001.json"
_CHILD = "workflow/ir/child/child_1700000000001.json"
_LATEST = "metadata/root/root_latest.json"
_MODEL = "model-service/ir/model.json"
_AUTH = "model-auth/auth/caller/provider/auth.json"


def _manifest(root, documents, *, missing=(), resources=()):
    assets = []
    for path, (kind, value) in documents.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(value).encode()
        file.write_bytes(payload)
        assets.append(dict(key=path, type=kind, status="ok", sha256=hashlib.sha256(payload).hexdigest()))
    assets.extend(dict(key=path, type=kind, status="missing") for path, kind in missing)
    (root / "manifest.json").write_text(json.dumps(dict(manifest_version="1.0", assets=assets, resources=resources)))


@pytest.fixture(autouse=True)
def _reset_snapshot():
    yield
    asset_snapshot.set_snapshot(None)


def test_snapshot_validates_bytes_and_keeps_unrelated_json_arrays(tmp_path):
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {}), "other.json": ("other", [])})
    assert asset_snapshot.load_snapshot(tmp_path).digest("ir", _ROOT)
    (tmp_path / _ROOT).write_text("changed")
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="SHA-256 mismatch"):
        asset_snapshot.load_snapshot(tmp_path)


def test_snapshot_requires_manifest(tmp_path):
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"manifest\.json.*file missing"):
        asset_snapshot.load_snapshot(tmp_path)


def test_snapshot_rejects_missing_declared_file(tmp_path):
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {})})
    (tmp_path / _ROOT).unlink()
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="file missing"):
        asset_snapshot.load_snapshot(tmp_path)


def test_root_ir_schema_is_validated(tmp_path):
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {"workflowId": "root"})})
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["resources"] = [{"ir_path": _ROOT}]
    path.write_text(json.dumps(manifest))
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="invalid root resource IR"):
        asset_snapshot.load_snapshot(tmp_path)


@pytest.mark.parametrize("metadata", [{}, {"versionId": "1700000000099"}])
def test_snapshot_rejects_unresolvable_latest(tmp_path, metadata):
    _manifest(tmp_path, {
        _ROOT: ("workflow_ir", {"workflowId": "root", "workflowVersion": "0.6.0"}),
        _LATEST: ("metadata", metadata),
    }, resources=[{"ir_path": _ROOT}])
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"root_latest\.json.*latest version"):
        asset_snapshot.load_snapshot(tmp_path)


def test_snapshot_accepts_double_encoded_latest(tmp_path):
    _manifest(tmp_path, {
        _ROOT: ("workflow_ir", {"workflowId": "root", "workflowVersion": "0.6.0"}),
        _LATEST: ("metadata", json.dumps({"versionId": "1700000000001"})),
    }, resources=[{"ir_path": _ROOT}])
    assert asset_snapshot.load_snapshot(tmp_path).digest("metadata", _LATEST)


@pytest.mark.parametrize("listed_missing", [False, True])
def test_snapshot_rejects_missing_transitive_sub_workflow(tmp_path, listed_missing):
    leaf = "workflow/ir/leaf/leaf_1700000000001.json"

    def workflow(name, child):
        return {
            "workflowId": name, "workflowVersion": "0.6.0",
            "components": [{"type": "jiuwen.subWorkflow", "configs": {"reference": {"path": child}}}],
        }

    _manifest(tmp_path, {
        _ROOT: ("workflow_ir", workflow("root", _CHILD)),
        _CHILD: ("workflow_ir", workflow("child", leaf)),
    }, resources=[{"ir_path": _ROOT}], missing=[(leaf, "workflow_ir")] if listed_missing else [])
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"leaf_1700000000001\.json.*required"):
        asset_snapshot.load_snapshot(tmp_path)


@pytest.mark.parametrize("auth_field", ["auth_info", "authInfo"])
def test_snapshot_validates_only_the_explicit_model_credential(tmp_path, auth_field):
    other_auth = "model-auth/auth/other/provider/auth.json"
    model = {"modelName": "model", "extension": {"authId": "auth"}}
    workflow = {
        "workflowId": "root", "workflowVersion": "0.6.0",
        "components": [{"type": "jiuwen.LLMComponent", "configs": {"model": model}}],
    }
    bad_auth = {"authType": "API_KEY", auth_field: "{invalid"}
    docs = {
        _ROOT: ("workflow_ir", workflow),
        _MODEL: ("model_service", {"data": {"project_id": "SYSTEM", "provider_id": "provider"}}),
        _AUTH: ("model_auth", {"authType": "API_KEY", auth_field: '{"API Key":"fixture"}'}),
        other_auth: ("model_auth", bad_auth),
    }
    resources = [{"ir_path": _ROOT, "project_id": "caller"}]
    _manifest(tmp_path, docs, resources=resources)
    assert asset_snapshot.load_snapshot(tmp_path).digest("model_auth", _AUTH)

    docs[_AUTH] = ("model_auth", bad_auth)
    _manifest(tmp_path, docs, resources=resources)
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"caller/provider/auth\.json.*invalid credential format") as exc:
        asset_snapshot.load_snapshot(tmp_path)
    assert "{invalid" not in str(exc.value)


@pytest.mark.parametrize("path", ["../other.json", "a/../b", "/tmp/outside.json"])
def test_manifest_path_must_be_inside_root(tmp_path, path):
    _manifest(tmp_path, {}, missing=((path, "workflow_ir"),))
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="invalid relative asset path"):
        asset_snapshot.load_snapshot(tmp_path)


@pytest.mark.parametrize("model_project", ["SYSTEM", "caller"])
def test_derived_cache_tracks_transitive_child_but_not_credentials(tmp_path, model_project):
    root = {"components": [{"type": "jiuwen.subWorkflow", "configs": {"reference": {"path": _CHILD}}}]}
    child = {"model": {"modelName": "model|alias", "extension": {"authId": "auth"}}}
    unrelated_auth = "model-auth/auth/caller/provider/other.json"
    model = {"data": {"project_id": model_project, "provider_id": "provider"}}
    docs = {
        _ROOT: ("workflow_ir", root),
        _CHILD: ("workflow_ir", child),
        _MODEL: ("model_service", model),
        _AUTH: ("model_auth", {}),
        unrelated_auth: ("model_auth", {}),
    }
    _manifest(tmp_path, docs)
    before = asset_snapshot.load_snapshot(tmp_path)
    for auth_path in (unrelated_auth, _AUTH):
        docs[auth_path] = ("model_auth", {"id": "rotated"})
        _manifest(tmp_path, docs)
        after = asset_snapshot.load_snapshot(tmp_path)
        assert before.digest("model_auth", auth_path) != after.digest("model_auth", auth_path)
        assert before.digest("workflow", _ROOT) == after.digest("workflow", _ROOT)

    docs[_MODEL] = ("model_service", {**model, "changed": True})
    _manifest(tmp_path, docs)
    changed_model = asset_snapshot.load_snapshot(tmp_path)
    assert before.digest("workflow", _ROOT) != changed_model.digest("workflow", _ROOT)

    docs[_CHILD] = ("workflow_ir", {**child, "changed": True})
    _manifest(tmp_path, docs)
    changed_child = asset_snapshot.load_snapshot(tmp_path)
    assert before.digest("ir", _ROOT) == changed_child.digest("ir", _ROOT)
    assert changed_model.digest("workflow", _ROOT) != changed_child.digest("workflow", _ROOT)

    docs.pop(_CHILD)
    _manifest(tmp_path, docs)
    assert asset_snapshot.load_snapshot(tmp_path).digest("workflow", _ROOT) is None


@pytest.mark.asyncio
async def test_snapshot_pins_old_bytes_but_preserves_unlisted_history(tmp_path):
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {"version": 1})}, missing=((_CHILD, "workflow_ir"),))
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {"version": 2}), _CHILD: ("workflow_ir", {})})
    fallback = Mock(get_content=AsyncMock(return_value='{"version": 0}'))
    storage = asset_snapshot.SnapshotStorage(fallback, snapshot)
    assert json.loads(await storage.get_content(_ROOT))["version"] == 1
    with pytest.raises(StorageNotFoundError):
        await storage.get_content(_CHILD)
    assert json.loads(await storage.get_content("history.json"))["version"] == 0
    fallback.get_content.assert_awaited_once_with("history.json")


@pytest.mark.asyncio
async def test_latest_uncatalogued_path_bypasses_legacy_redis(monkeypatch, tmp_path):
    from agent_runtime.serve.apis import publish_version_cache

    _manifest(tmp_path, {})
    asset_snapshot.set_snapshot(asset_snapshot.load_snapshot(tmp_path))
    client = Mock(get=AsyncMock(), set=AsyncMock())
    monkeypatch.setattr(publish_version_cache.accessor, "is_initialized", lambda: True)
    monkeypatch.setattr(publish_version_cache.accessor, "get_redis", lambda: client)
    read = AsyncMock(return_value=publish_version_cache.AgentMetadata(version_id="1"))
    monkeypatch.setattr(PublishVersionCache, "_read_from_obs", read)
    assert (await PublishVersionCache.get_publish_metadata("root")).version_id == "1"
    client.get.assert_not_awaited()
    client.set.assert_not_awaited()


@pytest.mark.asyncio
async def test_cache_operations_address_only_current_field(monkeypatch, tmp_path):
    _manifest(tmp_path, {_ROOT: ("workflow_ir", {})})
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    asset_snapshot.set_snapshot(snapshot)
    command = AsyncMock(side_effect=[b"payload", 1, 1, 1])
    redis = Mock(as_capability=Mock(return_value=Mock(eval=command)))
    cache = CacheUtils(1, False, "ir", redis_ttl=30)
    cache._async_redis_cache = redis
    assert await cache.aget_with_source(_ROOT, should_refresh_ttl=True) == (b"payload", "redis")
    await cache.aput(_ROOT, b"next")
    await cache.apop(_ROOT)
    digest = snapshot.digest("ir", _ROOT)
    entry = AssetHashEntry(cache._generate_unique_key(_ROOT), digest)
    assert [call.args[1:] for call in command.await_args_list] == [
        ([entry.key], ["get", digest]), ([entry.key], ["renew", digest, 30]),
        ([entry.key], ["put", digest, 30, b"next"]), ([entry.key], ["delete", digest]),
    ]
    assert await cache.aget_with_source(_CHILD) == (None, "")
    assert command.await_count == 4

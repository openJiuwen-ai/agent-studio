# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
import hashlib
import json
from unittest.mock import AsyncMock, Mock

import pytest
from redis_spi import accessor
from storage import StorageNotFoundError

from agent_runtime.serve import asset_snapshot
from agent_runtime.serve.asset_hash import AssetHashEntry, runtime_cache_key
from agent_runtime.serve.apis.publish_version_cache import PublishVersionCache
from jiuwen.serve.controllers.execution.open_utils import CacheUtils


_VERSION = "1700000000001"
_ROOT = f"workflow/ir/root/root_{_VERSION}.json"
_CHILD = f"workflow/ir/child/child_{_VERSION}.json"
_HISTORY = "workflow/ir/root/root_1700000000000.json"
_LATEST = "metadata/root/root_latest.json"
_MODEL = "model-service/ir/model.json"
_AUTH_PREFIX = "model-auth/auth/caller/provider/"
_AUTH = _AUTH_PREFIX + "auth.json"


def _write(root, path, document):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(document), encoding="utf-8")


def _workflow(name, components=()):
    return {"workflowId": name, "workflowVersion": "0.6.0", "components": list(components)}


def _publish(root, name, document, *, project="caller"):
    path = f"workflow/ir/{name}/{name}_{_VERSION}.json"
    _write(root, path, document)
    _write(root, f"metadata/{name}/{name}_latest.json", {"versionId": _VERSION, "projectId": project})
    return path


def _sub_workflow(path):
    return {"type": "jiuwen.subWorkflow", "configs": {"reference": {"path": path}}}


def _model_node(model="model", auth="auth"):
    return {"type": "jiuwen.LLMComponent", "configs": {"model": {"modelName": model, "extension": {"authId": auth}}}}


@pytest.fixture(autouse=True)
def _reset_snapshot():
    yield
    asset_snapshot.set_snapshot(None)


def test_multiple_apps_ignore_overwritten_manifest_and_unreferenced_files(tmp_path):
    _publish(tmp_path, "root", _workflow("root"))
    second = _publish(tmp_path, "second", _workflow("second"))
    _write(tmp_path, "manifest.json", {"assets": [{"key": second}], "resources": [{"ir_path": second}]})
    _write(tmp_path, _HISTORY, ["not an IR"])

    snapshot = asset_snapshot.load_snapshot(tmp_path)

    assert snapshot.digest("workflow", _ROOT)
    assert snapshot.digest("workflow", second)
    assert snapshot.digest("ir", _HISTORY) is None
    (tmp_path / "manifest.json").unlink()
    assert asset_snapshot.load_snapshot(tmp_path).digest("workflow", _ROOT) == snapshot.digest("workflow", _ROOT)


def test_snapshot_rejects_corrupt_reachable_json(tmp_path):
    _publish(tmp_path, "root", _workflow("root"))
    (tmp_path / _ROOT).write_text("{not JSON", encoding="utf-8")
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="expected a JSON object"):
        asset_snapshot.load_snapshot(tmp_path)


def test_root_ir_schema_is_validated(tmp_path):
    _publish(tmp_path, "root", {"workflowId": "root"})
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="invalid IR"):
        asset_snapshot.load_snapshot(tmp_path)


@pytest.mark.parametrize("metadata", [{}, {"versionId": "1700000000099"}])
def test_snapshot_rejects_unresolvable_latest(tmp_path, metadata):
    _publish(tmp_path, "root", _workflow("root"))
    _write(tmp_path, _LATEST, metadata)
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"root_latest\.json.*latest version"):
        asset_snapshot.load_snapshot(tmp_path)


def test_snapshot_accepts_double_encoded_latest(tmp_path):
    _publish(tmp_path, "root", _workflow("root"))
    _write(tmp_path, _LATEST, json.dumps({"versionId": _VERSION}))
    assert asset_snapshot.load_snapshot(tmp_path).digest("metadata", _LATEST)


def test_snapshot_rejects_missing_transitive_sub_workflow_inside_loop(tmp_path):
    leaf = "workflow/ir/leaf/leaf_1700000000001.json"
    loop = {"type": "jiuwen.loop", "configs": {"loopBody": [_sub_workflow(leaf)]}}
    _publish(tmp_path, "root", _workflow("root", [_sub_workflow(_CHILD)]))
    _write(tmp_path, _CHILD, _workflow("child", [loop]))
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"leaf_1700000000001\.json.*required"):
        asset_snapshot.load_snapshot(tmp_path)
    _write(tmp_path, leaf, _workflow("leaf"))
    assert asset_snapshot.load_snapshot(tmp_path).digest("workflow", _ROOT)


@pytest.mark.parametrize("auth_field", ["auth_info", "authInfo"])
def test_snapshot_validates_only_the_explicit_model_credential(tmp_path, auth_field):
    _publish(tmp_path, "root", _workflow("root", [_model_node()]))
    _write(tmp_path, _MODEL, {"data": {"project_id": "SYSTEM", "provider_id": "provider"}})
    _write(tmp_path, _AUTH, {"authType": "API_KEY", auth_field: '{"API Key":"fixture"}'})
    bad_auth = {"authType": "API_KEY", auth_field: "{invalid"}
    _write(tmp_path, _AUTH_PREFIX + "unused.json", bad_auth)
    assert asset_snapshot.load_snapshot(tmp_path).digest("model_auth", _AUTH)

    _write(tmp_path, _AUTH, bad_auth)
    match = r"caller/provider/auth\.json.*invalid credential format"
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=match) as exc:
        asset_snapshot.load_snapshot(tmp_path)
    assert "{invalid" not in str(exc.value)


@pytest.mark.parametrize("path", ["../other.json", "a/../b", "/tmp/outside.json"])
def test_required_asset_path_must_be_inside_root(tmp_path, path):
    _publish(tmp_path, "root", _workflow("root", [_sub_workflow(path)]))
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match="invalid relative asset path"):
        asset_snapshot.load_snapshot(tmp_path)


@pytest.mark.parametrize("model_project", ["SYSTEM", "caller"])
def test_derived_cache_tracks_transitive_child_but_not_credentials(tmp_path, model_project):
    _publish(tmp_path, "root", _workflow("root", [_sub_workflow(_CHILD)]))
    child = _workflow("child", [_model_node("model|alias")])
    _write(tmp_path, _CHILD, child)
    model = {"data": {"project_id": model_project, "provider_id": "provider"}}
    _write(tmp_path, _MODEL, model)
    _write(tmp_path, _AUTH, {})
    before = asset_snapshot.load_snapshot(tmp_path)

    _write(tmp_path, _AUTH, {"id": "rotated"})
    after = asset_snapshot.load_snapshot(tmp_path)
    assert before.digest("model_auth", _AUTH) != after.digest("model_auth", _AUTH)
    assert before.digest("workflow", _ROOT) == after.digest("workflow", _ROOT)

    _write(tmp_path, _MODEL, {**model, "changed": True})
    changed_model = asset_snapshot.load_snapshot(tmp_path)
    assert before.digest("workflow", _ROOT) != changed_model.digest("workflow", _ROOT)

    _write(tmp_path, _CHILD, {**child, "changed": True})
    changed_child = asset_snapshot.load_snapshot(tmp_path)
    assert before.digest("ir", _ROOT) == changed_child.digest("ir", _ROOT)
    assert changed_model.digest("workflow", _ROOT) != changed_child.digest("workflow", _ROOT)


def test_router_uses_child_model_credentials(tmp_path):
    _publish(tmp_path, "root", _workflow("root", [_model_node("router", "unused")]))
    _write(tmp_path, "model-service/ir/router.json", {
        "type": "router", "data": {"service_id_list": "model", "auth_id_list": "auth"},
    })
    _write(tmp_path, _MODEL, {"data": {"project_id": "SYSTEM", "provider_id": "provider"}})
    with pytest.raises(asset_snapshot.InvalidAssetSnapshot, match=r"provider/auth\.json.*required"):
        asset_snapshot.load_snapshot(tmp_path)
    _write(tmp_path, _AUTH, {})
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    assert snapshot.digest("model_auth", _AUTH)
    assert snapshot.digest("workflow", _ROOT)


@pytest.mark.asyncio
async def test_snapshot_pins_old_child_before_first_request(tmp_path):
    _publish(tmp_path, "root", _workflow("root", [_sub_workflow(_CHILD)]))
    _write(tmp_path, _CHILD, {**_workflow("child"), "version": 1})
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    _write(tmp_path, _CHILD, {**_workflow("child"), "version": 2})
    fallback = Mock(get_content=AsyncMock(return_value='{"version": 0}'))
    storage = asset_snapshot.SnapshotStorage(fallback, snapshot)
    assert json.loads(await storage.get_content(_CHILD))["version"] == 1
    assert json.loads(await storage.get_content(_HISTORY))["version"] == 0
    fallback.get_content.assert_awaited_once_with(_HISTORY)


@pytest.mark.asyncio
async def test_v1_empty_credential_listing_and_unknown_latest_stay_absent(tmp_path):
    _publish(tmp_path, "root", _workflow("root", [_model_node(auth="")]))
    _write(tmp_path, _MODEL, {"data": {"project_id": "SYSTEM", "provider_id": "provider"}})
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    _write(tmp_path, _AUTH, {})
    _publish(tmp_path, "second", _workflow("second"))
    fallback = Mock(list_keys=AsyncMock(return_value=[_AUTH]), get_content=AsyncMock())
    storage = asset_snapshot.SnapshotStorage(fallback, snapshot)
    assert await storage.list_keys(_AUTH_PREFIX) == []
    with pytest.raises(StorageNotFoundError):
        await storage.get_content("metadata/second/second_latest.json")
    fallback.list_keys.assert_not_awaited()
    fallback.get_content.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_latest_bypasses_legacy_redis(monkeypatch, tmp_path):
    asset_snapshot.set_snapshot(asset_snapshot.load_snapshot(tmp_path))
    client = Mock(get=AsyncMock(), set=AsyncMock())
    monkeypatch.setattr(accessor, "is_initialized", lambda: True)
    monkeypatch.setattr(accessor, "get_redis", lambda: client)
    assert await PublishVersionCache.get_publish_metadata("root") is None
    client.get.assert_not_awaited()
    client.set.assert_not_awaited()


@pytest.mark.asyncio
async def test_cache_operations_address_only_current_field(monkeypatch, tmp_path):
    _publish(tmp_path, "root", _workflow("root"))
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    asset_snapshot.set_snapshot(snapshot)
    command = AsyncMock(side_effect=[b"payload", 1, 1, 1])
    redis = Mock(as_capability=Mock(return_value=Mock(eval=command)))
    monkeypatch.setattr(accessor, "get_redis", lambda: redis)
    cache = CacheUtils(1, False, "ir", redis_ttl=30)
    assert await cache.aget_with_source(_ROOT, should_refresh_ttl=True) == (b"payload", "redis")
    await cache.aput(_ROOT, b"next")
    await cache.apop(_ROOT)
    digest = snapshot.digest("ir", _ROOT)
    entry = AssetHashEntry(runtime_cache_key("ir", _ROOT), digest)
    assert [call.args[1:] for call in command.await_args_list] == [
        ([entry.key], ["get", digest]), ([entry.key], ["renew", digest, 30]),
        ([entry.key], ["put", digest, 30, b"next"]), ([entry.key], ["delete", digest]),
    ]
    assert await cache.aget_with_source(_CHILD) == (None, "")
    assert command.await_count == 4


@pytest.mark.asyncio
async def test_history_uses_hash_cache_on_first_read(monkeypatch, tmp_path):
    _publish(tmp_path, "root", _workflow("root"))
    _write(tmp_path, _HISTORY, _workflow("root"))
    snapshot = asset_snapshot.load_snapshot(tmp_path)
    asset_snapshot.set_snapshot(snapshot)
    command = AsyncMock(return_value=b"history")
    redis = Mock(as_capability=Mock(return_value=Mock(eval=command)))
    monkeypatch.setattr(accessor, "get_redis", lambda: redis)

    assert snapshot.digest("ir", _HISTORY) is None
    assert await CacheUtils(1, False, "ir").aget_with_source(_HISTORY) == (b"history", "redis")
    digest = hashlib.sha256((tmp_path / _HISTORY).read_bytes()).hexdigest()
    entry = AssetHashEntry(runtime_cache_key("ir", _HISTORY), digest)
    assert command.await_args.args[1:] == ([entry.key], ["get", digest])

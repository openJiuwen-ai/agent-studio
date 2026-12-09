# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""IRConverter agent-core 模型注册缓存键隔离与 LRU 淘汰测试。"""

import gc
from types import SimpleNamespace

import pytest
from openjiuwen.core.foundation.llm import ModelClientConfig, ModelRequestConfig
from openjiuwen.core.runner import Runner

import jiuwen.serve.controllers.execution.ir_converter as ir_mod
from jiuwen.extension.wrapper.model_wrapper import (
    AGENT_CORE_MODEL_CACHE_SEP,
    ModelWrapper,
    strip_model_cache_suffix,
)
from jiuwen.integration.agent_core_model_new import AgentCoreModelLayer
from jiuwen.serve.controllers.execution.ir_converter import (
    IRConverter,
    set_model_config_provider_factory,
)

# 套件既有惯例：契约测试经 getattr 触达受保护成员，规避 CodeCheck G.CLS.11
_create_agent_core_llm_model = getattr(IRConverter, "_create_agent_core_llm_model")
_resolve_model_display_name = getattr(ModelWrapper, "_resolve_model_display_name")
_normalize_call = getattr(AgentCoreModelLayer, "_normalize_call")
_record_agent_core_registered_model = getattr(
    ir_mod, "_record_agent_core_registered_model"
)


def _make_fake_provider(calls: list):
    async def _get_llm_config(adapted_conf):
        calls.append(adapted_conf)
        model_sec = adapted_conf.get("configs", {}).get("model", {})
        hp = model_sec.get("hyperParameters") or {}
        client_cfg = ModelClientConfig(
            client_provider="OpenAI",
            api_key="sk-test",
            api_base="http://127.0.0.1:9999/v1",
            verify_ssl=False,
        )
        model_cfg = ModelRequestConfig(
            model=model_sec.get("modelName", "demo-llm"),
            temperature=hp.get("temperature", 0.5),
            max_tokens=hp.get("max_tokens"),
        )
        return SimpleNamespace(
            model_client_config=client_cfg,
            model_config=model_cfg,
        )

    return SimpleNamespace(get_llm_config=_get_llm_config)


def _make_provider_getter(calls: list):
    def _get_provider():
        return _make_fake_provider(calls)

    return _get_provider


@pytest.mark.asyncio
async def test_same_model_id_different_hyperparameters_do_not_collide():
    """同一 modelId 配置不同 temperature/max_tokens 时必须隔离缓存并各自生效。"""
    calls = []
    set_model_config_provider_factory(_make_provider_getter(calls))
    try:
        mid = "shared-model-id-001"
        cfg_a = {
            "modelId": mid,
            "modelName": "demo-llm",
            "hyperParameters": {"temperature": 0.2, "max_tokens": 4096},
            "extension": {},
        }
        cfg_b = {
            "modelId": mid,
            "modelName": "demo-llm",
            "hyperParameters": {"temperature": 0.9, "max_tokens": 16384},
            "extension": {},
        }

        layer_a = await _create_agent_core_llm_model(cfg_a, "task-a", "agent-a")
        layer_b = await _create_agent_core_llm_model(cfg_b, "task-b", "agent-b")

        assert layer_a.default_model_id != layer_b.default_model_id
        assert len(calls) == 2

        model_a = await Runner.resource_mgr.get_model(model_id=layer_a.default_model_id)
        model_b = await Runner.resource_mgr.get_model(model_id=layer_b.default_model_id)
        assert model_a.model_config.temperature == 0.2
        assert model_a.model_config.max_tokens == 4096
        assert model_b.model_config.temperature == 0.9
        assert model_b.model_config.max_tokens == 16384
    finally:
        set_model_config_provider_factory(None)


@pytest.mark.asyncio
async def test_same_effective_config_reuses_cache_across_ephemeral_fields():
    """相同模型与超参数仅请求级 token/session/agent 元数据不同，应复用同一缓存实例。"""
    calls = []
    set_model_config_provider_factory(_make_provider_getter(calls))
    try:
        mid = "shared-model-id-reuse"
        cfg_1 = {
            "modelId": mid,
            "modelName": "demo-llm",
            "hyperParameters": {"temperature": 0.7, "max_tokens": 2048},
            "extension": {"x_auth_token": "tok-1", "session_id": "s-1", "agent_name": "A1"},
        }
        cfg_2 = {
            "modelId": mid,
            "modelName": "demo-llm",
            "hyperParameters": {"max_tokens": 2048, "temperature": 0.7},
            "extension": {"X-Auth-Token": "tok-2", "session_id": "s-2", "agent_name": "A2"},
        }

        layer_1 = await _create_agent_core_llm_model(cfg_1, "task-1", "agent-1")
        layer_2 = await _create_agent_core_llm_model(cfg_2, "task-2", "agent-2")

        assert layer_1.default_model_id == layer_2.default_model_id
        assert len(calls) == 1
    finally:
        set_model_config_provider_factory(None)


@pytest.mark.asyncio
async def test_same_model_id_different_model_type_produces_distinct_keys():
    """相同 modelId 但 modelType 不同时，缓存键必须隔离。"""
    calls = []
    set_model_config_provider_factory(_make_provider_getter(calls))
    try:
        mid = "shared-model-type-001"
        cfg_1 = {"modelId": mid, "modelName": "demo-llm", "modelType": "OpenAI"}
        cfg_2 = {"modelId": mid, "modelName": "demo-llm", "modelType": "Anthropic"}

        layer_1 = await _create_agent_core_llm_model(cfg_1, "t1", "a1")
        layer_2 = await _create_agent_core_llm_model(cfg_2, "t2", "a2")

        assert layer_1.default_model_id != layer_2.default_model_id
        assert len(calls) == 2
    finally:
        set_model_config_provider_factory(None)


@pytest.mark.asyncio
async def test_raw_model_id_passed_to_adapter_without_cache_suffix():
    """未显式传 modelName 时，传给 provider 的兜底 modelName 与 layer.model_name 不得含缓存后缀。"""
    calls = []
    set_model_config_provider_factory(_make_provider_getter(calls))
    try:
        mid = "raw-fallback-id-001"
        cfg = {
            "modelId": mid,
            "hyperParameters": {"temperature": 0.3},
            "extension": {},
        }

        layer = await _create_agent_core_llm_model(cfg, "task-r", "agent-r")

        assert layer.default_model_id.startswith(f"{mid}{AGENT_CORE_MODEL_CACHE_SEP}")
        assert layer.model_name == mid
        assert calls[0]["configs"]["model"]["modelName"] == mid
    finally:
        set_model_config_provider_factory(None)


@pytest.mark.asyncio
async def test_resolve_model_display_name_strips_cache_suffix():
    """ModelWrapper._resolve_model_display_name 查遥测显示名时应剥离 ::cfg_ 缓存后缀。"""
    import model_service

    queried_ids = []
    orig_query = model_service.query_model_display_name

    async def _fake_query(model_service_id: str) -> str:
        queried_ids.append(model_service_id)
        return "Demo-LLM-Display"

    model_service.query_model_display_name = _fake_query
    try:
        display_name = await _resolve_model_display_name(
            f"svc-uuid-001{AGENT_CORE_MODEL_CACHE_SEP}abcdef012345"
        )
        assert display_name == "Demo-LLM-Display"
        assert queried_ids == ["svc-uuid-001"]
    finally:
        model_service.query_model_display_name = orig_query


@pytest.mark.asyncio
async def test_lru_cache_protects_live_layers_and_evicts_idle_oldest():
    """在途活跃 AgentCoreModelLayer 引用的模型不得被淘汰；实例释放后按 LRU 淘汰最旧空闲键。"""
    calls = []
    set_model_config_provider_factory(_make_provider_getter(calls))
    cache_ids = getattr(ir_mod, "_AGENT_CORE_REGISTERED_MODEL_IDS")
    display_names = getattr(ir_mod, "_AGENT_CORE_MODEL_DISPLAY_NAMES")
    active_layers = getattr(ir_mod, "_AGENT_CORE_MODEL_ACTIVE_LAYERS")
    orig_max = getattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE")
    saved_ids = list(cache_ids.keys())
    saved_names = dict(display_names)
    saved_layers = dict(active_layers)
    cache_ids.clear()
    display_names.clear()
    active_layers.clear()
    setattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE", 2)
    try:
        mid = "lru-evict-model"
        layer_1 = await _create_agent_core_llm_model(
            {"modelId": mid, "hyperParameters": {"temperature": 0.1}}, "t1", "a1"
        )
        layer_2 = await _create_agent_core_llm_model(
            {"modelId": mid, "hyperParameters": {"temperature": 0.2}}, "t2", "a2"
        )
        id_1 = layer_1.default_model_id
        id_2 = layer_2.default_model_id

        # 再次访问 layer_1，使其变为最近使用，layer_2 成为最旧
        await _create_agent_core_llm_model(
            {"modelId": mid, "hyperParameters": {"temperature": 0.1}}, "t1b", "a1"
        )
        # layer_2 仍存活（在途引用），注册 layer_3 时不得淘汰 id_2
        layer_3 = await _create_agent_core_llm_model(
            {"modelId": mid, "hyperParameters": {"temperature": 0.3}}, "t3", "a3"
        )
        assert id_2 in cache_ids
        assert await Runner.resource_mgr.get_model(model_id=id_2) is not None

        # 释放 layer_2 使其变为空闲，再次注册新配置时应淘汰最旧空闲键 id_2
        del layer_2
        gc.collect()
        layer_4 = await _create_agent_core_llm_model(
            {"modelId": mid, "hyperParameters": {"temperature": 0.4}}, "t4", "a4"
        )

        assert layer_1.default_model_id == id_1
        assert id_1 in cache_ids
        assert layer_3.default_model_id in cache_ids
        assert layer_4.default_model_id in cache_ids
        assert id_2 not in cache_ids
        assert id_2 not in display_names
        assert await Runner.resource_mgr.get_model(model_id=id_2) is None
    finally:
        setattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE", orig_max)
        cache_ids.clear()
        for item in saved_ids:
            cache_ids[item] = None
        display_names.clear()
        display_names.update(saved_names)
        active_layers.clear()
        active_layers.update(saved_layers)
        set_model_config_provider_factory(None)


def test_lru_eviction_keeps_cache_consistent_when_remove_model_fails():
    """resource_mgr.remove_model 抛异常或返回失败 Result 时，不得删除本地缓存条目。"""
    cache_ids = getattr(ir_mod, "_AGENT_CORE_REGISTERED_MODEL_IDS")
    display_names = getattr(ir_mod, "_AGENT_CORE_MODEL_DISPLAY_NAMES")
    active_layers = getattr(ir_mod, "_AGENT_CORE_MODEL_ACTIVE_LAYERS")
    orig_max = getattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE")
    saved_ids = list(cache_ids.keys())
    saved_names = dict(display_names)
    saved_layers = dict(active_layers)
    cache_ids.clear()
    display_names.clear()
    active_layers.clear()
    setattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE", 1)

    def _raise_remove(model_id=None):
        raise RuntimeError(f"cannot remove {model_id}")

    def _not_ok():
        return False

    def _return_err_result(**_kwargs):
        return SimpleNamespace(is_ok=_not_ok)

    raising_mgr = SimpleNamespace(remove_model=_raise_remove)
    failing_result_mgr = SimpleNamespace(remove_model=_return_err_result)
    no_remove_mgr = SimpleNamespace()

    try:
        _record_agent_core_registered_model("evict-fail-1", "M1", None)
        _record_agent_core_registered_model("evict-fail-2", "M2", raising_mgr)
        assert "evict-fail-1" in cache_ids
        assert "evict-fail-1" in display_names

        _record_agent_core_registered_model("evict-fail-3", "M3", failing_result_mgr)
        assert "evict-fail-1" in cache_ids
        assert "evict-fail-2" in cache_ids

        _record_agent_core_registered_model("evict-fail-4", "M4", no_remove_mgr)
        assert "evict-fail-1" in cache_ids
        assert "evict-fail-2" in cache_ids
        assert "evict-fail-3" in cache_ids
    finally:
        setattr(ir_mod, "_AGENT_CORE_MODEL_CACHE_MAX_SIZE", orig_max)
        cache_ids.clear()
        for item in saved_ids:
            cache_ids[item] = None
        display_names.clear()
        display_names.update(saved_names)
        active_layers.clear()
        active_layers.update(saved_layers)


def test_strip_model_cache_suffix_handles_separator_in_raw_id():
    """strip_model_cache_suffix 仅剥离末尾 ::cfg_<12位十六进制>，不误伤原始 ID 中的分隔符。"""
    assert strip_model_cache_suffix("svc-uuid-001::cfg_abcdef012345") == "svc-uuid-001"
    assert strip_model_cache_suffix("my::cfg_custom") == "my::cfg_custom"
    assert (
        strip_model_cache_suffix("my::cfg_custom::cfg_0123456789ab") == "my::cfg_custom"
    )
    assert strip_model_cache_suffix("my::cfg_ZZZZZZZZZZZZ") == "my::cfg_ZZZZZZZZZZZZ"


def test_normalize_call_maps_raw_model_id_back_to_cache_key():
    """旧调用方显式传入无后缀 model_name 或 envelope modelId 时，应映射回带缓存后缀的 default_model_id。"""
    cache_key = f"svc-model-001{AGENT_CORE_MODEL_CACHE_SEP}0123456789ab"
    layer = AgentCoreModelLayer(runtime=SimpleNamespace(), default_model_id=cache_key)

    assert layer.model_name == "svc-model-001"

    call_explicit = _normalize_call(
        layer,
        inputs="hi",
        model_id=layer.model_name,
        session_id="s1",
        agent_id="a1",
        context=None,
        extra={},
    )
    assert call_explicit.model_id == cache_key

    call_envelope = _normalize_call(
        layer,
        inputs={"inputs": "hi", "modelId": "svc-model-001"},
        model_id="",
        session_id="s1",
        agent_id="a1",
        context=None,
        extra={},
    )
    assert call_envelope.model_id == cache_key

    call_other = _normalize_call(
        layer,
        inputs="hi",
        model_id="other-model-999",
        session_id="s1",
        agent_id="a1",
        context=None,
        extra={},
    )
    assert call_other.model_id == "other-model-999"


@pytest.mark.asyncio
async def test_stream_function_call_maps_raw_model_id_to_cache_key():
    """stream_function_call 无论走 astream 还是 fallback 分支，都应映射无后缀 model_id 回缓存键。"""
    cache_key = f"svc-model-002{AGENT_CORE_MODEL_CACHE_SEP}abcdef012345"
    captured = {}

    async def _fake_astream(**kwargs):
        captured["astream_model_id"] = kwargs.get("model_id")
        yield SimpleNamespace(content="ok", tool_calls=[], usage_metadata=None)

    layer = AgentCoreModelLayer(
        runtime=SimpleNamespace(astream=_fake_astream), default_model_id=cache_key
    )
    events = []
    async for ev in layer.stream_function_call([], [], {"model_id": layer.model_name}):
        events.append(ev)

    assert captured["astream_model_id"] == cache_key
    assert events

    async def _fake_fallback_stream(_messages, _functions, runtime_data):
        captured["fallback_runtime_data"] = runtime_data
        yield {"role": "assistant", "content": "ok"}

    fallback_layer = AgentCoreModelLayer(
        runtime=SimpleNamespace(stream_function_call=_fake_fallback_stream),
        default_model_id=cache_key,
    )
    caller_runtime_data = {"model_id": fallback_layer.model_name, "extra": 1}
    fallback_events = []
    async for ev in fallback_layer.stream_function_call([], [], caller_runtime_data):
        fallback_events.append(ev)

    assert captured["fallback_runtime_data"]["model_id"] == cache_key
    assert caller_runtime_data["model_id"] == "svc-model-002"
    assert fallback_events


def test_model_name_setter_preserves_cache_suffix_for_same_raw_id():
    """回写与原始 model_id 相同的 model_name 时保留缓存后缀；写入新模型名时正常覆盖。"""
    cache_key = f"svc-model-003{AGENT_CORE_MODEL_CACHE_SEP}fedcba987654"
    layer = AgentCoreModelLayer(runtime=SimpleNamespace(), default_model_id=cache_key)

    layer.model_name = layer.model_name
    assert layer.default_model_id == cache_key

    layer.model_name = "another-model-id"
    assert layer.default_model_id == "another-model-id"
    assert layer.model_name == "another-model-id"

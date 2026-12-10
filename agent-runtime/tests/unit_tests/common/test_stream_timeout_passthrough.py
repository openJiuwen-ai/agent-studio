#!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""LLM 流式超时透传单元测试（#1823）。

openjiuwen ``Model.stream()`` 只从 ``ModelClientConfig`` 读
``stream_first_chunk_timeout`` / ``stream_idle_timeout``（core 默认 300s / 60s），
Studio 侧不传则部署配置无法调整，60s 的 idle 阈值会误杀长思考场景。

覆盖：
1. ``LLMSettings`` 的默认值 / 环境变量覆盖 / 0 = 关闭 / 空串按默认值 / 负数报错；
2. 各 ``ModelClientConfig`` 构造点把部署级值透传给 openjiuwen。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from agent_runtime.common.config import LLMSettings

FIRST_CHUNK = 111.0
IDLE = 222.0


def _llm_stub(**overrides):
    """部署级 LLM 设置桩（值刻意不同于 core 默认，便于识别是否真的透传）。"""
    base = SimpleNamespace(
        api_key="sk-placeholder",
        api_base="https://api.example.com/v1",
        model_name="stub-model",
        temperature=0.5,
        top_p=0.5,
        timeout=900.0,
        ssl_verify=False,
        stream_first_chunk_timeout=FIRST_CHUNK,
        stream_idle_timeout=IDLE,
    )
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


def _settings_stub(**overrides):
    return SimpleNamespace(llm=_llm_stub(**overrides))


def _model_info(**overrides):
    info = SimpleNamespace(
        model="stub-model",
        headers={"auth_id": "auth-1", "x_auth_token": "tok"},
        temperature=None,
        top_p=None,
        url="",
        api_key="",
    )
    for key, value in overrides.items():
        setattr(info, key, value)
    return info


def _ir_node():
    return {
        "configs": {
            "model": {
                "modelName": "stub-model",
                "hyperParameters": {},
                "extension": {"authId": "auth-1"},
            }
        }
    }


def _assert_stream_timeouts(client_config):
    assert client_config.stream_first_chunk_timeout == FIRST_CHUNK
    assert client_config.stream_idle_timeout == IDLE


class TestLLMSettingsStreamTimeout:
    """部署级配置：STREAM_FIRST_CHUNK_TIMEOUT / STREAM_IDLE_TIMEOUT。"""

    @staticmethod
    def _clear_env(monkeypatch):
        monkeypatch.delenv("STREAM_FIRST_CHUNK_TIMEOUT", raising=False)
        monkeypatch.delenv("STREAM_IDLE_TIMEOUT", raising=False)

    def test_defaults(self, monkeypatch):
        self._clear_env(monkeypatch)
        settings = LLMSettings()
        assert settings.stream_first_chunk_timeout == 300.0
        assert settings.stream_idle_timeout == 300.0

    @staticmethod
    def test_env_override(monkeypatch):
        monkeypatch.setenv("STREAM_FIRST_CHUNK_TIMEOUT", "45.5")
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "120")
        settings = LLMSettings()
        assert settings.stream_first_chunk_timeout == 45.5
        assert settings.stream_idle_timeout == 120.0

    @staticmethod
    def test_zero_disables_timeout(monkeypatch):
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "0")
        settings = LLMSettings()
        assert settings.stream_idle_timeout is None

    @staticmethod
    def test_empty_string_falls_back_to_default(monkeypatch):
        """K8s YAML 里空字符串 value: '' 不应导致启动失败。"""
        monkeypatch.setenv("STREAM_FIRST_CHUNK_TIMEOUT", "")
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "  ")
        settings = LLMSettings()
        assert settings.stream_first_chunk_timeout == 300.0
        assert settings.stream_idle_timeout == 300.0

    @staticmethod
    def test_negative_rejected(monkeypatch):
        """负值若漏到 ModelClientConfig（gt=0）会在首次建模时才炸，这里提前拦住。"""
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "-1")
        with pytest.raises(ValidationError):
            LLMSettings()


class TestModelProviders:
    """agent_runtime.common.model_providers 的 5 个构造点。"""

    @staticmethod
    def _patch(module, settings_stub):
        return patch.object(module, "settings", settings_stub)

    def test_env_var_provider(self):
        from agent_runtime.common import model_providers as mp

        with self._patch(mp, _settings_stub()):
            cfg = asyncio.run(mp.EnvVarModelConfigProvider().get_llm_config({}))
        _assert_stream_timeouts(cfg.model_client_config)

    def test_nl2_provider(self):
        from agent_runtime.common import model_providers as mp

        with self._patch(mp, _settings_stub()):
            cfg = asyncio.run(mp.Nl2ModelConfigProvider.get_llm_config(_model_info()))
        _assert_stream_timeouts(cfg.model_client_config)

    def test_prompt_optimize_provider(self):
        from agent_runtime.common import model_providers as mp

        with self._patch(mp, _settings_stub()):
            cfg = asyncio.run(mp.PromptOptimizeModelProvider.get_llm_config(_model_info()))
        _assert_stream_timeouts(cfg.model_client_config)

    def test_obs_provider(self):
        from agent_runtime.common import model_providers as mp

        with self._patch(mp, _settings_stub()):
            cfg = asyncio.run(mp.OBSModelConfigProvider().get_llm_config(_ir_node()))
        _assert_stream_timeouts(cfg.model_client_config)

    def test_ir_provider(self):
        from agent_runtime.common import model_providers as mp

        ctx = MagicMock()
        ctx.get.return_value = SimpleNamespace(headers={"X-Auth-Token": "tok"})
        with self._patch(mp, _settings_stub()), patch.object(mp, "_request_ctx", ctx):
            cfg = asyncio.run(mp.IRModelConfigProvider().get_llm_config(_ir_node()))
        _assert_stream_timeouts(cfg.model_client_config)

    def test_disabled_timeout_passed_as_none(self):
        from agent_runtime.common import model_providers as mp

        with self._patch(mp, _settings_stub(stream_idle_timeout=None)):
            cfg = asyncio.run(mp.EnvVarModelConfigProvider().get_llm_config({}))
        assert cfg.model_client_config.stream_idle_timeout is None
        assert cfg.model_client_config.stream_first_chunk_timeout == FIRST_CHUNK


class TestIrConfigModelConfig:
    """agent_runtime.ir_config.model_config 的 2 个构造点。"""

    @staticmethod
    def test_env_var_provider(monkeypatch):
        from agent_runtime.ir_config import model_config as mc

        monkeypatch.setenv("IR_LLM_API_KEY", "sk-test")
        with patch.object(mc, "settings", _settings_stub()):
            cfg = asyncio.run(mc.EnvVarModelConfigProvider().get_llm_config({}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_ir_provider():
        from agent_runtime.ir_config import model_config as mc

        ctx = MagicMock()
        ctx.get.return_value = SimpleNamespace(headers={"X-Auth-Token": "tok"})
        with patch.object(mc, "settings", _settings_stub()), patch.object(mc, "_request_ctx", ctx):
            cfg = asyncio.run(mc.IRModelConfigProvider().get_llm_config(_ir_node()))
        _assert_stream_timeouts(cfg.model_client_config)


class TestAdditionalQuestionsModelInvoker:
    """追问模型调用器（client_provider="studio" 薄配置）。"""

    @staticmethod
    def test_stream_timeouts_passed():
        from agent_runtime.additional_questions import model_invoker as mi

        model_config = SimpleNamespace(model_service_id="svc-1", auth_id="auth-1")
        model_cls = MagicMock()
        model_cls.return_value.invoke = AsyncMock(
            return_value=SimpleNamespace(content="ok")
        )
        with patch.object(mi, "settings", _settings_stub()), patch.object(mi, "Model", model_cls):
            asyncio.run(
                mi.AdditionalQuestionsModelInvoker().invoke(model_config, "q", {})
            )
        _assert_stream_timeouts(model_cls.call_args.kwargs["model_client_config"])


class TestLtmManager:
    """记忆库 LLM 配置（scope / engine 两处）。"""

    @staticmethod
    def _memory_stub():
        return SimpleNamespace(
            llm_model="mem-model",
            llm_base_url="https://mem.example.com/v1",
            llm_api_key="sk-mem",
            embedding_base_url="",
        )

    def test_scope_and_engine_config(self):
        from agent_runtime.memory.adapter import ltm_manager

        mem = self._memory_stub()
        settings_stub = SimpleNamespace(llm=_llm_stub(), memory=mem)
        with patch.object(ltm_manager, "settings", settings_stub):
            scope_cfg = ltm_manager.build_scope_config()
            # 白盒单测：直接验证模块级私有 helper 的透传（仓库既有惯例）
            engine_cfg = ltm_manager._build_engine_config(mem)  # pylint: disable=protected-access
        _assert_stream_timeouts(scope_cfg.model_client_cfg)
        _assert_stream_timeouts(engine_cfg.default_model_client_cfg)


class TestFlowExtractor:
    """Extractor：extension 直连与请求级 model_map 两条路径。"""

    @staticmethod
    def _extractor(**config_kwargs):
        from jiuwen.extension.workflow_node import flow_extractor as fe

        extractor = fe.Extractor.__new__(fe.Extractor)
        extractor.extractor_config = fe.ExtractorConfig(
            model_name="stub-model", model_type="openai", **config_kwargs
        )
        return fe, extractor

    @staticmethod
    def _run(fe, extractor, settings_stub, model_map=None):
        model_cls = MagicMock()
        with patch.object(fe, "settings", settings_stub), patch.object(fe, "Model", model_cls), \
                patch("agent_runtime.common.trace_compat.build_traced_model", lambda model, **kw: model), \
                patch("agent_runtime.common.trace_compat.resolve_trace_identity", lambda *a, **kw: {}):
            # 白盒单测：直接调用内部方法验证 ModelClientConfig 构造（仓库既有惯例）
            extractor._create_llm_instance(model_map=model_map)  # pylint: disable=protected-access
        return model_cls.call_args.args[0]

    def test_extension_path(self):
        fe, extractor = self._extractor(
            extension={"api_key": "sk-ext", "api_base": "https://ext.example.com/v1"}
        )
        _assert_stream_timeouts(self._run(fe, extractor, _settings_stub()))

    def test_model_map_path_fills_deployment_defaults(self):
        fe, extractor = self._extractor()
        model_map = {
            "stub-model": {
                "client_provider": "openai",
                "api_key": "sk-map",
                "api_base": "https://map.example.com/v1",
            }
        }
        client_config = self._run(fe, extractor, _settings_stub(), model_map=model_map)
        _assert_stream_timeouts(client_config)

    def test_model_map_explicit_values_win(self):
        fe, extractor = self._extractor()
        model_map = {
            "stub-model": {
                "client_provider": "openai",
                "api_key": "sk-map",
                "api_base": "https://map.example.com/v1",
                "stream_idle_timeout": 45.0,
            }
        }
        client_config = self._run(fe, extractor, _settings_stub(), model_map=model_map)
        assert client_config.stream_idle_timeout == 45.0
        assert client_config.stream_first_chunk_timeout == FIRST_CHUNK


class TestFlowAgent:
    """FlowAgent：llm_config.model_client_config 字典构造。"""

    @staticmethod
    def _build(mc, settings_stub):
        from jiuwen.extension.workflow_node import flow_agent as fa

        stub = SimpleNamespace(
            _config=fa.FlowAgentConfig(
                llm_config={"model_client_config": mc},
                streaming=True,
                chat_history_max_turn=0,
                max_iteration=3,
                system_prompt="",
            )
        )
        with patch.object(fa, "settings", settings_stub):
            # 白盒单测：直接调用内部方法验证 ModelClientConfig 构造（仓库既有惯例）
            react_config = fa.FlowAgent._build_react_config(stub)  # pylint: disable=protected-access
            return react_config.model_client_config

    def test_defaults_from_settings(self):
        client_config = self._build(
            {
                "client_provider": "openai",
                "api_key": "sk-agent",
                "api_base": "https://agent.example.com/v1",
            },
            _settings_stub(),
        )
        _assert_stream_timeouts(client_config)

    def test_explicit_values_win(self):
        client_config = self._build(
            {
                "client_provider": "openai",
                "api_key": "sk-agent",
                "api_base": "https://agent.example.com/v1",
                "stream_first_chunk_timeout": 30.0,
                "stream_idle_timeout": 90.0,
            },
            _settings_stub(),
        )
        assert client_config.stream_first_chunk_timeout == 30.0
        assert client_config.stream_idle_timeout == 90.0

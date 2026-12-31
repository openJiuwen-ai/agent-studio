# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""LLM 流式超时透传单元测试（#1823，agent_builder 侧）。

openjiuwen ``Model.stream()`` 只从 ``ModelClientConfig`` 读
``stream_first_chunk_timeout`` / ``stream_idle_timeout``（core 默认 300s / 60s），
不传则部署配置无法调整，60s 的 idle 阈值会误杀长思考场景。

覆盖：config_bridge.LLMSettings 的取值语义 + model_bridge 全部构造点的透传。
"""

import pytest
from pydantic import ValidationError

from agent_builder.adapter import model_bridge
from agent_builder.adapter.config_bridge import LLMSettings, ModelConfigStrategyType, settings

FIRST_CHUNK = 111.0
IDLE = 222.0


class _ModelInfo:
    """Minimal stand-in for agent_builder.prompt.common.config.LLMModelInfo."""

    def __init__(self, model, headers=None, temperature=None, top_p=None, url="", api_key=""):
        self.model = model
        self.headers = headers or {}
        self.temperature = temperature
        self.top_p = top_p
        self.url = url
        self.api_key = api_key


@pytest.fixture
def stream_timeouts(monkeypatch):
    """把部署级流式超时设成与 core 默认不同的值，便于识别是否真的透传。"""
    monkeypatch.setattr(settings.llm, "stream_first_chunk_timeout", FIRST_CHUNK)
    monkeypatch.setattr(settings.llm, "stream_idle_timeout", IDLE)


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
        llm = LLMSettings()
        assert llm.stream_first_chunk_timeout == 300.0
        assert llm.stream_idle_timeout == 300.0

    @staticmethod
    def test_env_override(monkeypatch):
        monkeypatch.setenv("STREAM_FIRST_CHUNK_TIMEOUT", "45.5")
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "120")
        llm = LLMSettings()
        assert llm.stream_first_chunk_timeout == 45.5
        assert llm.stream_idle_timeout == 120.0

    @staticmethod
    def test_zero_disables_timeout(monkeypatch):
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "0")
        assert LLMSettings().stream_idle_timeout is None

    @staticmethod
    def test_empty_string_falls_back_to_default(monkeypatch):
        monkeypatch.setenv("STREAM_FIRST_CHUNK_TIMEOUT", "")
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "  ")
        llm = LLMSettings()
        assert llm.stream_first_chunk_timeout == 300.0
        assert llm.stream_idle_timeout == 300.0

    @staticmethod
    def test_negative_rejected(monkeypatch):
        monkeypatch.setenv("STREAM_IDLE_TIMEOUT", "-1")
        with pytest.raises(ValidationError):
            LLMSettings()


class TestModelBridgePassthrough:
    """model_bridge 的 7 个 ModelClientConfig 构造点。"""

    @staticmethod
    def test_studio_client_config(stream_timeouts):
        # 白盒单测：直接验证模块级私有 helper 的透传（仓库既有惯例）
        cfg = model_bridge._build_studio_client_config(  # pylint: disable=protected-access
            _ModelInfo("msid", {"auth_id": "a1"})
        )
        _assert_stream_timeouts(cfg)

    @staticmethod
    def test_env_var_provider(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "api_base", "https://env.example.com/v1")
        cfg = model_bridge.EnvVarModelConfigProvider().get_llm_config({})
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_nl2_ir(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.IR)
        monkeypatch.setattr(settings.llm, "api_base", "http://model-gateway:8080/v1/agent-builder")
        cfg = model_bridge.Nl2ModelConfigProvider.get_llm_config(_ModelInfo("msid", {"auth_id": "a1"}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_nl2_obs(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.OBS)
        cfg = model_bridge.Nl2ModelConfigProvider.get_llm_config(_ModelInfo("msid", {"auth_id": "a1"}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_nl2_env(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.ENV)
        monkeypatch.setenv("IR_LLM_API_BASE", "https://env.example.com")
        cfg = model_bridge.Nl2ModelConfigProvider.get_llm_config(_ModelInfo("my-model", {}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_prompt_optimize_ir(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.IR)
        monkeypatch.setattr(settings.llm, "api_base", "http://model-gateway:8080/v1/agent-builder")
        cfg = model_bridge.PromptOptimizeModelProvider.get_llm_config(_ModelInfo("msid", {"auth_id": "a1"}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_prompt_optimize_obs(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.OBS)
        cfg = model_bridge.PromptOptimizeModelProvider.get_llm_config(_ModelInfo("msid", {"auth_id": "a1"}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_prompt_optimize_env(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "model_config_strategy", ModelConfigStrategyType.ENV)
        monkeypatch.setenv("IR_LLM_API_BASE", "https://env.example.com")
        cfg = model_bridge.PromptOptimizeModelProvider.get_llm_config(_ModelInfo("my-model", {}))
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_ir_provider(stream_timeouts, monkeypatch):
        monkeypatch.setattr(settings.llm, "api_base", "https://env.example.com/v1")
        ir_node = {
            "configs": {
                "model": {
                    "modelName": "stub-model",
                    "hyperParameters": {},
                    "extension": {"authId": "a1"},
                }
            }
        }
        cfg = model_bridge.IRModelConfigProvider().get_llm_config(ir_node)
        _assert_stream_timeouts(cfg.model_client_config)

    @staticmethod
    def test_disabled_timeout_passed_as_none(monkeypatch):
        monkeypatch.setattr(settings.llm, "api_base", "https://env.example.com/v1")
        monkeypatch.setattr(settings.llm, "stream_first_chunk_timeout", FIRST_CHUNK)
        monkeypatch.setattr(settings.llm, "stream_idle_timeout", None)
        cfg = model_bridge.EnvVarModelConfigProvider().get_llm_config({})
        assert cfg.model_client_config.stream_idle_timeout is None
        assert cfg.model_client_config.stream_first_chunk_timeout == FIRST_CHUNK

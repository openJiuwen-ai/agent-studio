#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""Server lifespan unit tests — LOCAL and SANDBOX SysOperation registration."""

import sys
from unittest.mock import MagicMock, patch, AsyncMock
from pydantic import BaseModel
from typing import Optional, Dict, Any

# agent_builder.app triggers SSL context creation at import time (reads YAML
# config and tries to create an SSLContext with None certs). Pre-populate
# sys.modules so the real module is never imported during these tests.
#
# The real agent_builder.app exposes a Flask app, which server.instance_app()
# mounts via WSGIMiddleware (not app.include_router). The stub must preserve
# that contract: if `app` is left as a MagicMock, instance_app() falls into the
# app.include_router() branch and FastAPI's `assert not router._contains_router`
# guard trips because `mock._contains_router(...)` returns a truthy MagicMock
# ("Cannot include an APIRouter instance that already includes this router").
if "agent_builder.app" not in sys.modules:
    from flask import Flask as _Flask
    _stub_mod = MagicMock()
    _stub_mod.app = _Flask(__name__)
    sys.modules["agent_builder.app"] = _stub_mod

# agent_builder.nl_to_agent.nl2 is imported by orchestration.py at module level.
# N2LRequestBody is used as a FastAPI body parameter type, so it MUST be a real
# Pydantic model — a MagicMock causes FastAPI's schema generation to fail.
# _n2l_json_wapper and _chat are only called at runtime, so MagicMock stubs suffice.
if "agent_builder.nl_to_agent.nl2" not in sys.modules:

    class _StubN2LResource(BaseModel):
        plugins: Optional[Dict[str, Any]] = None
        workflows: Optional[Dict[str, Any]] = None
        knowledge_base: Optional[Dict[str, Any]] = None

    class _StubN2LModel(BaseModel):
        modelName: Optional[str] = None
        modelExplicitName: Optional[str] = None
        extension: Optional[Dict[str, Any]] = None
        modelType: Optional[str] = None
        modelInterfaceProtocol: Optional[str] = None

    class _StubN2LRequestBody(BaseModel):
        query: str
        model: Optional[_StubN2LModel] = None
        resource: Optional[_StubN2LResource] = None
        conversationId: Optional[str] = None

    _nl2_stub = MagicMock()
    _nl2_stub.N2LRequestBody = _StubN2LRequestBody
    _nl2_stub._n2l_json_wapper = MagicMock()
    _nl2_stub._chat = MagicMock()
    sys.modules["agent_builder.nl_to_agent.nl2"] = _nl2_stub
    _nl_to_agent_stub = MagicMock()
    _nl_to_agent_stub.nl2 = _nl2_stub
    sys.modules["agent_builder.nl_to_agent"] = _nl_to_agent_stub

import pytest
from openjiuwen.core.sys_operation import OperationMode


class TestServerLifespanLocalSysOp:
    @staticmethod
    def test_registers_local_sys_op_when_not_exists():
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = None
        mock_add_result = MagicMock()
        mock_add_result.is_ok.return_value = True
        mock_resource_mgr.add_sys_operation.return_value = mock_add_result

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"):

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            mock_resource_mgr.get_sys_operation.assert_any_call("flow_code_sys_op")
            mock_resource_mgr.add_sys_operation.assert_called_once()
            card = mock_resource_mgr.add_sys_operation.call_args[0][0]
            assert card.id == "flow_code_sys_op"
            assert card.mode == OperationMode.LOCAL

    @staticmethod
    def test_skips_local_sys_op_when_already_registered():
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()
        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"):

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            mock_resource_mgr.add_sys_operation.assert_not_called()


class TestServerLifespanSandboxSysOp:
    @staticmethod
    def test_no_sandbox_when_server_empty():
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()

        def get_sys_op_side_effect(op_id):
            if op_id == "flow_code_sys_op":
                return MagicMock()
            return None

        mock_resource_mgr.get_sys_operation.side_effect = get_sys_op_side_effect
        mock_add_result = MagicMock()
        mock_add_result.is_ok.return_value = True
        mock_resource_mgr.add_sys_operation.return_value = mock_add_result

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"):

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            sandbox_calls = [
                call for call in mock_resource_mgr.add_sys_operation.call_args_list
                if "sandbox" in str(call)
            ]
            assert len(sandbox_calls) == 0

    @staticmethod
    def test_registers_sandbox_when_server_configured():
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()

        def get_sys_op_side_effect(op_id):
            return None

        mock_resource_mgr.get_sys_operation.side_effect = get_sys_op_side_effect
        mock_add_result = MagicMock()
        mock_add_result.is_ok.return_value = True
        mock_resource_mgr.add_sys_operation.return_value = mock_add_result

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = "http://172.23.10.84:9090"
        mock_settings.security_sandbox.sandbox_type = "aio"
        mock_settings.security_sandbox.scope = "system"
        mock_settings.security_sandbox.idle_ttl_seconds = 600
        mock_settings.security_sandbox.timeout_seconds = 300
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"):

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            assert mock_resource_mgr.add_sys_operation.call_count == 2
            sandbox_card = mock_resource_mgr.add_sys_operation.call_args_list[1][0][0]
            assert sandbox_card.id == "flow_code_sandbox_sys_op"
            assert sandbox_card.mode == OperationMode.SANDBOX

    @staticmethod
    def test_sandbox_scope_session():
        from agent_runtime.serve.server import lifespan
        from openjiuwen.core.sys_operation.config import ContainerScope
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = None
        mock_add_result = MagicMock()
        mock_add_result.is_ok.return_value = True
        mock_resource_mgr.add_sys_operation.return_value = mock_add_result

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = "http://172.23.10.84:9090"
        mock_settings.security_sandbox.sandbox_type = "aio"
        mock_settings.security_sandbox.scope = "session"
        mock_settings.security_sandbox.idle_ttl_seconds = 600
        mock_settings.security_sandbox.timeout_seconds = 300
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"):

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            sandbox_card = mock_resource_mgr.add_sys_operation.call_args_list[1][0][0]
            assert sandbox_card.gateway_config.isolation.container_scope == ContainerScope.SESSION

    @staticmethod
    def test_sandbox_registration_failure_logs_error():
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = None

        def add_sys_op_side_effect(card):
            if card.mode == OperationMode.SANDBOX:
                result = MagicMock()
                result.is_ok.return_value = False
                return result
            result = MagicMock()
            result.is_ok.return_value = True
            return result

        mock_resource_mgr.add_sys_operation.side_effect = add_sys_op_side_effect

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = "http://172.23.10.84:9090"
        mock_settings.security_sandbox.sandbox_type = "aio"
        mock_settings.security_sandbox.scope = "system"
        mock_settings.security_sandbox.idle_ttl_seconds = 600
        mock_settings.security_sandbox.timeout_seconds = 300
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.logger") as mock_logger:

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            error_calls = [
                call for call in mock_logger.error.call_args_list
                if "sandbox" in str(call).lower()
            ]
            assert len(error_calls) > 0


class TestServerLifespanCancelSubscriber:
    @staticmethod
    def _run_lifespan_with_registry(mock_registry):
        """公共骨架：mock 全依赖，跑一遍 lifespan 启停，返回无异常。"""
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()
        mock_settings = MagicMock()
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"
        mock_settings.server.docs_enabled = False  # 阻断 openapi 归档（mock app 无法 dump，60022377 引入该调用）

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        mock_s3_provider = MagicMock()
        mock_s3_provider.initialize = AsyncMock()
        mock_s3_provider.close = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls, \
             patch("agent_runtime.serve.server.get_execution_registry", return_value=mock_registry):

            mock_s3_cls.instance.return_value = mock_s3_provider

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    # mock 环境下 startup 的 await 全部立即完成、事件循环无调度点，
                    # 订阅协程（create_task 产物）需要一次真实挂起才会启动（真实环境
                    # startup 有 Redis/S3 等耗时 await，不存在此问题）
                    await asyncio.sleep(0)

            asyncio.run(run_lifespan())

    @staticmethod
    def test_subscribe_runtime_cancel_started_on_startup():
        """Redis init 通过后启动 runtime:cancel 广播订阅任务（REQ-2026-002）。"""
        mock_registry = MagicMock()
        mock_registry.subscribe_runtime_cancel = AsyncMock()
        TestServerLifespanCancelSubscriber._run_lifespan_with_registry(mock_registry)
        mock_registry.subscribe_runtime_cancel.assert_called_once()

    @staticmethod
    def test_subscribe_task_cancelled_on_shutdown_not_fatal():
        """shutdown 时取消订阅任务；订阅协程异常不阻断停机（fire-and-forget 语义）。"""
        mock_registry = MagicMock()
        cancelled = {"flag": False}

        async def _hanging_subscribe():
            import asyncio
            try:
                await asyncio.Event().wait()  # 永不完成，只能被 cancel
            except asyncio.CancelledError:
                cancelled["flag"] = True  # 证明 lifespan shutdown 确实 cancel 了订阅 task
                raise

        mock_registry.subscribe_runtime_cancel = _hanging_subscribe
        TestServerLifespanCancelSubscriber._run_lifespan_with_registry(mock_registry)
        assert cancelled["flag"] is True, "lifespan shutdown 应 cancel 订阅任务"
        # 走完 lifespan 无异常即通过（cancel + await CancelledError 被 finally 吞掉）


class TestServerLifespanS3Init:
    @staticmethod
    def test_initializes_s3_storage_provider():
        """lifespan calls S3StorageProvider.initialize() on startup"""
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()
        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        mock_s3_provider = MagicMock()
        mock_s3_provider.initialize = AsyncMock()
        mock_s3_provider.close = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls:

            mock_s3_cls.instance.return_value = mock_s3_provider

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            mock_s3_cls.instance.assert_called()
            mock_s3_provider.initialize.assert_awaited_once()
            mock_s3_provider.close.assert_awaited_once()

    @staticmethod
    def test_s3_init_failure_does_not_crash_lifespan():
        """If S3 initialize() fails, lifespan still completes"""
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()
        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"

        # Phase 2 接线：启动段走 Redis Provider 适配层（init_redis_provider 返回
        # 注入用客户端）；RedisClientManager 仅剩停机关闭面（close）
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()

        mock_checkpointer = AsyncMock()

        mock_s3_provider = MagicMock()
        mock_s3_provider.initialize = AsyncMock(side_effect=Exception("S3 unavailable"))
        mock_s3_provider.close = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", AsyncMock(return_value=mock_redis_client)), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls:

            mock_s3_cls.instance.return_value = mock_s3_provider

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            # Should not raise
            asyncio.run(run_lifespan())

            mock_s3_provider.initialize.assert_awaited_once()
            # close() should still be called in finally block
            mock_s3_provider.close.assert_awaited_once()


class TestServerLifespanLogLevels:
    """日志级别由 settings 驱动，不再硬编码。

    performance 原先硬编码 WARNING，导致 performance_logger.info 的性能埋点
    （workflow_cache|hit/miss 等）无法通过配置打开。
    """

    @staticmethod
    def _run_lifespan_capturing_log_config(performance_level):
        """跑一遍 lifespan，返回传给 configure_log_config 的配置字典。"""
        from agent_runtime.serve.server import lifespan
        from fastapi import FastAPI

        mock_app = MagicMock(spec=FastAPI)

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"
        mock_settings.workflow_log.graph_level = "WARNING"
        mock_settings.workflow_log.llm_level = "WARNING"
        # 主线实现读 settings.server.performance_log_level（PR 版的
        # workflow_log.performance_level 键已随 server.py 冲突取主线而废弃）
        mock_settings.server.performance_log_level = performance_level

        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)

        mock_checkpointer = AsyncMock()

        mock_s3_provider = MagicMock()
        mock_s3_provider.initialize = AsyncMock()
        mock_s3_provider.close = AsyncMock()

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch(
                 # 主线 Redis SPI 路径：lifespan 经 init_redis_provider 装配
                 # （原 RedisClientManager.get_instance 的 mock 已不覆盖该路径）
                 "agent_runtime.serve.server.init_redis_provider",
                 new=AsyncMock(return_value=mock_redis_client),
             ), \
             patch("agent_runtime.serve.server.configure_log_config") as mock_log_config, \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls:

            mock_s3_cls.instance.return_value = mock_s3_provider

            import asyncio

            async def run_lifespan():
                async with lifespan(mock_app):
                    pass

            asyncio.run(run_lifespan())

            return mock_log_config.call_args[0][0]

    @staticmethod
    def test_performance_level_comes_from_settings():
        config = TestServerLifespanLogLevels._run_lifespan_capturing_log_config("INFO")
        assert config["loggers"]["performance"]["level"] == "INFO"

    @staticmethod
    def test_performance_level_defaults_silent():
        config = TestServerLifespanLogLevels._run_lifespan_capturing_log_config("WARNING")
        assert config["loggers"]["performance"]["level"] == "WARNING"

    @staticmethod
    def test_level_is_upper_cased():
        """env 里写小写也应归一，避免 openjiuwen 级别解析失败回退默认值。"""
        config = TestServerLifespanLogLevels._run_lifespan_capturing_log_config("info")
        assert config["loggers"]["performance"]["level"] == "INFO"


class TestServerLifespanCodeThreadPool:
    @staticmethod
    def _build_mocks(local_exec_mode: str):
        from fastapi import FastAPI

        app = FastAPI()

        mock_resource_mgr = MagicMock()
        mock_resource_mgr.get_sys_operation.return_value = MagicMock()

        mock_settings = MagicMock()
        mock_settings.server.docs_enabled = False
        mock_settings.security_sandbox.server = ""
        mock_settings.workflow_log.level = "INFO"
        mock_settings.workflow_log.graph_level = "INFO"
        mock_settings.workflow_log.llm_level = "INFO"
        mock_settings.workflow_log.performance_level = "WARNING"
        mock_settings.checkpointer.fast_checkpointer_enabled = False
        mock_settings.code_execution.local_exec_mode = local_exec_mode

        mock_redis_mgr = MagicMock()
        mock_redis_mgr.close = AsyncMock()
        mock_redis_mgr.is_initialized = True
        mock_redis_client = AsyncMock()
        mock_redis_client.ping = AsyncMock(return_value=True)
        mock_redis_mgr.get_client.return_value = mock_redis_client

        mock_s3_provider = MagicMock()
        mock_s3_provider.initialize = AsyncMock()
        mock_s3_provider.close = AsyncMock()

        return app, mock_resource_mgr, mock_settings, mock_redis_mgr, mock_s3_provider

    @staticmethod
    def test_starts_and_stops_pool_when_threadpool_mode(monkeypatch):
        import asyncio

        from agent_runtime.extension.workflow_node.code_runner.threadpool_manager import (
            CodeThreadPool,
            get_pool,
        )
        from agent_runtime.serve.server import lifespan

        monkeypatch.setenv("CODE_THREADPOOL_WORKERS", "2")
        monkeypatch.setenv("CODE_THREADPOOL_QUEUE_SIZE", "4")
        app, mock_resource_mgr, mock_settings, mock_redis_mgr, mock_s3_provider = (
            TestServerLifespanCodeThreadPool._build_mocks("threadpool")
        )
        mock_checkpointer = AsyncMock()
        mock_redis_provider = AsyncMock(
            return_value=mock_redis_mgr.get_client.return_value
        )

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", mock_redis_provider), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls:
            mock_s3_cls.instance.return_value = mock_s3_provider

            async def run_lifespan():
                async with lifespan(app):
                    pool = app.state.code_threadpool
                    assert isinstance(pool, CodeThreadPool)
                    assert get_pool() is pool
                    assert pool.config.workers == 2
                    assert pool.config.queue_size == 4
                    assert not pool.closed
                assert app.state.code_threadpool is None
                with pytest.raises(RuntimeError, match="CODE_POOL_UNAVAILABLE"):
                    get_pool()

            asyncio.run(run_lifespan())

    @staticmethod
    @pytest.mark.parametrize("mode", ["inprocess", "subprocess"])
    def test_does_not_start_pool_for_legacy_modes(mode):
        import asyncio

        from agent_runtime.extension.workflow_node.code_runner.threadpool_manager import (
            get_pool,
        )
        from agent_runtime.serve.server import lifespan

        app, mock_resource_mgr, mock_settings, mock_redis_mgr, mock_s3_provider = (
            TestServerLifespanCodeThreadPool._build_mocks(mode)
        )
        mock_checkpointer = AsyncMock()
        mock_redis_provider = AsyncMock(
            return_value=mock_redis_mgr.get_client.return_value
        )

        with patch("agent_runtime.serve.server.settings", mock_settings), \
             patch("agent_runtime.serve.server.Runner.resource_mgr", mock_resource_mgr), \
             patch("agent_runtime.serve.server.RedisClientManager.get_instance", return_value=mock_redis_mgr), \
             patch("agent_runtime.serve.server.init_redis_provider", mock_redis_provider), \
             patch("agent_runtime.serve.server.configure_log_config"), \
             patch("agent_runtime.serve.server.CheckpointerFactory.create", return_value=mock_checkpointer), \
             patch("agent_runtime.serve.server.CheckpointerFactory.set_default_checkpointer"), \
             patch("agent_runtime.serve.server.build_redis_checkpointer_config"), \
             patch("agent_runtime.serve.server.S3StorageProvider") as mock_s3_cls, \
             patch(
                 "agent_runtime.extension.workflow_node.code_runner.threadpool_manager.start_pool"
             ) as mock_start_pool:
            mock_s3_cls.instance.return_value = mock_s3_provider

            async def run_lifespan():
                async with lifespan(app):
                    mock_start_pool.assert_not_called()
                    assert not hasattr(app.state, "code_threadpool")
                    with pytest.raises(RuntimeError, match="CODE_POOL_UNAVAILABLE"):
                        get_pool()

            asyncio.run(run_lifespan())

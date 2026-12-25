# -*- coding: UTF-8 -*-
# pylint: disable=protected-access  # 单测需直接验证内部 keepalive 选项构造
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""ClusterPubSubSubscriber 单测：节点轮换 / 连接参数 / 连接生命周期 / Capability 接线。

背景（同步 hotfix !2628 到 v0.2.2 架构）：redis-py < 8.0.0 的异步
RedisCluster 无 pubsub()，集群订阅须走单节点普通连接；PUBLISH 在集群内
广播到所有节点。创建连接不设 socket_timeout（pubsub 为阻塞长连接），
每次创建推进节点游标，重连重试自动切到下一节点。
"""

from __future__ import annotations

import asyncio

import pytest
import redis.exceptions as redis_exc

import redis_native.connection as connection_module
import redis_native.provider as provider_module
from redis_native.capabilities.pubsub import NativePubSubCapability
from redis_native.connection import ClusterPubSubSubscriber
from redis_native.provider import NativeRedisProvider

from redis_spi.config import RedisMode, RedisProviderSettings
from redis_spi.exceptions import RedisConfigError, RedisConnectionError

from redis_native_test_fakes import FakePubSub, FakeRedisClient


def make_settings(**overrides) -> RedisProviderSettings:
    return RedisProviderSettings(_env_file=None, **overrides)


@pytest.fixture
def built_clients(monkeypatch):
    """捕获 ClusterPubSubSubscriber 创建的每个单节点客户端及构造参数。"""
    record: list[tuple[object, dict]] = []

    class _FakeRedis:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.pubsub_obj = FakePubSub()
            self.aclosed = 0
            record.append((self, kwargs))

        def pubsub(self, **kwargs):
            return self.pubsub_obj

        async def aclose(self):
            self.aclosed += 1

    monkeypatch.setattr(connection_module, "Redis", _FakeRedis)
    return record


class TestClusterPubSubSubscriber:
    @staticmethod
    def test_rotates_nodes_and_builds_single_node_client(built_clients):
        settings = make_settings(
            mode=RedisMode.CLUSTER,
            cluster_nodes="h1:7000, h2",
            password="secret",
            socket_timeout=5.0,
            socket_connect_timeout=3.0,
            text_mode=True,
        )
        subscriber = ClusterPubSubSubscriber(settings)

        pubsub1, close1 = subscriber.create_pubsub()
        pubsub2, _close2 = subscriber.create_pubsub()
        pubsub3, _close3 = subscriber.create_pubsub()

        assert len(built_clients) == 3
        hosts_ports = [(kw["host"], kw["port"]) for _c, kw in built_clients]
        assert hosts_ports == [("h1", 7000), ("h2", 6379), ("h1", 7000)]
        # 显式关闭读超时（阻塞长连接不能被 redis-py 默认 5s 读超时截断）
        for _client, kwargs in built_clients:
            assert kwargs["socket_timeout"] is None
            assert kwargs["socket_connect_timeout"] == 3.0
            assert kwargs["password"] == "secret"
            assert kwargs["decode_responses"] is True
            assert kwargs["db"] == 0
            # 半开连接探活：TCP keepalive 开启
            assert kwargs["socket_keepalive"] is True
        assert pubsub1 is built_clients[0][0].pubsub_obj
        assert pubsub2 is built_clients[1][0].pubsub_obj
        assert pubsub3 is built_clients[2][0].pubsub_obj

        asyncio.run(close1())
        assert built_clients[0][0].aclosed == 1
        asyncio.run(subscriber.aclose())
        assert built_clients[1][0].aclosed == 1
        assert built_clients[2][0].aclosed == 1
        # 幂等：再次关闭无新增调用
        asyncio.run(subscriber.aclose())
        assert [c[0].aclosed for c in built_clients] == [1, 1, 1]

    @staticmethod
    def test_socket_keepalive_options_linux_bounded(monkeypatch):
        """Linux 下启用 60s/15s/3 次 keepalive 探测（约 105s 发现半开连接）。"""
        from types import SimpleNamespace

        fake_socket = SimpleNamespace(
            SOL_TCP=6, TCP_KEEPIDLE=4, TCP_KEEPINTVL=5, TCP_KEEPCNT=6
        )
        monkeypatch.setattr(connection_module, "socket", fake_socket)
        assert connection_module._socket_keepalive_options() == {
            4: 60,
            5: 15,
            6: 3,
        }

    @staticmethod
    def test_socket_keepalive_options_without_sol_tcp(monkeypatch):
        """无 SOL_TCP 平台（如 Windows）不注入 TCP_KEEP* 选项，仅保留系统默认。"""
        from types import SimpleNamespace

        monkeypatch.setattr(connection_module, "socket", SimpleNamespace())
        assert connection_module._socket_keepalive_options() == {}

    @staticmethod
    def test_ssl_params_passed(built_clients):
        settings = make_settings(
            mode=RedisMode.CLUSTER,
            cluster_nodes="h1:7000",
            ssl_enabled=True,
            ssl_ca_cert="/ca.pem",
        )
        ClusterPubSubSubscriber(settings).create_pubsub()
        _client, kwargs = built_clients[0]
        assert kwargs["ssl"] is True
        assert kwargs["ssl_ca_certs"] == "/ca.pem"

    @staticmethod
    def test_invalid_cluster_nodes_raise_config_error():
        subscriber = ClusterPubSubSubscriber(
            make_settings(mode=RedisMode.CLUSTER, cluster_nodes="")
        )
        with pytest.raises(RedisConfigError):
            subscriber.create_pubsub()

    @staticmethod
    def test_aclose_closes_all_and_raises_first_error(monkeypatch):
        clients: list[object] = []

        class _FakeRedis:
            def __init__(self, **kwargs):
                self.port = kwargs["port"]
                self.aclosed = 0
                self.pubsub_obj = FakePubSub()
                clients.append(self)

            def pubsub(self, **kwargs):
                return self.pubsub_obj

            async def aclose(self):
                self.aclosed += 1
                if self.port == 7000:
                    raise redis_exc.ConnectionError("down")

        monkeypatch.setattr(connection_module, "Redis", _FakeRedis)
        subscriber = ClusterPubSubSubscriber(
            make_settings(mode=RedisMode.CLUSTER, cluster_nodes="h1:7000,h2:7001")
        )
        subscriber.create_pubsub()
        subscriber.create_pubsub()
        with pytest.raises(redis_exc.ConnectionError):
            asyncio.run(subscriber.aclose())
        assert [c.aclosed for c in clients] == [1, 1]
        # 失败后连接已从待关闭集合移除，再次 aclose 幂等不重试
        asyncio.run(subscriber.aclose())
        assert [c.aclosed for c in clients] == [1, 1]


class TestPubSubCapabilityClusterWiring:
    @staticmethod
    def test_capability_uses_create_pubsub_and_closes_owner():
        main = FakeRedisClient()
        pubsub_obj = FakePubSub()
        closed = []

        class _ClusterSubscriber:
            def __init__(self, pubsub):
                self._pubsub = pubsub

            def create_pubsub(self):
                async def _close_client():
                    closed.append(True)
                return self._pubsub, _close_client

        cap = NativePubSubCapability(main, _ClusterSubscriber(pubsub_obj))
        handle = cap.pubsub()
        asyncio.run(handle.aclose())
        assert closed == [True]

    @staticmethod
    def test_capability_closes_owner_when_pubsub_close_fails():
        main = FakeRedisClient()
        closed = []
        pubsub_obj = FakePubSub(aclose_error=redis_exc.ConnectionError("pubsub down"))

        class _ClusterSubscriber:
            def __init__(self, pubsub):
                self._pubsub = pubsub

            def create_pubsub(self):
                async def _close_client():
                    closed.append(True)
                return self._pubsub, _close_client

        cap = NativePubSubCapability(main, _ClusterSubscriber(pubsub_obj))
        handle = cap.pubsub()
        with pytest.raises(RedisConnectionError):
            asyncio.run(handle.aclose())
        assert closed == [True]

    @staticmethod
    def test_provider_cluster_builds_pubsub_subscriber(monkeypatch):
        created = []

        def fake_build(settings, **kwargs):
            client = FakeRedisClient()
            created.append(client)
            return client

        monkeypatch.setattr(provider_module, "build_async_client", fake_build)
        client = asyncio.run(
            NativeRedisProvider().start(
                make_settings(mode=RedisMode.CLUSTER, cluster_nodes="h1:7000")
            )
        )
        # 启动期只建主池；订阅器惰性建单节点连接
        assert len(created) == 1
        assert isinstance(client.subscriber_client, ClusterPubSubSubscriber)

/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.a2a;

import com.openjiuwen.studio.agent.common.a2a.enums.RegistrationStatus;
import com.openjiuwen.studio.agent.common.config.RdcProperties;
import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.mapper.AgentRdcRegistrationMapper;
import com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper;
import com.openjiuwen.studio.agent.manager.rdc.RdcRegistrationClient;
import com.sun.net.httpserver.HttpServer;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.timeout;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * A2A 心跳前 runtime 探活单测：runtime 不可达时跳过心跳，避免实例在 RDC 侧持续"健康"。
 */
class A2aRegistrationServiceHealthCheckTest {

    private RdcProperties rdcProperties;
    private AgentRdcRegistrationMapper registrationMapper;
    private A2aRegistrationService service;

    @BeforeEach
    void setUp() {
        rdcProperties = new RdcProperties();
        rdcProperties.setEnabled(true);
        registrationMapper = mock(AgentRdcRegistrationMapper.class);
        when(registrationMapper.selectByStatus(RegistrationStatus.REGISTERED)).thenReturn(List.of());
        service = new A2aRegistrationService(rdcProperties,
            mock(RdcRegistrationClient.class),
            mock(AgentCardGenerator.class),
            registrationMapper,
            mock(RedisClient.class),
            mock(AgentMapper.class),
            mock(WorkflowMapper.class));
    }

    @AfterEach
    void tearDown() {
        service.shutdown();
    }

    @Test
    void heartbeatIfRuntimeHealthy_withoutHealthUrl_keepsLegacyBehavior() {
        service.heartbeatIfRuntimeHealthy();

        verify(registrationMapper).selectByStatus(RegistrationStatus.REGISTERED);
    }

    @Test
    void heartbeatIfRuntimeHealthy_runtimeUnreachable_skipsRound() {
        // 端口 1 无监听：连接被拒，模拟 runtime 宕机
        rdcProperties.setRuntimeHealthUrl("http://127.0.0.1:1/v1/health");

        service.heartbeatIfRuntimeHealthy();

        verify(registrationMapper, never()).selectByStatus(any());
    }

    @Test
    void heartbeatIfRuntimeHealthy_runtimeUnhealthyStatus_skipsRound() throws Exception {
        try (HttpServerStub stub = HttpServerStub.start(503, 0)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            service.heartbeatIfRuntimeHealthy();
            verify(registrationMapper, never()).selectByStatus(any());
        }
    }

    @Test
    void heartbeatIfRuntimeHealthy_healthUrlNotFound_keepsHeartbeat() throws Exception {
        // 404：探活地址误配到只放行 /a2a 路径的 adapter 端口，视为配置错误而非 runtime 宕机，不能让全部实例下线
        try (HttpServerStub stub = HttpServerStub.start(404, 0)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            service.heartbeatIfRuntimeHealthy();
            verify(registrationMapper).selectByStatus(RegistrationStatus.REGISTERED);
        }
    }

    @Test
    void heartbeatIfRuntimeHealthy_runtimeHealthy_proceeds() throws Exception {
        try (HttpServerStub stub = HttpServerStub.start(200, 0)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            service.heartbeatIfRuntimeHealthy();
            verify(registrationMapper).selectByStatus(RegistrationStatus.REGISTERED);
        }
    }

    @Test
    void heartbeatAll_doesNotBlockSchedulerThread() throws Exception {
        // 探活慢（1.5s 才响应）时，调度线程上的 heartbeatAll 必须立即返回，探活与派发在 heartbeatExecutor 中完成
        try (HttpServerStub stub = HttpServerStub.start(200, 1500)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            long start = System.nanoTime();
            service.heartbeatAll();
            long elapsedMs = (System.nanoTime() - start) / 1_000_000;
            assertTrue(elapsedMs < 500, "heartbeatAll blocked scheduler thread for " + elapsedMs + "ms");
            verify(registrationMapper, timeout(5000)).selectByStatus(RegistrationStatus.REGISTERED);
        }
    }

    /** 本地最小 HTTP 桩：对 /v1/health 延迟 delayMs 后返回固定状态码。 */
    private static final class HttpServerStub implements AutoCloseable {

        private final HttpServer server;

        private HttpServerStub(HttpServer server) {
            this.server = server;
        }

        static HttpServerStub start(int status, long delayMs) throws Exception {
            HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/v1/health", exchange -> {
                try {
                    if (delayMs > 0) {
                        Thread.sleep(delayMs);
                    }
                    exchange.sendResponseHeaders(status, -1);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                } finally {
                    exchange.close();
                }
            });
            server.start();
            return new HttpServerStub(server);
        }

        String url() {
            return "http://127.0.0.1:" + server.getAddress().getPort() + "/v1/health";
        }

        @Override
        public void close() {
            server.stop(0);
        }
    }
}

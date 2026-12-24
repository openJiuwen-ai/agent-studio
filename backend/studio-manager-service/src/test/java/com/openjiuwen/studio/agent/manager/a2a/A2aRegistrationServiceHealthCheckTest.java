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

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.util.List;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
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

    @Test
    void heartbeatAll_withoutHealthUrl_keepsLegacyBehavior() {
        service.heartbeatAll();

        verify(registrationMapper).selectByStatus(RegistrationStatus.REGISTERED);
    }

    @Test
    void heartbeatAll_runtimeUnreachable_skipsRound() {
        // 端口 1 无监听：连接被拒，模拟 runtime 宕机
        rdcProperties.setRuntimeHealthUrl("http://127.0.0.1:1/v1/health");

        service.heartbeatAll();

        verify(registrationMapper, never()).selectByStatus(any());
    }

    @Test
    void heartbeatAll_runtimeUnhealthyStatus_skipsRound() throws Exception {
        try (HttpServerStub stub = HttpServerStub.start(503)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            service.heartbeatAll();
            verify(registrationMapper, never()).selectByStatus(any());
        }
    }

    @Test
    void heartbeatAll_runtimeHealthy_proceeds() throws Exception {
        try (HttpServerStub stub = HttpServerStub.start(200)) {
            rdcProperties.setRuntimeHealthUrl(stub.url());
            service.heartbeatAll();
            verify(registrationMapper).selectByStatus(RegistrationStatus.REGISTERED);
        }
    }

    /** 本地最小 HTTP 桩：对任意路径返回固定状态码。 */
    private static final class HttpServerStub implements AutoCloseable {

        private final HttpServer server;

        private HttpServerStub(HttpServer server) {
            this.server = server;
        }

        static HttpServerStub start(int status) throws Exception {
            HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/v1/health", exchange -> {
                exchange.sendResponseHeaders(status, -1);
                exchange.close();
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

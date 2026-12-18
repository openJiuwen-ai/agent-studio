/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.service.remoteagent;

import com.openjiuwen.studio.agent.agentbase.config.SSRFStaticConfig;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryItemDto;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryResp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionReq;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionResp;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import com.sun.net.httpserver.HttpServer;

import okhttp3.OkHttpClient;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * RemoteAgentDirectoryService 单测：直连测试连接的内网地址校验、重定向不跟随、
 * 非 JSON/空 agent card 的业务失败语义，以及目录健康检查的总等待预算。
 */
class RemoteAgentDirectoryServiceTest {

    private static final String CARD_PATH = "/.well-known/agent-card.json";

    private HttpServer server;

    private RemoteAgentDirectoryService service;

    @BeforeEach
    void setUp() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.setExecutor(Executors.newCachedThreadPool());
        server.start();

        // 默认关闭内网地址校验，让用例可以访问本机 HttpServer；需要校验的用例自行开启
        configureSsrf(false, "http", "https");

        service = new RemoteAgentDirectoryService();
        ReflectionTestUtils.setField(service, "rdcEnabled", true);
        ReflectionTestUtils.setField(service, "rdcEndpoint", baseUrl());
        ReflectionTestUtils.setField(service, "rdcTenantId", "default");
        ReflectionTestUtils.setField(service, "rdcTimeoutMs", 3000);
        ReflectionTestUtils.setField(service, "healthCheckTimeoutMs", 300);
        service.init();
    }

    @AfterEach
    void tearDown() {
        service.destroy();
        server.stop(0);
        configureSsrf(false);
    }

    @Test
    void initDisablesRedirectsOnlyForDirectClient() {
        OkHttpClient directClient = (OkHttpClient) ReflectionTestUtils.getField(service, "directHttpClient");
        OkHttpClient rdcClient = (OkHttpClient) ReflectionTestUtils.getField(service, "httpClient");

        assertFalse(directClient.followRedirects());
        assertFalse(directClient.followSslRedirects());
        // RDC 地址由运维配置，可能位于会做 30x 跳转的网关之后，RDC 调用必须保留自动重定向
        assertTrue(rdcClient.followRedirects());
        assertTrue(rdcClient.followSslRedirects());
        // 派生客户端与原客户端共享连接池
        assertSame(rdcClient.connectionPool(), directClient.connectionPool());
    }

    @Test
    void directConnectionRejectsInternalAddress() {
        configureSsrf(true, "http", "https");

        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, directRequest(baseUrl()));

        assertEquals(Boolean.FALSE, resp.getSuccess());
        assertEquals("invalid_endpoint", resp.getReason());
    }

    @Test
    void directConnectionDoesNotFollowRedirects() {
        AtomicInteger internalHits = new AtomicInteger();
        server.createContext(CARD_PATH, exchange -> {
            exchange.getResponseHeaders().add("Location", baseUrl() + "/internal" + CARD_PATH);
            respond(exchange, 302, "application/json", "");
        });
        server.createContext("/internal" + CARD_PATH, exchange -> {
            internalHits.incrementAndGet();
            respond(exchange, 200, "application/json", "{\"name\":\"internal-agent\"}");
        });

        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, directRequest(baseUrl()));

        assertEquals(Boolean.FALSE, resp.getSuccess());
        assertEquals("not_a2a_endpoint", resp.getReason());
        assertNull(resp.getAgentName());
        assertEquals(0, internalHits.get());
    }

    @Test
    void directConnectionTreatsNonJsonCardAsNotA2aEndpoint() {
        server.createContext(CARD_PATH, exchange ->
            respond(exchange, 200, "text/html", "<html><body>Sign in</body></html>"));

        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, directRequest(baseUrl()));

        assertEquals(Boolean.FALSE, resp.getSuccess());
        assertEquals("not_a2a_endpoint", resp.getReason());
        assertNull(resp.getAgentName());
    }

    @Test
    void directConnectionTreatsEmptyCardAsNotA2aEndpoint() {
        server.createContext(CARD_PATH, exchange -> respond(exchange, 200, "application/json", ""));

        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, directRequest(baseUrl()));

        assertEquals(Boolean.FALSE, resp.getSuccess());
        assertEquals("not_a2a_endpoint", resp.getReason());
    }

    @Test
    void directConnectionParsesValidCard() {
        server.createContext(CARD_PATH, exchange -> respond(exchange, 200, "application/json",
            "{\"name\":\"Echo\",\"skills\":[{\"name\":\"echo\"},\"plain\"]}"));

        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, directRequest(baseUrl()));

        assertEquals(Boolean.TRUE, resp.getSuccess());
        assertEquals("Echo", resp.getAgentName());
        assertEquals(Arrays.asList("echo", "plain"), resp.getSkills());
        assertNotNull(resp.getLatencyMs());
    }

    @Test
    void rdcCardTestFollowsRedirects() {
        server.createContext("/v2/agents/a1/card", exchange -> {
            exchange.getResponseHeaders().add("Location", baseUrl() + "/redirected/card");
            respond(exchange, 302, "application/json", "");
        });
        server.createContext("/redirected/card", exchange ->
            respond(exchange, 200, "application/json", "{\"name\":\"Redirected\"}"));
        server.createContext("/v2/agents/a1/instances", exchange -> {
            exchange.getResponseHeaders().add("Location", baseUrl() + "/redirected/instances");
            respond(exchange, 302, "application/json", "");
        });
        server.createContext("/redirected/instances", exchange ->
            respond(exchange, 200, "application/json", "{\"instances\":[{\"health\":\"ONLINE\"}]}"));

        RemoteAgentTestConnectionReq req = new RemoteAgentTestConnectionReq();
        req.setAddressingMode("rdc_card");
        req.setRdcCard(Map.of("agent_id", "a1"));
        RemoteAgentTestConnectionResp resp = service.testConnection(null, null, req);

        assertEquals(Boolean.TRUE, resp.getSuccess());
        assertEquals("Redirected", resp.getAgentName());
        assertEquals(Integer.valueOf(1), resp.getHealthyInstances());
    }

    @Test
    void listDirectoryMarksUnknownWhenHealthCheckTimesOut() {
        server.createContext("/v2/agents", exchange -> respond(exchange, 200, "application/json",
            "{\"agents\":[{\"agentId\":\"a1\",\"card\":{\"name\":\"Agent A\"}},"
                + "{\"agentId\":\"a2\",\"card\":{\"name\":\"Agent B\"}}]}"));
        server.createContext("/v2/agents/a1/instances", exchange ->
            respond(exchange, 200, "application/json", "{\"instances\":[{\"health\":\"ONLINE\"}]}"));
        HttpHandler slowInstances = exchange -> {
            try {
                Thread.sleep(2000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            respond(exchange, 200, "application/json", "{\"instances\":[{\"health\":\"ONLINE\"}]}");
        };
        server.createContext("/v2/agents/a2/instances", slowInstances);

        long start = System.nanoTime();
        RemoteAgentDirectoryResp resp = service.listDirectory(null, null);
        long elapsedMs = (System.nanoTime() - start) / 1_000_000;

        assertEquals(Boolean.TRUE, resp.getRdcAvailable());
        assertEquals(2, resp.getAgents().size());
        for (RemoteAgentDirectoryItemDto item : resp.getAgents()) {
            if ("a1".equals(item.getAgentId())) {
                // 预算内完成的正常返回实例数与 online 状态
                assertEquals(Integer.valueOf(1), item.getHealthyInstances());
                assertEquals("online", item.getStatus());
            } else {
                // 超时未完成的按"未知"返回，不能与真实的 0 个实例（no_instances）混淆
                assertNull(item.getHealthyInstances());
                assertEquals("health_check_unknown", item.getStatus());
            }
        }
        // 健康检查预算为 300ms；若仍逐个 join()，必须等实例接口睡眠 2s 返回后才能结束
        assertTrue(elapsedMs < 1500, "listDirectory took " + elapsedMs + "ms");
    }

    private String baseUrl() {
        return "http://127.0.0.1:" + server.getAddress().getPort();
    }

    private static RemoteAgentTestConnectionReq directRequest(String endpoint) {
        RemoteAgentTestConnectionReq req = new RemoteAgentTestConnectionReq();
        req.setAddressingMode("direct");
        req.setDirect(Map.of("endpoint", endpoint));
        return req;
    }

    private static void configureSsrf(boolean validationEnabled, String... allowedProtocols) {
        SSRFStaticConfig config = new SSRFStaticConfig();
        config.setSsrfValidationEnabled(validationEnabled);
        Set<String> protocols = new LinkedHashSet<>(Arrays.asList(allowedProtocols));
        config.setAllowedProtocols(protocols);
        config.setAllowedInternalDomains(Collections.emptySet());
        config.setBlockedInternalDomains(Collections.emptySet());
    }

    private static void respond(HttpExchange exchange, int status, String contentType, String body)
        throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().add("Content-Type", contentType);
        exchange.sendResponseHeaders(status, bytes.length == 0 ? -1 : bytes.length);
        try (OutputStream os = exchange.getResponseBody()) {
            os.write(bytes);
        }
    }
}

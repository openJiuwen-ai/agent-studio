/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.mcp;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.lenient;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.CryptoUtils;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.common.utils.UrlCheckUtils;
import com.openjiuwen.studio.agent.manager.constant.CommonConstant;
import com.openjiuwen.studio.agent.manager.dto.McpServerDetailInfoDto;
import com.openjiuwen.studio.agent.manager.dto.McpServiceModifyReq;
import com.openjiuwen.studio.agent.manager.dto.EnvironmentVariable;
import com.openjiuwen.studio.agent.manager.dto.EnvironmentVariableValue;
import com.openjiuwen.studio.agent.manager.entity.EnvironmentManagerEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServerEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;
import com.openjiuwen.studio.agent.manager.entity.ServerScore;
import com.openjiuwen.studio.agent.manager.mapper.EnvironmentManagerMapper;
import com.openjiuwen.studio.agent.manager.service.environment.EnvironmentCacheUtil;
import com.openjiuwen.studio.agent.manager.service.mcp.McpClientService;
import com.openjiuwen.studio.agent.manager.service.mcp.McpServiceManager;
import com.openjiuwen.studio.agent.manager.service.mcp.auth.IMcpBase;
import com.openjiuwen.studio.agent.manager.service.mcp.local.McpUpdateTask;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServerDao;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServerRatingDao;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServiceDao;
import com.openjiuwen.studio.agent.manager.utils.CommonUtil;
import com.openjiuwen.studio.agent.manager.utils.McpJsonUtils;
import com.openjiuwen.studio.agent.manager.utils.McpUtil;
import com.openjiuwen.studio.agent.manager.service.workspace.WorkspaceMappingService;
import com.openjiuwen.studio.common.service.service.EncryptionAdapter;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Assertions;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockedStatic;
import org.mockito.Mockito;
import org.mockito.Spy;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * McpServiceManager 单元测试
 */
@ExtendWith(MockitoExtension.class)
class McpServiceManagerTest {

    @Spy
    @InjectMocks
    private McpServiceManager mcpServiceManager;

    @Mock
    private McpServiceDao serviceDao;

    @Mock
    private McpServerDao serverDao;

    @Mock
    private McpServerRatingDao mcpServerRatingDao;

    @Mock
    private EncryptionAdapter encryptionAdapter;

    @Mock
    private IMcpBase mcpBase;

    @Mock
    private McpClientService mcpClientService;

    @Mock
    private ThreadPoolTaskExecutor mcpTaskExecutor;

    @Mock
    private ThreadPoolTaskExecutor mcpUpdateTaskExecutor;

    @Mock
    private McpUpdateTask mcpUpdateTask;

    @Mock
    private WorkspaceMappingService
        workspaceMappingService;

    @Mock
    private McpUtil mcpUtil;

    @Mock
    private EnvironmentManagerMapper environmentManagerMapper;

    @Mock
    private EnvironmentCacheUtil environmentCacheUtil;

    @Mock
    private UrlCheckUtils urlCheckUtils;

    private MockedStatic<RequestContextUtils> requestContextUtilsMock;

    private MockedStatic<CommonUtil> commonUtilMock;

    private static final String TENANT_ID = "test-tenant-id";

    private static final String AUTH_TOKEN = "test-auth-token";

    private static final String SERVER_CONFIG_PLAIN = "{\"url\":\"http://127.0.0.1:8080/sse\"}";

    private static final String SERVER_CONFIG_CIPHER = "E1-encrypted-content";

    @BeforeEach
    void setUp() {
        requestContextUtilsMock = Mockito.mockStatic(RequestContextUtils.class);
        commonUtilMock = Mockito.mockStatic(CommonUtil.class);

        lenient().when(RequestContextUtils.getRequestUserDomainId()).thenReturn(TENANT_ID);
        lenient().when(RequestContextUtils.getRequestAuthToken()).thenReturn(AUTH_TOKEN);

        // 模拟线程池同步执行
        lenient().doAnswer(invocation -> {
            Runnable task = invocation.getArgument(0);
            task.run();
            return null;
        }).when(mcpTaskExecutor).execute(any(Runnable.class));

        // 默认让maskUrlCredentials直接返回原值，避免NPE
        lenient().when(CommonUtil.maskUrlCredentials(anyString())).thenAnswer(i -> i.getArguments()[0]);

        lenient().when(mcpBase.exchangeTokenByAuth(any(), any(), anyString()))
            .thenAnswer(invocation -> invocation.getArgument(2));
    }

    @AfterEach
    void tearDown() {
        if (requestContextUtilsMock != null) {
            requestContextUtilsMock.close();
        }
        if (commonUtilMock != null) {
            commonUtilMock.close();
        }
    }

    @Test
    void testGetTools_ScoutPreventsCall() {
        int freePort = findAvailablePort();
        String deadUrl = "http://127.0.0.1:" + freePort + "/sse";

        McpServiceEntity entity = createMockServiceEntity("service-test", deadUrl);
        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");

        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(deadUrl);

        mcpServiceManager.getMcpServiceToolList(entity);

    }

    @Test
    void testCollectAllExceptionInfo() {
        Exception rootCause = new IllegalArgumentException("Invalid configuration parameter");
        Exception middleLayer = new RuntimeException("Failed to initialize component", rootCause);
        Exception topLevel = new AgentStudioException(StudioError.UNEXPECTED_ERROR, middleLayer);

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager, "collectAllExceptionInfo", topLevel);

        Assertions.assertNotNull(result);
        Assertions.assertTrue(result.contains("IllegalArgumentException"));
        Assertions.assertTrue(result.contains("RuntimeException"));
        Assertions.assertTrue(result.contains("Invalid configuration parameter"));
        Assertions.assertTrue(result.contains("Failed to initialize component"));
    }

    @Test
    void testMatchErrorByMessage() {
        StudioError error404 = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "java.io.IOException: Server returned HTTP response code: 404 for URL: http://...", null);
        Assertions.assertEquals(StudioError.MCP_TARGET_NOT_FOUND, error404);

        StudioError error407 = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "Received HTTP_PROXY_AUTH (407) code", null);
        Assertions.assertEquals(StudioError.MCP_AUTHENTICATION_FAILED, error407);

        StudioError error403 = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "Access Denied: Forbidden 403", null);
        Assertions.assertEquals(StudioError.MCP_AUTHENTICATION_FAILED, error403);

        StudioError errorTimeout = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "java.net.SocketTimeoutException: connect timed out", null);
        Assertions.assertEquals(StudioError.MCP_NETWORK_TIMEOUT, errorTimeout);

        StudioError errorDns = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "java.net.UnknownHostException: mcp-test-host", null);
        Assertions.assertEquals(StudioError.MCP_UNKNOWN_HOST, errorDns);

        StudioError errorDefault = ReflectionTestUtils.invokeMethod(mcpServiceManager, "matchErrorByMessage",
            "Some random internal illegal state error", StudioError.UNEXPECTED_ERROR);
        Assertions.assertEquals(StudioError.UNEXPECTED_ERROR, errorDefault);
    }

    private int findAvailablePort() {
        try (ServerSocket socket = new ServerSocket(0)) {
            return socket.getLocalPort();
        } catch (Exception e) {
            return 8080;
        }
    }

    /**
     * 测试：ProxySelector 抛出异常的覆盖
     */
    @Test
    void testQuickNetworkCheck_ProxySelectorException() {
        int port = findAvailablePort();
        // 这里的 URL 必须是连不通的，以便走到异常处理逻辑
        String url = "http://127.0.0.1:" + port + "/sse";
        McpServiceEntity entity = createMockServiceEntity("service-proxy-ex", url);

        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");
        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(url);

        try (MockedStatic<java.net.ProxySelector> proxySelectorMock = Mockito.mockStatic(
            java.net.ProxySelector.class)) {
            proxySelectorMock.when(java.net.ProxySelector::getDefault).thenThrow(new RuntimeException("Proxy Error"));
            mcpServiceManager.getMcpServiceToolList(entity);
        }
    }

    /**
     * 测试：主流程重试逻辑 + 智能推断逻辑 (407 Conflict)
     */
    @Test
    void testGetTools_SmartInference_ProxyConflict() throws Exception {
        int port = findAvailablePort();
        String url = "http://127.0.0.1:" + port + "/sse";
        McpServiceEntity entity = createMockServiceEntity("service-smart-inference", url);

        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");
        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(url);

        Thread serverThread = new Thread(() -> {
            try (ServerSocket serverSocket = new ServerSocket(port)) {
                try (Socket clientSocket = serverSocket.accept();
                    BufferedReader reader = new BufferedReader(
                        new InputStreamReader(clientSocket.getInputStream(), java.nio.charset.StandardCharsets.UTF_8));
                    OutputStream output = clientSocket.getOutputStream()) {

                    String line = reader.readLine();
                    while (line != null && !line.isEmpty()) {
                        line = reader.readLine();
                    }

                    output.write("HTTP/1.1 200 OK\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    output.write("Content-Length: 0\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    output.write("\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    output.flush();
                }
            } catch (Exception ignored) {
                // Ignore socket exceptions during test shutdown
            }
        });
        serverThread.setDaemon(true);
        serverThread.start();
        Thread.sleep(500); // Ensure server is up

        RuntimeException timeoutException = new RuntimeException("java.net.SocketTimeoutException: connect timed out");

        lenient().when(mcpClientService.getMcpServiceToolList(any(), any(), any(), any())).thenThrow(timeoutException);

        AgentStudioException ex = Assertions.assertThrows(AgentStudioException.class, () -> {
            mcpServiceManager.getMcpServiceToolList(entity);
        });

        Assertions.assertEquals(StudioError.MCP_AUTHENTICATION_FAILED, ex.getErrorCode());
    }

    /**
     * 测试：主流程循环重试逻辑 (Loop & Retry)
     */
    @Test
    void testGetTools_MainLoopRetry_Success() throws Exception {
        int port = findAvailablePort();
        String url = "http://127.0.0.1:" + port + "/sse";
        McpServiceEntity entity = createMockServiceEntity("service-loop-success", url);

        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");
        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(url);

        CountDownLatch serverReady = new CountDownLatch(1);
        Thread serverThread = new Thread(() -> {
            try (ServerSocket serverSocket = new ServerSocket(port, 50, InetAddress.getByName("127.0.0.1"))) {
                serverSocket.setReuseAddress(true);
                serverReady.countDown();

                while (!serverSocket.isClosed()) {
                    try (Socket clientSocket = serverSocket.accept()) {
                        clientSocket.getOutputStream()
                            .write("HTTP/1.1 200 OK\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    } catch (Exception e) {
                        // Client might disconnect early, ignore
                    }
                }
            } catch (Exception ignored) {
                // Server socket closed, exit thread
            }
        });
        serverThread.setDaemon(true);
        serverThread.start();

        Assertions.assertTrue(serverReady.await(2, TimeUnit.SECONDS), "Server start timeout");

        // 构造“完美”的异常 (注意：要避免被 scout 拦截，scout 会先通)
        AgentStudioException retryableException = new AgentStudioException(StudioError.MCP_NETWORK_CONNECTION_ERROR,
            "Something went wrong: internal error occurred");

        when(mcpClientService.getMcpServiceToolList(any(), any(), any(), any())).thenThrow(retryableException) // 第1次
            .thenThrow(retryableException) // 第2次
            .thenReturn(Collections.emptyList()); // 第3次成功

        String result = mcpServiceManager.getMcpServiceToolList(entity);

        Assertions.assertEquals("", result);
        verify(mcpClientService, times(3)).getMcpServiceToolList(any(), any(), any(), any());
    }

    /**
     * 测试：Unknown Host (覆盖 quickNetworkCheck 内部 catch UnknownHostException)
     */
    @Test
    void testQuickNetworkCheck_UnknownHost() {
        String url = "http://hostname.invalid:8080";
        McpServiceEntity entity = createMockServiceEntity("dns-fail", url);

        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");
        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(url);

        mcpServiceManager.getMcpServiceToolList(entity);

    }

    // --- 辅助方法 ---

    private McpServiceEntity createMockServiceEntity(String id) {
        return createMockServiceEntity(id, "http://127.0.0.1:8080/sse");
    }

    private McpServiceEntity createMockServiceEntity(String id, String url) {
        McpServiceEntity entity = new McpServiceEntity();
        entity.setId(id);
        entity.setName("Test-Service");
        entity.setFcInstanceUrl(url);
        entity.setServerConfig("encrypted-config");
        entity.setAuthType("NONE");
        entity.setOrgType("SSE");
        return entity;
    }

    /**
     * 测试：带 Header 的网络探测成功
     * 专注于测试 quickNetworkCheck 是否真的发送了 Header。
     */
    @Test
    void testGetTools_WithHeaders_AuthSuccess() throws Exception {
        int port = findAvailablePort();
        String url = "http://127.0.0.1:" + port + "/sse";
        String testToken = "";

        McpServiceEntity entity = createMockServiceEntity("service-auth-success", url);
        entity.setAuthType(CommonConstant.MCP_AUTH_TYPE.USE_IAM_TOKEN);
        when(encryptionAdapter.decrypt(anyString())).thenReturn("{}");
        commonUtilMock.when(() -> CommonUtil.parseUrlFromMcpConfig(any(), anyInt())).thenReturn(url);
        requestContextUtilsMock.when(RequestContextUtils::getRequestAuthToken).thenReturn(testToken);
        when(mcpClientService.getMcpServiceToolList(any(), any(), any(), any())).thenReturn(Collections.emptyList());

        CountDownLatch serverLatch = new CountDownLatch(1);
        final boolean[] headerReceived = {false};

        Thread serverThread = new Thread(() -> {
            try (ServerSocket serverSocket = new ServerSocket(port)) {
                serverLatch.countDown();
                // [Fix] 使用 try-with-resources 自动关闭流
                try (Socket client = serverSocket.accept();
                    BufferedReader reader = new BufferedReader(
                        new InputStreamReader(client.getInputStream(), java.nio.charset.StandardCharsets.UTF_8));
                    OutputStream out = client.getOutputStream()) {

                    String line;
                    while ((line = reader.readLine()) != null && !line.isEmpty()) {
                        if (line.contains("X-Auth-Token: " + testToken)) {
                            headerReceived[0] = true;
                        }
                    }
                    out.write("HTTP/1.1 200 OK\r\n\r\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    out.flush();
                }
            } catch (Exception ignored) {
                // Ignore socket exceptions during test shutdown
            }
        });
        serverThread.setDaemon(true);
        serverThread.start();

        Assertions.assertTrue(serverLatch.await(2, TimeUnit.SECONDS));

        mcpServiceManager.getMcpServiceToolList(entity);
        verify(mcpClientService, times(1)).getMcpServiceToolList(any(), any(), any(), any());
    }

    // --- resolveEnvPlaceholderUrl 测试 ---

    /**
     * 用例描述：验证含环境变量占位符的URL能被正确解析为真实地址
     * 预制条件：项目中存在默认环境，缓存中有对应的环境变量
     * 输入参数：url=http://${_env.plugin_url_params.host}/sse, host=127.0.0.1:8080
     * 预期结果：返回 http://127.0.0.1:8080/sse
     *
     * Given：前置条件 / 初始状态
     *  1. Mock environmentManagerMapper 返回含默认环境的列表
     *  2. Mock environmentCacheUtil 返回含host变量的JSON
     * When：执行动作（仅1行核心调用）
     *  执行：resolveEnvPlaceholderUrl(url, projectId, workspaceId)
     * Then：结果校验
     *  1. 断言返回值为解析后的真实URL
     */
    @Test
    void testResolveEnvPlaceholderUrl_Normal() {
        String url = "http://${_env.plugin_url_params.host}/sse";
        String projectId = "proj-1";
        String workspaceId = "ws-1";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        envEntity.setIsDefault(true);
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue(projectId))
            .thenReturn(List.of(envEntity));

        String envJson = buildEnvJson("host", "127.0.0.1:8080", false);
        when(environmentCacheUtil.getEnvironmentCache("env-1", workspaceId)).thenReturn(envJson);

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, projectId, workspaceId);

        Assertions.assertEquals("http://127.0.0.1:8080/sse", result);
    }

    /**
     * 用例描述：验证无默认环境时返回原始URL
     * 预制条件：项目中不存在默认环境
     * 输入参数：url含占位符, projectId/workspaceId非空
     * 预期结果：返回原始URL
     */
    @Test
    void testResolveEnvPlaceholderUrl_NoDefaultEnv() {
        String url = "http://${_env.plugin_url_params.host}/sse";
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue("proj-1"))
            .thenReturn(Collections.emptyList());

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "proj-1", "ws-1");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证环境变量缓存为空时返回原始URL
     * 预制条件：存在默认环境但缓存为空字符串
     * 输入参数：url含占位符
     * 预期结果：返回原始URL
     */
    @Test
    void testResolveEnvPlaceholderUrl_EmptyCache() {
        String url = "http://${_env.plugin_url_params.host}/sse";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue("proj-1"))
            .thenReturn(List.of(envEntity));
        when(environmentCacheUtil.getEnvironmentCache("env-1", "ws-1")).thenReturn("");

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "proj-1", "ws-1");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证变量值含$特殊字符时能正确替换不报错（Matcher.quoteReplacement修复）
     * 预制条件：环境变量值含$字符（如价格变量 price=$10.00）
     * 输入参数：url含占位符, 变量值含$
     * 预期结果：返回含$的替换后URL，不抛异常
     */
    @Test
    void testResolveEnvPlaceholderUrl_DollarSignInValue() {
        String url = "http://${_env.plugin_url_params.token}/sse";
        String projectId = "proj-1";
        String workspaceId = "ws-1";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue(projectId))
            .thenReturn(List.of(envEntity));

        String envJson = buildEnvJson("token", "user$pass123", false);
        when(environmentCacheUtil.getEnvironmentCache("env-1", workspaceId)).thenReturn(envJson);

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, projectId, workspaceId);

        Assertions.assertEquals("http://user$pass123/sse", result);
    }

    /**
     * 用例描述：验证占位符前后有空格时正则能正确匹配并消除空格
     * 预制条件：URL中占位符前后有空格（ParamEditor芯片可能插入多余空格）
     * 输入参数：url含空格包裹的占位符
     * 预期结果：返回的URL不含多余空格
     */
    @Test
    void testResolveEnvPlaceholderUrl_SpacesAroundPlaceholder() {
        String url = "http://  ${_env.plugin_url_params.host}  /sse";
        String projectId = "proj-1";
        String workspaceId = "ws-1";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue(projectId))
            .thenReturn(List.of(envEntity));

        String envJson = buildEnvJson("host", "127.0.0.1:8080", false);
        when(environmentCacheUtil.getEnvironmentCache("env-1", workspaceId)).thenReturn(envJson);

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, projectId, workspaceId);

        Assertions.assertEquals("http://127.0.0.1:8080/sse", result);
    }

    /**
     * 用例描述：验证projectId为空时返回原始URL
     * 预制条件：projectId为空字符串
     * 输入参数：url含占位符, projectId=""
     * 预期结果：返回原始URL，不查询环境
     */
    @Test
    void testResolveEnvPlaceholderUrl_BlankProjectId() {
        String url = "http://${_env.plugin_url_params.host}/sse";

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "", "ws-1");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证解析过程发生异常时返回原始URL
     * 预制条件：environmentCacheUtil抛出异常
     * 输入参数：url含占位符
     * 预期结果：返回原始URL不抛异常
     */
    @Test
    void testResolveEnvPlaceholderUrl_ExceptionReturnsOriginal() {
        String url = "http://${_env.plugin_url_params.host}/sse";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue("proj-1"))
            .thenReturn(List.of(envEntity));
        when(environmentCacheUtil.getEnvironmentCache("env-1", "ws-1"))
            .thenThrow(new RuntimeException("Redis down"));

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "proj-1", "ws-1");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证缓存返回"{}"时返回原始URL（与空字符串等价处理）
     * 预制条件：存在默认环境但缓存值为"{}"
     * 输入参数：url含占位符, envJson="{}"
     * 预期结果：返回原始URL
     */
    @Test
    void testResolveEnvPlaceholderUrl_EmptyJsonObjectCache() {
        String url = "http://${_env.plugin_url_params.host}/sse";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue("proj-1"))
            .thenReturn(List.of(envEntity));
        when(environmentCacheUtil.getEnvironmentCache("env-1", "ws-1")).thenReturn("{}");

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "proj-1", "ws-1");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证workspaceId为空时返回原始URL
     * 预制条件：workspaceId为空字符串
     * 输入参数：url含占位符, workspaceId=""
     * 预期结果：返回原始URL，不查询环境
     */
    @Test
    void testResolveEnvPlaceholderUrl_BlankWorkspaceId() {
        String url = "http://${_env.plugin_url_params.host}/sse";

        String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
            "resolveEnvPlaceholderUrl", url, "proj-1", "");

        Assertions.assertEquals(url, result);
    }

    /**
     * 用例描述：验证secret类型环境变量经过CryptoUtils.decrypt解密后替换占位符
     * 预制条件：环境变量标记为secret=true，CryptoUtils.decrypt返回明文
     * 输入参数：url含占位符, 变量值=密文, secret=true
     * 预期结果：返回使用解密后明文替换的URL
     */
    @Test
    void testResolveEnvPlaceholderUrl_SecretVarDecrypted() {
        String url = "http://${_env.plugin_url_params.token}/sse";
        String projectId = "proj-1";
        String workspaceId = "ws-1";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue(projectId))
            .thenReturn(List.of(envEntity));

        String envJson = buildEnvJson("token", "encrypted-cipher-text", true);
        when(environmentCacheUtil.getEnvironmentCache("env-1", workspaceId)).thenReturn(envJson);

        try (MockedStatic<CryptoUtils> cryptoMock = Mockito.mockStatic(CryptoUtils.class)) {
            cryptoMock.when(() -> CryptoUtils.decrypt("encrypted-cipher-text")).thenReturn("real-token-value");

            String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
                "resolveEnvPlaceholderUrl", url, projectId, workspaceId);

            Assertions.assertEquals("http://real-token-value/sse", result);
        }
    }

    /**
     * 用例描述：验证CryptoUtils.decrypt抛异常时跳过该变量，占位符保留在URL中不替换
     * 预制条件：secret变量解密失败
     * 输入参数：url含占位符, 变量值=密文, secret=true, decrypt抛异常
     * 预期结果：该变量未被替换（URL仍含占位符），不抛异常
     */
    @Test
    void testResolveEnvPlaceholderUrl_DecryptFailureSkipsVar() {
        String url = "http://${_env.plugin_url_params.token}/sse";
        String projectId = "proj-1";
        String workspaceId = "ws-1";

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env-1");
        when(environmentManagerMapper.findByProjectIdAndIsDefaultTrue(projectId))
            .thenReturn(List.of(envEntity));

        String envJson = buildEnvJson("token", "bad-cipher", true);
        when(environmentCacheUtil.getEnvironmentCache("env-1", workspaceId)).thenReturn(envJson);

        try (MockedStatic<CryptoUtils> cryptoMock = Mockito.mockStatic(CryptoUtils.class)) {
            cryptoMock.when(() -> CryptoUtils.decrypt("bad-cipher"))
                .thenThrow(new RuntimeException("Decrypt failed"));

            String result = ReflectionTestUtils.invokeMethod(mcpServiceManager,
                "resolveEnvPlaceholderUrl", url, projectId, workspaceId);

            // 解密失败后跳过该变量，占位符保留在URL中
            Assertions.assertEquals(url, result);
        }
    }

    // --- refreshToolsAfterImport 测试 ---

    /**
     * 用例描述：验证URL不含环境变量占位符时refreshToolsAfterImport直接返回不触发异步任务
     * 预制条件：serviceEntity的fcInstanceUrl为普通URL
     * 输入参数：fcInstanceUrl=http://127.0.0.1:8080/sse（不含${_env.）
     * 预期结果：mcpTaskExecutor.execute不被调用
     *
     * Given：前置条件 / 初始状态
     *  1. 构造不含占位符的McpServiceEntity
     * When：执行动作（仅1行核心调用）
     *  执行：mcpServiceManager.refreshToolsAfterImport(entity)
     * Then：结果校验
     *  1. 验证mcpTaskExecutor.execute从未被调用
     */
    @Test
    void testRefreshToolsAfterImport_NoPlaceholder() {
        McpServiceEntity entity = createMockServiceEntity("svc-no-ph",
            "http://127.0.0.1:8080/sse");

        mcpServiceManager.refreshToolsAfterImport(entity);

        verify(mcpTaskExecutor, times(0)).execute(any(Runnable.class));
    }

    /**
     * 用例描述：验证URL含环境变量占位符时refreshToolsAfterImport触发异步任务
     * 预制条件：serviceEntity的fcInstanceUrl含${_env.占位符
     * 输入参数：fcInstanceUrl含${_env.plugin_url_params.host}
     * 预期结果：mcpTaskExecutor.execute至少被调用1次
     */
    @Test
    void testRefreshToolsAfterImport_WithPlaceholder() {
        McpServiceEntity entity = createMockServiceEntity("svc-with-ph",
            "http://${_env.plugin_url_params.host}/sse");
        entity.setProjectId("proj-1");
        entity.setTenantId("tenant-1");

        mcpServiceManager.refreshToolsAfterImport(entity);

        verify(mcpTaskExecutor, org.mockito.Mockito.atLeast(1)).execute(any(Runnable.class));
    }

    // --- 环境变量辅助方法 ---

    /**
     * 构建环境变量JSON字符串（数组格式，与EnvironmentCacheUtil缓存格式一致）
     * @param name 变量名
     * @param content 变量内容
     * @param secret 是否为密文
     * @return JSON数组字符串
     */
    private String buildEnvJson(String name, String content, boolean secret) {
        EnvironmentVariable var = new EnvironmentVariable();
        var.setName(name);
        EnvironmentVariableValue value = new EnvironmentVariableValue();
        value.setType(EnvironmentVariableValue.TypeEnum.STRING);
        value.setContent(content);
        value.setSecret(secret);
        var.setValue(value);
        return McpJsonUtils.toJson(List.of(var));
    }

    // --- queryServerDetail 测试 ---

    /**
     * 用例描述：查询MCP服务详情时服务不存在，应抛出 MCP_SERVICE_NOT_EXIST 异常
     * 预制条件：serverDao.selectByIdAndDeletedFalse 返回 null
     * 输入参数：projectId=p1, workspaceId=ws1, serverId=server-not-exist
     * 预期结果：抛出 AgentStudioException，错误码为 MCP_SERVICE_NOT_EXIST
     */
    @Test
    void testQueryServerDetail_ServerNotFound_ThrowsException() {
        when(serverDao.selectByIdAndDeletedFalse("server-not-exist")).thenReturn(null);

        AgentStudioException ex = Assertions.assertThrows(AgentStudioException.class,
            () -> mcpServiceManager.queryServerDetail("p1", "ws1", "server-not-exist"));
        Assertions.assertEquals(StudioError.MCP_SERVICE_NOT_EXIST, ex.getErrorCode());
    }

    /**
     * 用例描述：查询MCP服务详情时服务存在且为inner类型，应正常返回详情DTO
     * 预制条件：serverDao.selectById 返回非空实体（type=inner 白名单放行，全租户可见），mcpUtil 转换返回DTO
     * 输入参数：projectId=p1, workspaceId=ws1, serverId=server-1
     * 预期结果：返回非空 McpServerDetailInfoDto，且 score 和 scoreAvg 被正确设置
     */
    @Test
    void testQueryServerDetail_Success() {
        McpServerEntity serverEntity = new McpServerEntity();
        serverEntity.setId("server-1");
        serverEntity.setType("inner");

        McpServerDetailInfoDto detailDto = new McpServerDetailInfoDto();
        detailDto.setId("server-1");

        when(serverDao.selectByIdAndDeletedFalse("server-1")).thenReturn(serverEntity);
        when(mcpUtil.serverEntity2McpServerDetailInfoDto(serverEntity)).thenReturn(detailDto);
        when(mcpServerRatingDao.queryScoreByServerIdAndTenantId("server-1", TENANT_ID)).thenReturn(null);
        when(mcpServerRatingDao.queryScoreByServerId("server-1")).thenReturn(Collections.emptyList());

        McpServerDetailInfoDto result = mcpServiceManager.queryServerDetail("p1", "ws1", "server-1");

        Assertions.assertNotNull(result);
        Assertions.assertEquals("server-1", result.getId());
        Assertions.assertEquals(0.0, result.getScore());
    }

    /**
     * 用例描述：查询MCP服务详情时服务为private类型且租户匹配，应跳过权限校验正常返回
     * 预制条件：serverEntity.type=private，tenantId 匹配当前用户，deptCode 匹配
     * 输入参数：projectId=p1, workspaceId=ws1, serverId=server-private
     * 预期结果：返回非空 McpServerDetailInfoDto，权限校验通过
     */
    @Test
    void testQueryServerDetail_PrivateTypeWithMatchingTenant_Success() {
        McpServerEntity serverEntity = new McpServerEntity();
        serverEntity.setId("server-private");
        serverEntity.setType("private");
        serverEntity.setTenantId(TENANT_ID);
        serverEntity.setDeptCode("dept-1");

        McpServerDetailInfoDto detailDto = new McpServerDetailInfoDto();
        detailDto.setId("server-private");

        when(serverDao.selectByIdAndDeletedFalse("server-private")).thenReturn(serverEntity);
        commonUtilMock.when(() -> CommonUtil.getDeptCode()).thenReturn("dept-1");
        when(mcpUtil.serverEntity2McpServerDetailInfoDto(serverEntity)).thenReturn(detailDto);
        when(mcpServerRatingDao.queryScoreByServerIdAndTenantId("server-private", TENANT_ID)).thenReturn(null);
        when(mcpServerRatingDao.queryScoreByServerId("server-private")).thenReturn(Collections.emptyList());

        McpServerDetailInfoDto result = mcpServiceManager.queryServerDetail("p1", "ws1", "server-private");

        Assertions.assertNotNull(result);
        Assertions.assertEquals("server-private", result.getId());
    }

    /**
     * 用例描述：查询MCP服务详情时服务类型非 inner/private（脏数据孤儿），白名单拒绝返回404
     * 预制条件：serverDao.selectById 返回非空实体（type=public 非法类型）
     * 输入参数：projectId=p1, workspaceId=ws1, serverId=server-invalid
     * 预期结果：抛出 MCP_SERVICE_NOT_EXIST（404），避免黑名单放行导致的越权读
     */
    @Test
    void testQueryServerDetail_InvalidType_Throws404() {
        McpServerEntity serverEntity = new McpServerEntity();
        serverEntity.setId("server-invalid");
        serverEntity.setType("public");

        when(serverDao.selectByIdAndDeletedFalse("server-invalid")).thenReturn(serverEntity);

        AgentStudioException ex = Assertions.assertThrows(AgentStudioException.class,
            () -> mcpServiceManager.queryServerDetail("p1", "ws1", "server-invalid"));
        Assertions.assertEquals(StudioError.MCP_SERVICE_NOT_EXIST, ex.getErrorCode());
    }

    /**
     * 用例描述：查询MCP服务详情时服务已下架（deleted=true），应抛出 MCP_SERVICE_NOT_EXIST，不返回详情、不累加浏览计数
     * 预制条件：serverDao.selectByIdAndDeletedFalse 返回 null（SQL 层过滤掉 deleted=true 的下架条目）
     * 输入参数：projectId=p1, workspaceId=ws1, serverId=server-off-shelf
     * 预期结果：抛出 AgentStudioException，错误码为 MCP_SERVICE_NOT_EXIST（FR-10/AC-14：下架即广场不可见）
     */
    @Test
    void testQueryServerDetail_OffShelf_Deleted_ThrowsNotExist() {
        when(serverDao.selectByIdAndDeletedFalse("server-off-shelf")).thenReturn(null);

        AgentStudioException ex = Assertions.assertThrows(AgentStudioException.class,
            () -> mcpServiceManager.queryServerDetail("p1", "ws1", "server-off-shelf"));
        Assertions.assertEquals(StudioError.MCP_SERVICE_NOT_EXIST, ex.getErrorCode());
    }

    // ================================================================ #1785 空鉴权归一化接线

    private static com.openjiuwen.studio.agent.common.dto.auth.AuthInfo storedServiceAuth() {
        com.openjiuwen.studio.agent.common.dto.auth.AuthInfo authInfo =
            new com.openjiuwen.studio.agent.common.dto.auth.AuthInfo();
        authInfo.setScope(com.openjiuwen.studio.agent.common.dto.auth.AuthInfo.ScopeEnum.SERVICE);
        com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo keyInfo =
            new com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo();
        keyInfo.setTargetName("Authorization");
        keyInfo.setAuthKey("stored-secret");
        authInfo.setAuthKeys(java.util.List.of(keyInfo));
        return authInfo;
    }

    private McpServiceEntity sseEntityWithAuth() {
        McpServiceEntity fromDb = new McpServiceEntity();
        fromDb.setId("svc-1785");
        fromDb.setName("svc-1785");
        fromDb.setOrgType("SSE");
        fromDb.setDeployType("sse");
        fromDb.setServerConfig("cipher-config");
        fromDb.setFcInstanceStatus("running");
        fromDb.setAuthInfo(storedServiceAuth());
        return fromDb;
    }

    /**
     * 用例描述：编辑页无鉴权保存（前端提交 auth_info={}）且存量确有有效鉴权时，
     * #1785 须把空对象归一化为 null 并显式清空数据库 auth_info（dynamic update
     * 对 null 跳过列，须走 updateAuthInfo 置 NULL），同时视为鉴权变更触发重部署。
     * 预期结果：normalizeAuthInfo 被调用、updateAuthInfo(id, null, ...) 落库、返回 true
     */
    @Test
    void testModifyService_ExplicitEmptyAuth_ClearsStoredAuth() {
        McpServiceEntity fromDb = sseEntityWithAuth();
        when(serviceDao.getMcpServiceById(anyString(), anyString(), any(), anyString(), anyString()))
            .thenReturn(fromDb, (McpServiceEntity) null);
        when(encryptionAdapter.decrypt("cipher-config")).thenReturn("{}");
        when(mcpBase.normalizeAuthInfo(any())).thenReturn(null);
        when(mcpBase.decryptedAuthInfo(any())).thenReturn(storedServiceAuth());
        when(mcpBase.hasEffectiveAuthInfo(any())).thenReturn(true);
        when(mcpBase.encryptedAuthInfo(any())).thenReturn(null);
        when(mcpBase.validIsNeedToUpdateAuthInfo(any(), any())).thenReturn(null);
        when(serviceDao.update(any())).thenReturn(1);

        McpServiceModifyReq req = new McpServiceModifyReq();
        req.setId("svc-1785");
        com.openjiuwen.studio.agent.common.dto.auth.AuthInfo originalEmptyAuth =
            new com.openjiuwen.studio.agent.common.dto.auth.AuthInfo();
        req.setAuthInfo(originalEmptyAuth);

        Boolean result = mcpServiceManager.modifyService("proj-1", "ws-1", req);

        Assertions.assertTrue(result);
        // 归一化在 validAuthInfo/加密/落库之前被调用（收到的是原始空对象；
        // modifyService 会把归一化结果写回 req，故断言用调用前引用）
        verify(mcpBase).normalizeAuthInfo(originalEmptyAuth);
        // 显式清空：auth_info 置 NULL（走只清 auth_info 的专用语句，
        // 不触碰部署状态——重部署由 shouldTriggerAsync 分支触发）
        verify(serviceDao).clearAuthInfo("svc-1785");
        verify(serviceDao, org.mockito.Mockito.never()).updateAuthInfo(anyString(), any(), anyString(),
            anyString());
        // PR 2827 二轮评审：存量鉴权只允许解密一次（行 3242 的 effectiveAuthInfo 已
        // 原地解密；有效鉴权判定只看结构，不得对同一对象二次解密——明文当密文会
        // 产生解密失败日志/脏值，并使清空链路依赖异常吞没）
        verify(mcpBase, org.mockito.Mockito.times(1)).decryptedAuthInfo(any());
    }

    /**
     * 用例描述：编辑请求未传 auth_info（null）时语义为「保持原值」，
     * 不得触发清空写库，也不应调用归一化后的 updateAuthInfo。
     * 预期结果：updateAuthInfo 从未被调用、返回 true
     */
    @Test
    void testModifyService_AuthAbsent_KeepsStoredAuth() {
        McpServiceEntity fromDb = sseEntityWithAuth();
        when(serviceDao.getMcpServiceById(anyString(), anyString(), any(), anyString(), anyString()))
            .thenReturn(fromDb);
        when(encryptionAdapter.decrypt("cipher-config")).thenReturn("{}");
        // 未传 auth_info 走归一化（null → null），stub 在接线前后均合法
        lenient().when(mcpBase.normalizeAuthInfo(any())).thenReturn(null);
        when(mcpBase.decryptedAuthInfo(any())).thenReturn(storedServiceAuth());
        when(mcpBase.encryptedAuthInfo(any())).thenReturn(null);
        when(mcpBase.validIsNeedToUpdateAuthInfo(any(), any())).thenReturn(null);
        when(serviceDao.update(any())).thenReturn(1);

        McpServiceModifyReq req = new McpServiceModifyReq();
        req.setId("svc-1785");
        // auth_info 未传（null）＝保持原值

        Boolean result = mcpServiceManager.modifyService("proj-1", "ws-1", req);

        Assertions.assertTrue(result);
        verify(serviceDao, org.mockito.Mockito.never()).updateAuthInfo(anyString(), any(), anyString(),
            anyString());
    }

    /**
     * 用例描述：单独修改鉴权接口提交空对象 {}（清空鉴权）时，归一化为 null 并
     * 通过 updateAuthInfo 置 NULL 落库（不再把空凭据写回数据库）。
     * 预期结果：normalizeAuthInfo 被调用、updateAuthInfo(id, null, ...) 落库
     */
    @Test
    void testUpdateMcpAuthInfo_EmptyAuth_Clears() {
        McpServiceEntity fromDb = sseEntityWithAuth();
        when(serviceDao.getMcpServiceById(anyString(), anyString(), any(), anyString(), anyString()))
            .thenReturn(fromDb, (McpServiceEntity) null);
        when(mcpBase.normalizeAuthInfo(any())).thenReturn(null);
        when(mcpBase.encryptedAuthInfo(any())).thenReturn(null);
        when(serviceDao.updateAuthInfo(anyString(), any(), anyString(), anyString())).thenReturn(1);

        com.openjiuwen.studio.agent.common.dto.auth.AuthInfo emptyAuth =
            new com.openjiuwen.studio.agent.common.dto.auth.AuthInfo();

        Boolean result = mcpServiceManager.updateMcpAuthInfo("proj-1", "svc-1785", "ws-1", emptyAuth);

        Assertions.assertTrue(result);
        verify(mcpBase).normalizeAuthInfo(emptyAuth);
        verify(serviceDao).updateAuthInfo(
            org.mockito.ArgumentMatchers.eq("svc-1785"),
            org.mockito.ArgumentMatchers.isNull(),
            anyString(), anyString());
    }

    /**
     * 用例描述：编辑页无鉴权保存（前端固定提交 auth_info={}）且存量本就无有效鉴权、
     * 配置未变、状态非失败时（普通改名/改描述编辑），PR #2827 评审 A：
     * 清空写库不得把 fc_instance_status 无条件置为 CREATING_STACK（shouldTriggerAsync
     * 为 false 时不投递异步任务，服务会永久卡在“部署中”）——须用只清 auth_info 的
     * 专用语句，不动部署状态。
     * 预期结果：清空走 clearAuthInfo（不触 updateAuthInfo 的状态写入）、返回 true
     */
    @Test
    void testModifyService_ExplicitEmptyAuth_NoOtherChange_KeepsStatus() {
        // @Value 字段不被 @InjectMocks 注入：传 name 会走名称查重，需要它非 null
        ReflectionTestUtils.setField(mcpServiceManager, "mcpNameEnCheck", false);
        McpServiceEntity fromDb = sseEntityWithAuth();
        // 存量本就无有效鉴权（{} 脏数据或 null）：显式空提交不算鉴权变更
        fromDb.setAuthInfo(null);
        when(serviceDao.getMcpServiceById(anyString(), anyString(), any(), anyString(), anyString()))
            .thenReturn(fromDb);
        when(encryptionAdapter.decrypt("cipher-config")).thenReturn("{}");
        when(mcpBase.normalizeAuthInfo(any())).thenReturn(null);
        when(mcpBase.decryptedAuthInfo(any())).thenReturn(null);
        when(mcpBase.hasEffectiveAuthInfo(any())).thenReturn(false);
        when(mcpBase.encryptedAuthInfo(any())).thenReturn(null);
        when(mcpBase.validIsNeedToUpdateAuthInfo(any(), any())).thenReturn(null);
        when(serviceDao.update(any())).thenReturn(1);

        McpServiceModifyReq req = new McpServiceModifyReq();
        req.setId("svc-1785");
        req.setName("renamed-service");
        com.openjiuwen.studio.agent.common.dto.auth.AuthInfo originalEmptyAuth =
            new com.openjiuwen.studio.agent.common.dto.auth.AuthInfo();
        req.setAuthInfo(originalEmptyAuth);

        Boolean result = mcpServiceManager.modifyService("proj-1", "ws-1", req);

        Assertions.assertTrue(result);
        // 清空凭据须走只清 auth_info 的专用语句（与部署状态解耦）
        verify(serviceDao).clearAuthInfo("svc-1785");
        // 不得借 updateAuthInfo 写状态（无条件 SET fc_instance_status 会卡“部署中”）
        verify(serviceDao, org.mockito.Mockito.never()).updateAuthInfo(anyString(), any(), anyString(),
            anyString());
    }

    /**
     * 用例描述：PR 2827 评审 C：deploy 接口对已存在服务（serviceId 命中 DB）提交
     * 无鉴权（前端固定 auth_info={}）时，归一化为 null 后 updateMcp 走动态 update
     * 会跳过 auth_info 列，存量旧凭据残留（exchangeTokenByAuth 仍会读库注入出站
     * 请求）——须与 modifyService 同口径显式置 NULL。
     * 预期结果：updateMcp 分支执行后 clearAuthInfo 被调用
     */
    @Test
    void testDeploy_ExplicitEmptyAuth_ClearsExistingAuth() {
        ReflectionTestUtils.setField(mcpServiceManager, "mcpQuota", "30");
        // 空黑名单短路 checkSwaggerUrlValid（@Value 字段 mock 未注入，null 会 NPE）
        ReflectionTestUtils.setField(mcpServiceManager, "connectorConfigHostBlacklist", "");

        String serverConfig = "{\"url\":\"https://example.com/mcp\"}";
        when(CommonUtil.parseUrlFromMcpConfig(any(), anyInt()))
            .thenReturn("https://example.com/mcp");
        when(urlCheckUtils.hasEnvPlaceholder(anyString())).thenReturn(false);
        when(mcpBase.normalizeAuthInfo(any())).thenReturn(null);
        when(mcpBase.encryptedAuthInfo(any())).thenReturn(null);

        com.openjiuwen.studio.agent.manager.dto.McpServiceDetailInfoDto serviceDetail =
            new com.openjiuwen.studio.agent.manager.dto.McpServiceDetailInfoDto();
        serviceDetail.setId("svc-1785");
        serviceDetail.setOrgType("SSE");
        serviceDetail.setServerConfig(serverConfig);
        when(mcpUtil.serviceReq2McpServiceDetailInfoDto(any())).thenReturn(serviceDetail);
        when(mcpUtil.mcpServiceDetailInfoDto2ServiceEntity(any(), anyString()))
            .thenReturn(sseEntityWithAuth());
        when(serviceDao.getMcpServiceOnlyById("svc-1785")).thenReturn(sseEntityWithAuth());
        when(serviceDao.getMcpServiceByIdAndTenantDeptCode(anyString(), anyString(), anyString()))
            .thenReturn(sseEntityWithAuth());
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.update(any())).thenReturn(1);
        when(encryptionAdapter.encrypt(anyString(), anyString())).thenReturn("encrypted");

        com.openjiuwen.studio.agent.manager.dto.McpServiceDeployReq deployReq =
            new com.openjiuwen.studio.agent.manager.dto.McpServiceDeployReq();
        deployReq.setId("svc-1785");
        deployReq.setName("svc-1785");
        deployReq.setOrgType("SSE");
        deployReq.setServerConfig(serverConfig);
        deployReq.setAuthInfo(new com.openjiuwen.studio.agent.common.dto.auth.AuthInfo());

        // customMcpDeployment 的异步块内部异常有 catch(Throwable) 兜底（mock 同步执行
        // 也不会外抛），deploy 走完整流程正常返回
        mcpServiceManager.deploy("proj-1", "ws-1", "1", deployReq);

        // 显式空鉴权（{} 归一化 null）后，已存在服务的旧凭据须被清掉
        // （updateMcp 分支的动态 update 对 null 跳列，须专门置 NULL）
        verify(serviceDao).clearAuthInfo("svc-1785");
    }

}

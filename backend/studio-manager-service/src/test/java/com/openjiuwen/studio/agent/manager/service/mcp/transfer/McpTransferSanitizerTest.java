/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.transfer;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.manager.dto.McpTransferServiceDefinition;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * FEAT-134 McpTransferSanitizer 单元测试。
 *
 * 覆盖 L2 §9.2（凭据防泄露 S-01~S-07）与 §9.3（文件校验 I-04）中
 * 不依赖 Spring 上下文 / 数据库的部分：安全投影（导出侧）与导入安全契约（导入侧）。
 */
@DisplayName("McpTransferSanitizer")
class McpTransferSanitizerTest {

    private McpTransferSanitizer sanitizer;

    @BeforeEach
    void setUp() {
        sanitizer = new McpTransferSanitizer();
    }

    // ================================================================ helpers

    private Map<String, Object> serverConfig(Map<String, Object> node) {
        Map<String, Object> config = new LinkedHashMap<>();
        Map<String, Object> servers = new LinkedHashMap<>();
        servers.put("test-service", node);
        config.put("mcpServers", servers);
        return config;
    }

    private Map<String, Object> node(String url) {
        Map<String, Object> n = new LinkedHashMap<>();
        n.put("url", url);
        return n;
    }

    private Map<String, Object> node(Map<String, Object> headers, Map<String, Object> env) {
        Map<String, Object> n = new LinkedHashMap<>();
        if (headers != null) {
            n.put("headers", headers);
        }
        if (env != null) {
            n.put("env", env);
        }
        return n;
    }

    private McpTransferServiceDefinition definition(String name, String orgType, String deployType,
        String url, Map<String, Object> serverConfig) {
        McpTransferServiceDefinition def = new McpTransferServiceDefinition();
        def.setName(name);
        def.setOrgType(orgType);
        def.setDeployType(deployType);
        def.setUrl(url);
        def.setServerConfig(serverConfig);
        def.setToolsSnapshot(List.of());
        def.setRequiresAuthConfiguration(false);
        def.setRedactedFields(List.of());
        return def;
    }

    // ================================================================ 导出侧：安全投影

    @Nested
    @DisplayName("sanitizeForExport")
    class SanitizeForExport {

        @Test
        @DisplayName("S-02: headers 值全部剔除，头名保留为空串")
        void headersValuesCleared() {
            Map<String, Object> headers = new LinkedHashMap<>();
            headers.put("Authorization", "Bearer secret-token");
            headers.put("X-Custom", "custom-value");
            Map<String, Object> config = serverConfig(node(headers, null));

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", config, List.of(), false);

            Map<String, Object> node = getNode(result);
            Map<String, Object> outHeaders = (Map<String, Object>) node.get("headers");
            assertEquals("", outHeaders.get("Authorization"));
            assertEquals("", outHeaders.get("X-Custom"));
            // 路径记录包含头名
            assertTrue(result.redactedPaths.stream()
                .anyMatch(p -> p.contains("/headers/Authorization")));
        }

        @Test
        @DisplayName("S-04: env 值全部清空（null），变量名保留")
        void envValuesNulled() {
            Map<String, Object> env = new LinkedHashMap<>();
            env.put("API_KEY", "sk-12345678");
            env.put("SECRET", "super-secret");
            Map<String, Object> config = serverConfig(node(null, env));

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", config, List.of(), false);

            Map<String, Object> node = getNode(result);
            Map<String, Object> outEnv = (Map<String, Object>) node.get("env");
            assertNull(outEnv.get("API_KEY"));
            assertNull(outEnv.get("SECRET"));
        }

        @Test
        @DisplayName("S-03: URL userinfo 剔除")
        void urlUserinfoRemoved() {
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://user:pass@example.com/mcp", null, List.of(), false);
            assertFalse(result.url.contains("user:pass"));
            assertTrue(result.url.contains("example.com"));
        }

        @Test
        @DisplayName("S-03: URL fragment 剔除")
        void urlFragmentRemoved() {
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp#secret", null, List.of(), false);
            assertFalse(result.url.contains("#secret"));
        }

        @Test
        @DisplayName("S-03: URL query 值清空，参数名保留")
        void urlQueryValuesCleared() {
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp?token=abc&user=xyz", null, List.of(), false);
            assertTrue(result.url.contains("token="));
            assertFalse(result.url.contains("abc"));
            assertFalse(result.url.contains("xyz"));
        }

        @Test
        @DisplayName("S-03: 整串 ${_env.} 占位符 URL 原样保留（平台唯一支持的占位形态）")
        void envPlaceholderUrlPreserved() {
            String url = "${_env.plugin_url_params.MCP_URL}";
            McpTransferSanitizer.SanitizeResult result = sanitizer.sanitizeForExport(url, null, List.of(), false);
            assertEquals(url, result.url);
        }

        @Test
        @DisplayName("R-05: 内嵌占位符 URL 不放行原样导出（host 含占位符非合法 URI，拒绝）")
        void embeddedPlaceholderUrlNotPassedThrough() {
            // 创建侧契约仅支持整串占位；内嵌形态按普通 URL 清洗，host 非法即拒绝
            String url = "https://${_env.plugin_url_params.MCP_HOST}/mcp";
            assertThrows(AgentStudioException.class,
                () -> sanitizer.sanitizeForExport(url, null, List.of(), false));
        }

        @Test
        @DisplayName("S-07: 工具 schema default/example/examples 移除")
        void toolSchemaDefaultsRemoved() {
            Map<String, Object> tool = new LinkedHashMap<>();
            tool.put("name", "test_tool");
            tool.put("description", "A test tool");
            tool.put("default", "secret-default");
            tool.put("example", "secret-example");
            tool.put("examples", List.of("ex1", "ex2"));
            tool.put("inputSchema", Map.of("type", "object"));

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com", null, List.of(tool), false);

            Map<String, Object> outTool = result.toolsSnapshot.get(0);
            assertEquals("test_tool", outTool.get("name"));
            assertEquals("A test tool", outTool.get("description"));
            assertNull(outTool.get("default"));
            assertNull(outTool.get("example"));
            assertNull(outTool.get("examples"));
            assertNotNull(outTool.get("inputSchema"));
        }

        @Test
        @DisplayName("P-01: 工具 schema default 审计路径带索引与 schema 上下文，不进 pendingPaths")
        void toolDefaultAuditPathHasContext() {
            Map<String, Object> delayProp = new LinkedHashMap<>();
            delayProp.put("title", "Delay");
            delayProp.put("type", "number");
            delayProp.put("default", 1);
            Map<String, Object> props = new LinkedHashMap<>();
            props.put("delay", delayProp);
            Map<String, Object> inputSchema = new LinkedHashMap<>();
            inputSchema.put("type", "object");
            inputSchema.put("properties", props);
            Map<String, Object> tool = new LinkedHashMap<>();
            tool.put("name", "slow");
            tool.put("inputSchema", inputSchema);

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", null, List.of(tool), false);

            // 审计路径带工具索引与 inputSchema/properties/参数名上下文（#1785：无上下文
            // 的 /tools/default 不可定位，且重复追加无去重）
            assertEquals(List.of("/tools/0/inputSchema/properties/delay/default"),
                new java.util.ArrayList<>(result.redactedPaths));
            // 工具 schema 样例清理属于安全审计，不是目标环境待补配路径（#1785）
            assertTrue(result.pendingPaths.isEmpty());
        }

        @Test
        @DisplayName("P-02: 多个工具的 default 审计路径按各自上下文区分")
        void toolDefaultAuditPathsDistinctPerTool() {
            Map<String, Object> toolA = new LinkedHashMap<>();
            toolA.put("name", "slow");
            toolA.put("default", "a");
            Map<String, Object> toolB = new LinkedHashMap<>();
            toolB.put("name", "reset");
            toolB.put("default", "b");

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", null, List.of(toolA, toolB), false);

            assertEquals(2, result.redactedPaths.size());
            assertTrue(result.redactedPaths.contains("/tools/0/default"));
            assertTrue(result.redactedPaths.contains("/tools/1/default"));
            assertTrue(result.pendingPaths.isEmpty());
        }

        @Test
        @DisplayName("P-03: env 非空值进 redactedPaths 且进 pendingPaths（目标环境需重填）")
        void envValueMarkedPending() {
            Map<String, Object> env = new LinkedHashMap<>();
            env.put("API_KEY", "sk-12345678");
            Map<String, Object> config = serverConfig(node(null, env));

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", config, List.of(), false);

            assertTrue(result.redactedPaths.stream().anyMatch(p -> p.endsWith("/env/API_KEY")));
            // #1785：env 值导出时被清空，目标环境必须重新填写，须提示待补配
            assertTrue(result.pendingPaths.stream().anyMatch(p -> p.endsWith("/env/API_KEY")));
        }

        @Test
        @DisplayName("P-04: 非敏感头值被清空同样进 pendingPaths（导出策略为全部头值剔除）")
        void nonSensitiveHeaderMarkedPending() {
            Map<String, Object> headers = new LinkedHashMap<>();
            headers.put("X-Custom", "custom-value");
            Map<String, Object> config = serverConfig(node(headers, null));

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp", config, List.of(), false);

            assertTrue(result.redactedPaths.stream().anyMatch(p -> p.endsWith("/headers/X-Custom")));
            assertTrue(result.pendingPaths.stream().anyMatch(p -> p.endsWith("/headers/X-Custom")));
        }

        @Test
        @DisplayName("P-05: URL query 值清理进 redactedPaths（审计）与 pendingPaths（待补配）")
        void urlQueryMarkedRedactedAndPending() {
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp?token=abc", null, List.of(), false);

            // #1785：redacted=所有被清理路径（审计），query 值被清空也应在审计清单
            assertTrue(result.redactedPaths.stream().anyMatch(p -> p.equals("/url/query/token")));
            assertTrue(result.pendingPaths.stream().anyMatch(p -> p.equals("/url/query/token")));
        }

        @Test
        @DisplayName("P-06: URL 同名 query 参数只记录一条路径（去重）")
        void duplicateQueryPathDeduplicated() {
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com/mcp?token=abc&token=xyz", null, List.of(), false);

            assertEquals(1, result.pendingPaths.stream().filter("/url/query/token"::equals).count());
            assertEquals(1, result.redactedPaths.stream().filter("/url/query/token"::equals).count());
        }

        @Test
        @DisplayName("有鉴权头时 requiresAuth=true")
        void sensitiveHeaderTriggersAuthFlag() {
            Map<String, Object> headers = new LinkedHashMap<>();
            headers.put("Authorization", "Bearer token");
            Map<String, Object> config = serverConfig(node(headers, null));
            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com", config, List.of(), false);
            assertTrue(result.requiresAuth);
        }

        @Test
        @DisplayName("未知结构节点键不透传（记录路径）")
        void unknownNodeKeyNotPassedThrough() {
            Map<String, Object> n = node("https://example.com/mcp");
            n.put("unknown_custom_field", "some-value");
            Map<String, Object> config = serverConfig(n);

            McpTransferSanitizer.SanitizeResult result =
                sanitizer.sanitizeForExport("https://example.com", config, List.of(), false);

            Map<String, Object> outNode = getNode(result);
            assertFalse(outNode.containsKey("unknown_custom_field"));
        }
    }

    // ================================================================ 导入侧：安全契约

    @Nested
    @DisplayName("validateImportSafety")
    class ValidateImportSafety {

        @Test
        @DisplayName("S-06: 文件携带 authInfo 字段被拒绝")
        void authInfoFieldRejected() {
            Map<String, Object> config = serverConfig(node("https://example.com/mcp"));
            config.put("authInfo", "some-auth-data");
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            AgentStudioException e = assertThrows(AgentStudioException.class,
                () -> sanitizer.validateImportSafety(def));
            assertEquals(StudioError.MCP_TRANSFER_UNSAFE_CONFIG, e.getErrorCode());
        }

        @ParameterizedTest
        @ValueSource(strings = {"auth", "token", "password", "secret", "credentials"})
        @DisplayName("S-06: 顶层凭据字段名被拒绝（参数化）")
        void credentialFieldNamesRejected(String fieldName) {
            Map<String, Object> config = serverConfig(node("https://example.com/mcp"));
            config.put(fieldName, "some-value");
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("S-02: 文件携带非空头值被拒绝")
        void nonEmptyHeaderValueRejected() {
            Map<String, Object> headers = new LinkedHashMap<>();
            headers.put("Authorization", "Bearer injected-token");
            Map<String, Object> config = serverConfig(node(headers, null));
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("S-04: 文件携带非空 env 值被拒绝")
        void nonEmptyEnvValueRejected() {
            Map<String, Object> env = new LinkedHashMap<>();
            env.put("API_KEY", "injected-key");
            Map<String, Object> config = serverConfig(node(null, env));
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("S-03: 文件 URL 携带 userinfo 被拒绝")
        void urlUserinfoRejected() {
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://user:pass@example.com/mcp", null);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("S-03: 文件 URL 携带非空 query 值被拒绝")
        void nonEmptyUrlQueryRejected() {
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp?token=injected", null);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("S-03: 空 query 值（token=）不拒绝")
        void emptyUrlQueryAccepted() {
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp?token=", null);
            // validateImportSafety 不抛异常即通过（URL 安全性单独校验）
            assertDoesNotThrow(() -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("多个 mcpServers 节点被拒绝（配置歧义）")
        void multipleServiceNodesRejected() {
            Map<String, Object> config = new LinkedHashMap<>();
            Map<String, Object> servers = new LinkedHashMap<>();
            servers.put("node1", node("https://example.com/1"));
            servers.put("node2", node("https://example.com/2"));
            config.put("mcpServers", servers);
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertThrows(AgentStudioException.class, () -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("标准形态（无凭据、空头值）通过校验")
        void cleanDefinitionAccepted() {
            Map<String, Object> headers = new LinkedHashMap<>();
            headers.put("Authorization", "");
            Map<String, Object> env = new LinkedHashMap<>();
            env.put("API_KEY", "");
            Map<String, Object> config = serverConfig(node(headers, env));
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertDoesNotThrow(() -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("R-01: 节点 URL 携带 userinfo 被拒绝（与顶层 URL 对称）")
        void nodeUrlUserInfoRejected() {
            Map<String, Object> config = serverConfig(node("https://user:pass@example.com/mcp"));
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            AgentStudioException e = assertThrows(AgentStudioException.class,
                () -> sanitizer.validateImportSafety(def));
            assertEquals(StudioError.MCP_TRANSFER_UNSAFE_CONFIG, e.getErrorCode());
        }

        @Test
        @DisplayName("R-02: args 内嵌非字符串元素被拒绝（对象借 args 绕过键名检查）")
        void argsNonStringElementRejected() {
            Map<String, Object> n = new LinkedHashMap<>();
            n.put("args", List.of(Map.of("token", "injected")));
            Map<String, Object> config = serverConfig(n);
            McpTransferServiceDefinition def =
                definition("test", "NPX", "stdio", null, config);
            AgentStudioException e = assertThrows(AgentStudioException.class,
                () -> sanitizer.validateImportSafety(def));
            assertEquals(StudioError.MCP_TRANSFER_UNSAFE_CONFIG, e.getErrorCode());
        }

        @Test
        @DisplayName("R-03: 列表内嵌套对象的凭据键被拒绝（List 递归）")
        void credentialKeyInsideListRejected() {
            // 顶层未知列表字段：非 mcpServers 区域，列表内对象的凭据键须被键名检查覆盖
            Map<String, Object> config = new LinkedHashMap<>();
            config.put("extraList", List.of(Map.of("apiKey", "injected")));
            Map<String, Object> servers = new LinkedHashMap<>();
            servers.put("test-service", node("https://example.com/mcp"));
            config.put("mcpServers", servers);
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            AgentStudioException e = assertThrows(AgentStudioException.class,
                () -> sanitizer.validateImportSafety(def));
            assertEquals(StudioError.MCP_TRANSFER_UNSAFE_CONFIG, e.getErrorCode());
        }

        @Test
        @DisplayName("R-04: mcpServers 下的服务名（如 credentials）不按凭据字段名误拒")
        void serviceNameNotTreatedAsCredentialKey() {
            // 修复前 "mcpServers".equals(lowerKey) 恒 false，服务名会被当凭据键误拒（fail-closed 误报）
            Map<String, Object> config = new LinkedHashMap<>();
            Map<String, Object> servers = new LinkedHashMap<>();
            servers.put("credentials-proxy", node("https://example.com/mcp"));
            config.put("mcpServers", servers);
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://example.com/mcp", config);
            assertDoesNotThrow(() -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("R-06: 内嵌占位符 URL 被拒（占位符 fail-open 修复）")
        void embeddedPlaceholderQueryValueRejected() {
            // 修复前：URL 只要含 ${_env. 即整体跳过 userinfo/query 校验，
            // https://${_env.x}?token=secret 可通过；修复后按普通 URL 校验——
            // 未转义花括号在任何 URI 部位都解析失败，内嵌占位符整类在此即被拒
            // （fail-closed：FIELD_INVALID）
            McpTransferServiceDefinition def =
                definition("test", "SSE", "sse", "https://${_env.x}?token=secret", null);
            AgentStudioException e = assertThrows(AgentStudioException.class,
                () -> sanitizer.validateImportSafety(def));
            assertEquals(StudioError.MCP_TRANSFER_FIELD_INVALID, e.getErrorCode());
        }

        @Test
        @DisplayName("R-07: 整串占位符 URL 通过导入校验（目标环境解析后出站前另校）")
        void wholeFormPlaceholderAccepted() {
            McpTransferServiceDefinition def = definition("test", "SSE", "sse",
                "${_env.plugin_url_params.MCP_URL}", serverConfig(node("https://example.com/mcp")));
            assertDoesNotThrow(() -> sanitizer.validateImportSafety(def));
        }

        @Test
        @DisplayName("R-08: headers/env/args/url 类型不匹配一律拒绝（fail-closed）")
        void typeMismatchValuesRejected() {
            // headers 为字符串
            Map<String, Object> n1 = new LinkedHashMap<>();
            n1.put("headers", "not-a-map");
            assertThrows(AgentStudioException.class, () -> sanitizer
                .validateImportSafety(definition("t", "SSE", "sse", "https://example.com/mcp",
                    serverConfig(n1))));

            // env 为字符串
            Map<String, Object> n2 = new LinkedHashMap<>();
            n2.put("env", "not-a-map");
            assertThrows(AgentStudioException.class, () -> sanitizer
                .validateImportSafety(definition("t", "SSE", "sse", "https://example.com/mcp",
                    serverConfig(n2))));

            // args 为对象（如 {"token":"secret"}）
            Map<String, Object> n3 = new LinkedHashMap<>();
            n3.put("args", Map.of("token", "secret"));
            assertThrows(AgentStudioException.class, () -> sanitizer
                .validateImportSafety(definition("t", "SSE", "sse", "https://example.com/mcp",
                    serverConfig(n3))));

            // url 为数字
            Map<String, Object> n4 = new LinkedHashMap<>();
            n4.put("url", 12345);
            assertThrows(AgentStudioException.class, () -> sanitizer
                .validateImportSafety(definition("t", "SSE", "sse", "https://example.com/mcp",
                    serverConfig(n4))));
        }
    }

    // ================================================================ 二次扫描

    @Nested
    @DisplayName("scanForKnownSecrets")
    class ScanForKnownSecrets {

        @Test
        @DisplayName("S-07: 已知秘密值命中即拒绝")
        void knownSecretRejected() {
            String file = "{\"name\":\"test\",\"description\":\"some content with my-secret-value inside\"}";
            assertThrows(AgentStudioException.class,
                () -> sanitizer.scanForKnownSecrets(file, List.of("my-secret-value")));
        }

        @Test
        @DisplayName("已知秘密值未命中则通过")
        void noSecretMatchAccepted() {
            String file = "{\"name\":\"test\"}";
            assertDoesNotThrow(() -> sanitizer.scanForKnownSecrets(file, List.of("not-present-secret")));
        }

        @Test
        @DisplayName("短于 6 字符的秘密不参与扫描")
        void shortSecretsSkipped() {
            String file = "{\"name\":\"abc\"}";
            assertDoesNotThrow(() -> sanitizer.scanForKnownSecrets(file, List.of("abc")));
        }
    }

    // ================================================================ util

    @SuppressWarnings("unchecked")
    private Map<String, Object> getNode(McpTransferSanitizer.SanitizeResult result) {
        Map<String, Object> servers = (Map<String, Object>) result.serverConfig.get("mcpServers");
        return (Map<String, Object>) servers.values().iterator().next();
    }
}

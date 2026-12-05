/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.transfer;

import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.dto.McpTransferExportReq;
import com.openjiuwen.studio.agent.manager.dto.McpTransferLine;
import com.openjiuwen.studio.agent.manager.dto.McpTransferServiceDefinition;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;
import com.openjiuwen.studio.agent.manager.mapper.McpServiceMapper;
import com.openjiuwen.studio.agent.manager.service.mcp.McpServiceManager;
import com.openjiuwen.studio.agent.manager.service.mcp.auth.IMcpBase;
import com.openjiuwen.studio.agent.manager.service.mcp.auth.McpBaseImpl;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServiceDao;
import com.openjiuwen.studio.agent.manager.utils.McpJsonUtils;
import com.openjiuwen.studio.common.service.service.EncryptionAdapter;

import java.util.List;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockedStatic;
import org.mockito.Mockito;
import org.mockito.Spy;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.test.util.ReflectionTestUtils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.when;

/**
 * #1785 导出投影与导入待补配接线回归：
 *
 * 1. 导出：requires_auth_configuration 由「有效鉴权」判定（空对象 {} 不算鉴权）；
 *    redacted_fields（安全审计）与 pending_fields（待补配）分别落文件。
 * 2. 导入：import_config_paths 只取 pending_fields（去重），不再复用 redacted_fields。
 */
@DisplayName("McpTransferService 导出投影与导入待补配接线（#1785）")
@ExtendWith(MockitoExtension.class)
class McpTransferServiceExportImportTest {

    private static final String PLAIN_CONFIG =
        "{\"mcpServers\":{\"svc\":{\"url\":\"https://example.com/mcp\"}}}";

    @Mock
    private McpServiceDao serviceDao;

    @Mock
    private McpServiceMapper serviceMapper;

    @Mock
    private EncryptionAdapter encryptionAdapter;

    @Mock
    private McpOperationDao operationDao;

    @Mock
    private McpServiceManager mcpServiceManager;

    @Spy
    private McpTransferSanitizer sanitizer = new McpTransferSanitizer();

    /** 有效鉴权判定走真实实现（纯函数，不依赖注入字段） */
    @Spy
    private IMcpBase mcpBase = new McpBaseImpl();

    @InjectMocks
    private McpTransferService service;

    @BeforeEach
    void setUp() {
        // @Value 字段不被 @InjectMocks 注入，导入配额校验依赖它
        ReflectionTestUtils.setField(service, "mcpQuota", "30");
    }

    // ================================================================ helpers

    private McpServiceEntity sseEntity(String name, AuthInfo authInfo, String toolsJson) {
        McpServiceEntity entity = new McpServiceEntity();
        entity.setId(name);
        entity.setName(name);
        entity.setNameEn(name);
        entity.setOrgType("SSE");
        entity.setDeployType("sse");
        entity.setFcInstanceUrl("https://example.com/mcp");
        entity.setServerConfig("encrypted-config");
        entity.setTools(toolsJson);
        entity.setAuthInfo(authInfo);
        return entity;
    }

    private static AuthInfo serviceAuth() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
        authInfo.setDomain(AuthInfo.DomainEnum.HEADERS);
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setTargetName("Authorization");
        keyInfo.setAuthKey("secret-key");
        authInfo.setAuthKeys(List.of(keyInfo));
        return authInfo;
    }

    private McpTransferExportReq allSelection() {
        return new McpTransferExportReq().setSelection(McpTransferExportReq.SELECTION_ALL);
    }

    private McpTransferServiceDefinition exportedPayload(String jsonl) {
        McpTransferLine line = McpJsonUtils.fromJson(jsonl.trim(), McpTransferLine.class);
        return line.getPayload();
    }

    private McpTransferServiceDefinition definitionForImport(Boolean requiresAuth, List<String> redacted,
        List<String> pending) {
        McpTransferServiceDefinition def = new McpTransferServiceDefinition();
        def.setName("imported-svc");
        def.setOrgType("SSE");
        def.setDeployType("sse");
        def.setUrl("https://example.com/mcp");
        def.setServerConfig(McpJsonUtils.toMap(PLAIN_CONFIG, String.class, Object.class));
        def.setToolsSnapshot(List.of());
        def.setRequiresAuthConfiguration(requiresAuth);
        def.setRedactedFields(redacted);
        def.setPendingFields(pending);
        return def;
    }

    private static String line(McpTransferServiceDefinition def) {
        McpTransferLine l = new McpTransferLine();
        l.setImportType(McpTransferLine.IMPORT_TYPE_VALUE);
        l.setVersion(McpTransferLine.CURRENT_VERSION);
        l.setPayload(def);
        return McpJsonUtils.toJson(l) + "\n";
    }

    // ================================================================ 导出侧

    @Test
    @DisplayName("E-01: auth_info={} + 工具 schema default → requires_auth=false、redacted 带上下文、pending 为空")
    void exportEmptyAuthWithToolDefaults() {
        String tools = "[{\"name\":\"slow\",\"inputSchema\":{\"type\":\"object\",\"properties\":"
            + "{\"delay\":{\"title\":\"Delay\",\"type\":\"number\",\"default\":1}}}}]";
        McpServiceEntity entity = sseEntity("svc-empty", new AuthInfo(), tools);
        when(serviceDao.listMcpServiceForExport(any(), any(), any(), any()))
            .thenReturn(List.of(entity));
        when(encryptionAdapter.decrypt("encrypted-config")).thenReturn(PLAIN_CONFIG);

        String jsonl;
        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            jsonl = service.exportServices("project-1", "ws-1", allSelection());
        }

        McpTransferServiceDefinition def = exportedPayload(jsonl);
        // #1785：空鉴权对象不得触发待补配提示
        assertFalse(def.getRequiresAuthConfiguration());
        // 工具 schema 清理只进审计清单（带上下文），不进待补配
        assertEquals(List.of("/tools/0/inputSchema/properties/delay/default"), def.getRedactedFields());
        assertTrue(def.getPendingFields().isEmpty());
    }

    @Test
    @DisplayName("E-02: 有效 SERVICE 鉴权 → requires_auth=true")
    void exportServiceAuthRequiresAuth() {
        McpServiceEntity entity = sseEntity("svc-auth", serviceAuth(), "[]");
        when(serviceDao.listMcpServiceForExport(any(), any(), any(), any()))
            .thenReturn(List.of(entity));
        when(encryptionAdapter.decrypt("encrypted-config")).thenReturn(PLAIN_CONFIG);

        String jsonl;
        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            jsonl = service.exportServices("project-1", "ws-1", allSelection());
        }

        McpTransferServiceDefinition def = exportedPayload(jsonl);
        assertTrue(def.getRequiresAuthConfiguration());
    }

    @Test
    @DisplayName("E-03: env 非空值 → pending_fields 含 env 路径（与 redacted 同记）")
    void exportEnvValueGoesToPendingFields() {
        String configWithEnv = "{\"mcpServers\":{\"svc\":{\"url\":\"https://example.com/mcp\","
            + "\"env\":{\"API_KEY\":\"sk-12345678\"}}}}";
        McpServiceEntity entity = sseEntity("svc-env", null, "[]");
        when(serviceDao.listMcpServiceForExport(any(), any(), any(), any()))
            .thenReturn(List.of(entity));
        when(encryptionAdapter.decrypt("encrypted-config")).thenReturn(configWithEnv);

        String jsonl;
        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            jsonl = service.exportServices("project-1", "ws-1", allSelection());
        }

        McpTransferServiceDefinition def = exportedPayload(jsonl);
        assertTrue(def.getRedactedFields().stream().anyMatch(p -> p.endsWith("/env/API_KEY")));
        assertTrue(def.getPendingFields().stream().anyMatch(p -> p.endsWith("/env/API_KEY")));
    }

    // ================================================================ 导入侧

    @Test
    @DisplayName("I-01: import_config_paths 取 pending_fields 且去重")
    void importPathsComeFromPendingFieldsDeduplicated() {
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/tools/0/default"),
            List.of("/server_config/mcpServers/svc/env/API_KEY",
                "/server_config/mcpServers/svc/env/API_KEY"));
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        assertTrue(created.getImportConfigPending());
        // 去重后只保留一条
        assertEquals("/server_config/mcpServers/svc/env/API_KEY", created.getImportConfigPaths());
    }

    @Test
    @DisplayName("I-02: requires_auth=false 且仅有工具脱敏 redacted → import_config_paths 为空、pending=false")
    void importWithoutRealPendingPaths() {
        McpTransferServiceDefinition def = definitionForImport(false,
            List.of("/tools/0/default", "/tools/1/default"), List.of());
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        assertFalse(created.getImportConfigPending());
        // #1785：redacted（审计清单）不得写入待补配路径
        assertNull(created.getImportConfigPaths());
    }

    @Test
    @DisplayName("I-03: 旧格式文件（仅 redacted_fields 无 pending_fields）→ 不再落入 import_config_paths")
    void legacyFileRedactedFieldsIgnoredForPaths() {
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/tools/default", "/tools/default", "/tools/default"), null);
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        // requires_auth=true 仍标记待补配确认，但不再展示审计路径
        assertTrue(created.getImportConfigPending());
        assertNull(created.getImportConfigPaths());
    }

    @Test
    @DisplayName("PR 2827 评审 E: 旧格式文件 redacted_fields 中的真实路径回退（过滤 /tools/ 后生效）")
    void legacyFileRealPathsFallBackFromRedacted() {
        // 旧版本导出文件没有 pending_fields，真实待补配路径记在 redacted_fields 中
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/tools/default",
                "/server_config/mcpServers/svc/env/API_KEY",
                "/server_config/mcpServers/svc/headers/Authorization"), null);
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        // /tools/ 审计路径剔除，真实路径保留（顺序保持）
        assertEquals("/server_config/mcpServers/svc/env/API_KEY,"
            + "/server_config/mcpServers/svc/headers/Authorization", created.getImportConfigPaths());
    }

    @Test
    @DisplayName("PR 2827 二轮评审: 旧文件回退只保留可补配路径（排除 /url/userinfo、/url/fragment、未知节点键）")
    void legacyFileFallbackExcludesNonRequirableAuditPaths() {
        // 旧版 redacted_fields 还混有不可回填的安全审计路径：
        // /url/userinfo、/url/fragment（整体剔除）、节点未知键（不可投影）
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/tools/default",
                "/url/userinfo",
                "/url/fragment",
                "/server_config/mcpServers/svc/unknown_key",
                "/server_config/mcpServers/svc/env/API_KEY",
                "/server_config/mcpServers/svc/headers/Authorization",
                "/server_config/mcpServers/svc/args/--token"), null);
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        // 仅 env/headers/args 等目标环境可重填的路径进入待补配展示
        assertEquals("/server_config/mcpServers/svc/env/API_KEY,"
            + "/server_config/mcpServers/svc/headers/Authorization,"
            + "/server_config/mcpServers/svc/args/--token", created.getImportConfigPaths());
    }

    @Test
    @DisplayName("旧格式文件 redacted 中的 URL query 路径仍可回退（可补配）")
    void legacyFileFallbackKeepsUrlQueryPaths() {
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/url/query/token"), null);
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        assertEquals("/url/query/token", captor.getValue().getImportConfigPaths());
    }

    @Test
    @DisplayName("PR 2827 三轮评审: pending_fields=[] 视为明确无待补配，不回退 redacted_fields")
    void emptyPendingFieldsDoesNotFallBackToRedacted() {
        // 新格式导出总会写出 pending_fields:[]（Jackson 默认序列化空列表）；
        // 空列表语义 = 明确无待补配路径，不得回退 redacted（审计清单）——
        // 否则语义分离在 pending 为空的新格式文件上被重新击穿
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of("/server_config/mcpServers/svc/env/API_KEY"), List.of());
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        assertNull(captor.getValue().getImportConfigPaths());
    }

    @Test
    @DisplayName("PR 2827 评审 F: pending_fields 含 null/空白元素时过滤（不产出字面 \"null\" 坏路径）")
    void pendingFieldsNullAndBlankElementsFiltered() {
        McpTransferServiceDefinition def = definitionForImport(true,
            List.of(),
            java.util.Arrays.asList("/env/API_KEY", null, "  "));
        when(serviceDao.getMcpServiceCountByTenantId(anyString())).thenReturn(0L);
        when(serviceDao.listMcpServiceByTenant(anyString(), anyString())).thenReturn(List.of());

        try (MockedStatic<RequestContextUtils> ctx = Mockito.mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("tenant-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("user-1");
            service.importServices("project-1", "ws-1", line(def));
        }

        ArgumentCaptor<McpServiceEntity> captor = ArgumentCaptor.forClass(McpServiceEntity.class);
        Mockito.verify(serviceMapper).insert(captor.capture());
        McpServiceEntity created = captor.getValue();
        assertEquals("/env/API_KEY", created.getImportConfigPaths());
    }
}

/* Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved. */
package com.openjiuwen.studio.agent.agentbase.service;

import static com.openjiuwen.studio.agent.agentbase.converter.KbConnectionConverter.DEFAULT_CONNECTION_ID;
import static com.openjiuwen.studio.agent.foundation.connection.constants.ConnectorTypeEnum.OPENJIUWEN_INSIDE;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.agentbase.converter.KbConnectionConverter;
import com.openjiuwen.studio.agent.agentbase.entity.KnowledgeBaseConnectionEntity;
import com.openjiuwen.studio.agent.agentbase.entity.KnowledgeBaseConnectorEntity;
import com.openjiuwen.studio.agent.agentbase.entity.KnowledgeBaseEntity;
import com.openjiuwen.studio.agent.agentbase.mapper.KnowledgeBaseConnectionMapper;
import com.openjiuwen.studio.agent.agentbase.mapper.KnowledgeBaseConnectorMapper;
import com.openjiuwen.studio.agent.agentbase.mapper.KnowledgeBaseMapper;
import com.openjiuwen.studio.agent.agentbase.service.knowledgerepo.LakeSearchService;
import com.openjiuwen.studio.agent.agentbase.service.knowledgerepo.knowledgesourceprovider.LakeSearchConnectionProvider;
import com.openjiuwen.studio.agent.agentbase.service.validate.KnowledgeBaseConnectionValidateService;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.dto.ConnectionParamInfo;
import com.openjiuwen.studio.agent.manager.dto.UpdateDefaultKnowledgeBaseConnectionRequestBody;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.MockedStatic;
import org.mockito.Mockito;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.Collections;
import java.util.List;

/**
 * 校验 OpenJiuwenInside 默认连接启动同步与更新时保留 model_config，
 * 复用 selectByConnectionId 避免全表扫描，并按租户/项目隔离避免跨租户串用。
 */
class KnowledgeBaseConnectionConfigMgmtImplTest {

    private KnowledgeBaseConnectionValidateService validateService;
    private KbConnectionConverter converter;
    private KnowledgeBaseConnectionMapper connectionMapper;
    private KnowledgeBaseConnectorMapper connectorMapper;
    private KnowledgeBaseMapper knowledgeBaseMapper;
    private KbConnectionStorageService storageService;
    private KnowledgeBaseConnectionConfigMgmtImpl mgmtService;

    @BeforeEach
    void setUp() {
        validateService = mock(KnowledgeBaseConnectionValidateService.class);
        converter = mock(KbConnectionConverter.class);
        connectionMapper = mock(KnowledgeBaseConnectionMapper.class);
        connectorMapper = mock(KnowledgeBaseConnectorMapper.class);
        knowledgeBaseMapper = mock(KnowledgeBaseMapper.class);
        storageService = mock(KbConnectionStorageService.class);

        mgmtService = new KnowledgeBaseConnectionConfigMgmtImpl(
            validateService,
            converter,
            connectionMapper,
            connectorMapper,
            knowledgeBaseMapper,
            mock(LakeSearchService.class),
            mock(LakeSearchConnectionProvider.class),
            storageService
        );
        ReflectionTestUtils.setField(mgmtService, "envType", "custom");
        ReflectionTestUtils.setField(mgmtService, "authMode", "openjiuwen");
    }

    @Test
    void syncOpenJiuwenInsideConnection_skipsOverwriteWhenObsAlreadyHasModelConfig() {
        KnowledgeBaseConnectionEntity dbConn = new KnowledgeBaseConnectionEntity();
        dbConn.setId(DEFAULT_CONNECTION_ID);
        dbConn.setConnectorId(OPENJIUWEN_INSIDE.getValue());

        when(connectionMapper.findDefaultConnection(OPENJIUWEN_INSIDE.getValue()))
            .thenReturn(List.of(dbConn));
        when(storageService.hasOpenJiuwenModelConfig(DEFAULT_CONNECTION_ID))
            .thenReturn(true);

        ReflectionTestUtils.invokeMethod(mgmtService, "syncOpenJiuwenInsideConnection");

        verify(knowledgeBaseMapper, never()).selectByConnectionId(any());
        verify(knowledgeBaseMapper, never()).selectAll();
        verify(storageService, never()).writeOpenJiuwenConnectionToObs(any(), any());
        verify(storageService, never()).writeConnectionToObs(any(), any(), any(), any());
    }

    @Test
    void syncOpenJiuwenInsideConnection_usesSelectByConnectionIdAndScopesByDomain() {
        KnowledgeBaseConnectionEntity dbConn = new KnowledgeBaseConnectionEntity();
        dbConn.setId(DEFAULT_CONNECTION_ID);
        dbConn.setConnectorId(OPENJIUWEN_INSIDE.getValue());
        dbConn.setDomainId("domain-a");

        KnowledgeBaseEntity otherTenantKb = KnowledgeBaseEntity.builder()
            .id("kb-other-tenant")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-b")
            .embeddingModelServiceId("embed-b")
            .workspaceId("ws-b")
            .updateTime(9999L)
            .build();
        KnowledgeBaseEntity targetKb = KnowledgeBaseEntity.builder()
            .id("kb-domain-a")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-a")
            .embeddingModelServiceId("embed-a")
            .workspaceId("ws-a")
            .updateTime(2000L)
            .build();

        when(connectionMapper.findDefaultConnection(OPENJIUWEN_INSIDE.getValue()))
            .thenReturn(List.of(dbConn));
        when(connectorMapper.find(OPENJIUWEN_INSIDE.getValue()))
            .thenReturn(new KnowledgeBaseConnectorEntity());
        when(storageService.hasOpenJiuwenModelConfig(DEFAULT_CONNECTION_ID))
            .thenReturn(false);
        when(knowledgeBaseMapper.selectByConnectionId(DEFAULT_CONNECTION_ID))
            .thenReturn(List.of(otherTenantKb, targetKb));

        ReflectionTestUtils.invokeMethod(mgmtService, "syncOpenJiuwenInsideConnection");

        verify(knowledgeBaseMapper, never()).selectAll();
        verify(storageService).writeOpenJiuwenConnectionToObs(DEFAULT_CONNECTION_ID, targetKb);
        verify(storageService, never()).writeConnectionToObs(any(), any(), any(), any());
    }

    @Test
    void syncOpenJiuwenInsideConnection_refusesCrossTenantGuessWhenMultipleDomainsShareGlobalConnection() {
        KnowledgeBaseConnectionEntity dbConn = new KnowledgeBaseConnectionEntity();
        dbConn.setId(DEFAULT_CONNECTION_ID);
        dbConn.setConnectorId(OPENJIUWEN_INSIDE.getValue());
        dbConn.setDomainId(null);

        KnowledgeBaseEntity tenantAKb = KnowledgeBaseEntity.builder()
            .id("kb-a")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-a")
            .embeddingModelServiceId("embed-a")
            .updateTime(1000L)
            .build();
        KnowledgeBaseEntity tenantBKb = KnowledgeBaseEntity.builder()
            .id("kb-b")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-b")
            .embeddingModelServiceId("embed-b")
            .updateTime(2000L)
            .build();

        when(connectionMapper.findDefaultConnection(OPENJIUWEN_INSIDE.getValue()))
            .thenReturn(List.of(dbConn));
        when(storageService.hasOpenJiuwenModelConfig(DEFAULT_CONNECTION_ID))
            .thenReturn(false);
        when(knowledgeBaseMapper.selectByConnectionId(DEFAULT_CONNECTION_ID))
            .thenReturn(List.of(tenantAKb, tenantBKb));

        ReflectionTestUtils.invokeMethod(mgmtService, "syncOpenJiuwenInsideConnection");

        verify(storageService, never()).writeOpenJiuwenConnectionToObs(any(), any());
        verify(storageService).writeConnectionToObs(dbConn, "inside", "OpenJiuwen", null);
    }

    @Test
    void syncOpenJiuwenInsideConnection_restoresFromSingleTenantKbWithoutDbConnectionRow() {
        KnowledgeBaseEntity kb = KnowledgeBaseEntity.builder()
            .id("kb-1")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-a")
            .embeddingModelServiceId("embed-001")
            .workspaceId("ws-1")
            .createTime(1000L)
            .build();

        when(connectionMapper.findDefaultConnection(OPENJIUWEN_INSIDE.getValue()))
            .thenReturn(Collections.emptyList());
        when(storageService.hasOpenJiuwenModelConfig(DEFAULT_CONNECTION_ID))
            .thenReturn(false);
        when(knowledgeBaseMapper.selectByConnectionId(DEFAULT_CONNECTION_ID))
            .thenReturn(List.of(kb));

        ReflectionTestUtils.invokeMethod(mgmtService, "syncOpenJiuwenInsideConnection");

        verify(knowledgeBaseMapper, never()).selectAll();
        verify(storageService).writeOpenJiuwenConnectionToObs(DEFAULT_CONNECTION_ID, kb);
        verify(storageService, never()).writeConnectionToObs(any(), any(), any(), any());
    }

    @Test
    void updateDefaultKnowledgeBaseConnection_scopesByProjectAndPreservesOpenJiuwenModelConfig() {
        UpdateDefaultKnowledgeBaseConnectionRequestBody body =
            new UpdateDefaultKnowledgeBaseConnectionRequestBody();
        body.setChanged(true);
        body.setConnectorId(OPENJIUWEN_INSIDE.getValue());
        body.setParams(List.of(new ConnectionParamInfo()));

        KnowledgeBaseConnectionEntity mapped = new KnowledgeBaseConnectionEntity();
        mapped.setId(DEFAULT_CONNECTION_ID);
        mapped.setConnectorId(OPENJIUWEN_INSIDE.getValue());
        mapped.setDomainId("domain-a");

        KnowledgeBaseEntity otherProjectKb = KnowledgeBaseEntity.builder()
            .id("kb-other-proj")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-a")
            .projectId("other-proj")
            .embeddingModelServiceId("embed-other")
            .updateTime(9000L)
            .build();
        KnowledgeBaseEntity targetKb = KnowledgeBaseEntity.builder()
            .id("kb-target-proj")
            .knowledgeBaseConnectionId(DEFAULT_CONNECTION_ID)
            .domainId("domain-a")
            .projectId("proj-0")
            .embeddingModelServiceId("embed-001")
            .workspaceId("ws-1")
            .updateTime(3000L)
            .build();

        when(validateService.checkAndEncryptedParams(eq(OPENJIUWEN_INSIDE.getValue()), any()))
            .thenReturn(body.getParams());
        when(converter.updateBodytoKnowledgeBaseConnectionEntity(body))
            .thenReturn(mapped);
        when(connectionMapper.findById(DEFAULT_CONNECTION_ID))
            .thenReturn(mapped);
        when(storageService.hasOpenJiuwenModelConfig(DEFAULT_CONNECTION_ID))
            .thenReturn(false);
        when(knowledgeBaseMapper.selectByConnectionId(DEFAULT_CONNECTION_ID))
            .thenReturn(List.of(otherProjectKb, targetKb));

        try (MockedStatic<RequestContextUtils> reqCtx = Mockito.mockStatic(RequestContextUtils.class)) {
            reqCtx.when(RequestContextUtils::getRequestUserId).thenReturn("test-user");
            mgmtService.updateDefaultKnowledgeBaseConnection("proj-0", DEFAULT_CONNECTION_ID, body);
        }

        verify(knowledgeBaseMapper, never()).selectAll();
        verify(storageService).writeOpenJiuwenConnectionToObs(DEFAULT_CONNECTION_ID, targetKb);
        verify(storageService, never()).writeConnectionToObs(any(), any(), any(), any());
    }
}

/* Copyright (c) Huawei Technologies Co., Ltd. 2024-2026. All rights reserved. */
package com.openjiuwen.studio.agent.manager.service.plugin;

import com.openjiuwen.studio.agent.common.constant.Constants;
import com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo;
import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.common.dto.auth.HisIamInfo;
import com.openjiuwen.studio.agent.common.dto.auth.HisSgov;
import com.openjiuwen.studio.agent.common.dto.auth.PluginIAMAuthInfo;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.common.redis.RedisLock;
import com.openjiuwen.studio.agent.common.utils.I18nUtil;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.common.utils.UrlCheckUtils;
import com.openjiuwen.studio.agent.manager.bo.WfImportDataWrapper;
import com.openjiuwen.studio.agent.manager.constant.CommonConstant;
import com.openjiuwen.studio.agent.manager.dto.BaseResp;
import com.openjiuwen.studio.agent.manager.dto.BatchCreatePluginToolReq;
import com.openjiuwen.studio.agent.manager.dto.BatchCreatePluginToolRsp;
import com.openjiuwen.studio.agent.manager.dto.CommonDeleteRsp;
import com.openjiuwen.studio.agent.manager.dto.CreatePluginToolReq;
import com.openjiuwen.studio.agent.manager.dto.CreatePluginToolRsp;
import com.openjiuwen.studio.agent.manager.dto.CreateVersionReq;
import com.openjiuwen.studio.agent.manager.dto.GetPluginVersionQo;
import com.openjiuwen.studio.agent.manager.dto.ImportRsp;
import com.openjiuwen.studio.agent.manager.dto.ModifyPluginReq;
import com.openjiuwen.studio.agent.manager.dto.ModifyPluginRsp;
import com.openjiuwen.studio.agent.manager.dto.ParsePluginReq;
import com.openjiuwen.studio.agent.manager.dto.PluginAuthUpdateReq;
import com.openjiuwen.studio.agent.manager.dto.PluginAuthUpdateRsp;
import com.openjiuwen.studio.agent.manager.dto.PluginListRsp;
import com.openjiuwen.studio.agent.manager.dto.PluginShelfReq;
import com.openjiuwen.studio.agent.manager.dto.RequestInfo;
import com.openjiuwen.studio.agent.manager.dto.VersionListRsp;
import com.openjiuwen.studio.agent.manager.dto.plugin.BasicInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.PluginDTO;
import com.openjiuwen.studio.agent.manager.dto.plugin.ToolInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.ToolRequestInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.UrlInfo;
import com.openjiuwen.studio.agent.manager.entity.MappingEntity;
import com.openjiuwen.studio.agent.manager.entity.ReleaseVersion;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;
import com.openjiuwen.studio.agent.manager.entity.plugin.PluginEntity;
import com.openjiuwen.studio.agent.manager.enums.ToolType;
import com.openjiuwen.studio.agent.manager.mapper.MappingMapper;
import com.openjiuwen.studio.agent.manager.mapper.OldPluginMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.mapper.ToolMapper;
import com.openjiuwen.studio.agent.manager.mapper.plugin.PluginMapper;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;
import com.openjiuwen.studio.agent.manager.service.AgentCommonService;
import com.openjiuwen.studio.agent.manager.service.AssetShelfPermissionValidator;
import com.openjiuwen.studio.agent.manager.service.AssetCategoryValidator;
import com.openjiuwen.studio.agent.manager.service.ToolManagementService;
import com.openjiuwen.studio.agent.manager.service.plugin.impl.PluginAdapterImpl;
import com.openjiuwen.studio.agent.manager.service.share.ShareInnerService;
import com.openjiuwen.studio.agent.manager.utils.JsonUtils;
import com.openjiuwen.studio.common.service.service.EncryptionAdapter;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockedStatic;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.context.MessageSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@ExtendWith(MockitoExtension.class)
class PluginServiceTest {

    @Mock
    private MgObsService mgObsService;
    @Mock
    private UrlCheckUtils urlCheckUtils;
    @Mock
    private AgentCommonService agentCommonService;
    @Mock
    private ToolManagementService toolManagementService;
    @Mock
    private PluginMapper pluginMapper;
    @Mock
    private ToolMapper toolMapper;
    @Mock
    private OldPluginMapper oldPluginMapper;
    @Mock
    private ReleaseVersionMapper releaseVersionMapper;
    @Mock
    private MappingMapper mappingMapper;
    @Mock
    private MessageSource messageSource;
    @Mock
    private I18nUtil i18nUtil;
    @Mock
    private RedisClient redisClient;
    @Mock
    private EncryptionAdapter encryptionAdapter;
    @Mock
    private com.openjiuwen.studio.agent.manager.service.plugin.IPluginBase pluginBase;
    @Mock
    private PluginAdapterImpl pluginAdapterImpl;
    @Mock
    private com.openjiuwen.studio.agent.manager.mapper.ShareResourceMapper shareResourceMapper;
    @Mock
    private com.openjiuwen.studio.agent.manager.mapper.ShareScopeMapper shareScopeMapper;
    @Mock
    private ShareInnerService shareInnerService;

    @Mock
    private AssetShelfPermissionValidator shelfPermissionValidator;

    @Mock
    private AssetCategoryValidator assetCategoryValidator;

    @InjectMocks
    private PluginService pluginService;

    @BeforeEach
    void setUp() {
        ReflectionTestUtils.setField(pluginService, "assetCategoryValidator", assetCategoryValidator);
        ReflectionTestUtils.setField(pluginService, "opSvcProjectId", "op-project-id");
        ReflectionTestUtils.setField(pluginService, "toolNameBlackList", "blacklisted");
        ReflectionTestUtils.setField(pluginService, "defaultIcon", "default-icon");
        ReflectionTestUtils.setField(pluginService, "toolMaxNum", 30);
        ReflectionTestUtils.setField(pluginService, "excludeInnerTools", "");
        ReflectionTestUtils.setField(pluginService, "importMaxLen", 100);
        ReflectionTestUtils.setField(pluginService, "releaseMaxSize", 10);
        ReflectionTestUtils.setField(pluginService, "pluginChoice", false);
        ReflectionTestUtils.setField(pluginService, "allowPluginCrossPermissionQuery", false);
        ReflectionTestUtils.setField(pluginService, "isSoftDelete", true);
        ReflectionTestUtils.setField(pluginService, "isHcs", false);
        ReflectionTestUtils.setField(pluginService, "pluginMaxFreeTrialTimes", 10);
    }

    @Test
    void testCheckPluginPermission_Exists() {
        PluginEntity pluginEntity = new PluginEntity();
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);

        assertDoesNotThrow(() -> pluginService.checkPluginPermission("proj-1", "ws-1", "p-1"));
    }

    @Test
    void testCheckPluginPermission_NotExists() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.checkPluginPermission("proj-1", "ws-1", "p-1"));
        assertEquals(StudioError.TOOL_PROJECT_DONE_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testIsPluginExist_True() {
        PluginEntity plugin = new PluginEntity();
        plugin.setTraceId("trace-1");
        when(pluginMapper.selectByTraceIdAndWorkspaceId("proj-1", "ws-1", "trace-1"))
            .thenReturn(List.of(plugin));

        Boolean result = pluginService.isPluginExist("proj-1", "ws-1", plugin);
        assertTrue(result);
    }

    @Test
    void testIsPluginExist_False() {
        PluginEntity plugin = new PluginEntity();
        plugin.setTraceId("trace-1");
        when(pluginMapper.selectByTraceIdAndWorkspaceId("proj-1", "ws-1", "trace-1"))
            .thenReturn(Collections.emptyList());

        Boolean result = pluginService.isPluginExist("proj-1", "ws-1", plugin);
        assertFalse(result);
    }

    @Test
    void testListPluginVersions_Success() {
        PluginEntity pluginEntity = new PluginEntity();
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(agentCommonService.listVersions("p-1", 10)).thenReturn(new VersionListRsp());

        VersionListRsp result = pluginService.listPluginVersions("proj-1", "p-1", "ws-1");
        assertNotNull(result);
    }

    @Test
    void testListPluginVersions_PluginNotExist() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.listPluginVersions("proj-1", "p-1", "ws-1"));
        assertEquals(StudioError.TOOL_PROJECT_DONE_NOT_EXIST, ex.getErrorCode());
    }

    /**
     * 用例描述：删除插件时插件不存在，应抛出 RESOURCE_NOT_EXISTS 异常（404）
     * 预制条件：pluginMapper.selectByPrimaryKeyAndWorkspace 返回 null
     * 输入参数：projectId=proj-1, pluginId=p-1, workspaceId=ws-1
     * 预期结果：抛出 AgentStudioException，错误码为 RESOURCE_NOT_EXISTS
     */
    @Test
    void testDeletePlugin_NotFound_ThrowsException() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.deletePlugin("proj-1", "p-1", "ws-1"));
        assertEquals(StudioError.RESOURCE_NOT_EXISTS, ex.getErrorCode());
    }

    @Test
    void testDeletePlugin_SoftDelete() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setProjectId("proj-1");

        ReleaseVersion rv = new ReleaseVersion();
        rv.setDslPath("/dsl/path1");

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(releaseVersionMapper.selectByAppId("p-1")).thenReturn(List.of(rv));

        CommonDeleteRsp result = pluginService.deletePlugin("proj-1", "p-1", "ws-1");

        assertNotNull(result);
        assertEquals("p-1", result.getId());
        verify(shareInnerService).cancelPluginShared("proj-1", "ws-1", "p-1");
        verify(mappingMapper).updateValidByResourceId("p-1");
        verify(agentCommonService).softDeleteReleaseVersionByAppId("p-1");
        verify(pluginMapper).copyToHistoryTool(eq("p-1"), eq("proj-1"), anyString());
        verify(mgObsService).deleteObsFile("/dsl/path1");
        verify(pluginMapper).deleteByPrimaryKey("p-1", "proj-1");
    }

    @Test
    void testDeletePlugin_HardDelete() {
        ReflectionTestUtils.setField(pluginService, "isSoftDelete", false);

        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setProjectId("proj-1");

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(releaseVersionMapper.selectByAppId("p-1")).thenReturn(Collections.emptyList());

        CommonDeleteRsp result = pluginService.deletePlugin("proj-1", "p-1", "ws-1");

        assertNotNull(result);
        verify(releaseVersionMapper).deleteByAppId("p-1");
        verify(pluginMapper).deleteByPrimaryKey("p-1", "proj-1");
    }

    @Test
    void testDeletePluginVersion_NotFound() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        CommonDeleteRsp result = pluginService.deletePluginVersion("proj-1", "v1", "p-1", "ws-1");
        assertNull(result);
    }

    @Test
    void testDeletePluginVersion_NoPermission() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("other-user");

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> pluginService.deletePluginVersion("proj-1", "v1", "p-1", "ws-1"));
            assertEquals(StudioError.NO_PERMISSION_DELETE_TOOL, ex.getErrorCode());
        }
    }

    @Test
    void testDeletePluginVersion_OpTenantSuccess() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("other-user");

        ReleaseVersion rv = new ReleaseVersion();
        rv.setDslPath("/dsl/path");
        rv.setVersionId("v1");

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "op-project-id", "ws-1")).thenReturn(pluginEntity);
        when(shareInnerService.cancelPluginVersionShared(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(true);
        when(releaseVersionMapper.selectByAppIdAndVersionId("p-1", "v1")).thenReturn(rv);
        when(releaseVersionMapper.selectByAppId("p-1")).thenReturn(List.of(rv));

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            CommonDeleteRsp result = pluginService.deletePluginVersion("op-project-id", "v1", "p-1", "ws-1");

            assertNotNull(result);
            assertEquals("p-1", result.getId());
            assertEquals("v1", result.getVersionId());
            verify(mgObsService).deleteObsFile("/dsl/path");
            verify(mappingMapper).updateValidByResourceIdAndVersionId("p-1", "v1");
            verify(releaseVersionMapper).deleteByAppIdAndVersionId("p-1", "v1");
        }
    }

    @Test
    void testDeleteTool_PluginNotExist() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.deleteTool("proj-1", "p-1", "t-1", "ws-1"));
        assertEquals(StudioError.TOOL_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testDeleteTool_Success() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setProjectId("proj-1");

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setToolRequestInfo(ToolRequestInfo.builder()
            .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
            .toolsInfoList(new ArrayList<>(List.of(ToolInfo.builder().toolId("0").build())))
            .build());
        pluginDTO.setToolInputSchemaList(new ArrayList<>());
        pluginDTO.setToolOutputSchemaList(new ArrayList<>());
        pluginDTO.setToolIntfTypeList(new ArrayList<>());
        pluginDTO.setToolTestStatusList(new ArrayList<>());
        pluginDTO.setIsInputList(new ArrayList<>());
        pluginDTO.setIsOutputList(new ArrayList<>());

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);

        BaseResp result = pluginService.deleteTool("proj-1", "p-1", "t-1", "ws-1");

        assertNotNull(result);
        assertEquals(200, result.getCode());
        verify(mappingMapper).updateValidByResourceIdAndVersionId("p-1#t-1", null);
    }

    @Test
    void testCheckUrl_NullRequestInfo() {
        assertDoesNotThrow(() -> pluginService.checkUrl(null, "proj-1"));
    }

    @Test
    void testCheckUrl_EmptyUrl() {
        RequestInfo requestInfo = new RequestInfo();
        requestInfo.setUrl("");

        assertDoesNotThrow(() -> pluginService.checkUrl(requestInfo, "proj-1"));
    }

    @Test
    void testCheckUrl_UrlWithPlaceholder() {
        RequestInfo requestInfo = new RequestInfo();
        requestInfo.setUrl("http://example.com/{param}");

        assertDoesNotThrow(() -> pluginService.checkUrl(requestInfo, "proj-1"));
        verify(urlCheckUtils, never()).checkUrl(anyString(), anyString());
    }

    @Test
    void testCheckUrl_ValidUrl() {
        RequestInfo requestInfo = new RequestInfo();
        requestInfo.setUrl("http://example.com/api");

        assertDoesNotThrow(() -> pluginService.checkUrl(requestInfo, "proj-1"));
        verify(urlCheckUtils).checkUrl("proj-1", "http://example.com/api");
    }

    @Test
    void testValidPlugins_Success() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.INNER.type);
        pluginEntity.setWorkspaceId("ws-1");

        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(pluginEntity);

        Set<String> ids = new HashSet<>();
        ids.add("p-1");
        assertDoesNotThrow(() -> pluginService.validPlugins(ids, "proj-1", "ws-1"));
    }

    @Test
    void testValidPlugins_NoPermission() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("other-ws");

        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(pluginEntity);

        Set<String> ids = new HashSet<>();
        ids.add("p-1");
        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.validPlugins(ids, "proj-1", "ws-1"));
        assertEquals(StudioError.TOOLS_NOT_EXIST_OR_NO_PERMISSION, ex.getErrorCode());
    }

    @Test
    void testValidPlugins_PlazaPublished_CrossWorkspaceAllowed() {
        // 资产广场已上架插件（platform_published=1）跨工作空间引用应放行（FRS-091）
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("other-ws");
        pluginEntity.setPlatformPublished(1);

        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(pluginEntity);

        Set<String> ids = new HashSet<>();
        ids.add("p-1");
        assertDoesNotThrow(() -> pluginService.validPlugins(ids, "proj-1", "ws-1"));
    }

    @Test
    void testAnonymizeAuthInfo_NullAuthInfo() {
        AuthInfo result = pluginService.anonymizeAuthInfo(null);
        assertNull(result);
    }

    @Test
    void testAnonymizeAuthInfo_ServiceScope() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setAuthKey("cipher-key");
        authInfo.setAuthKeys(List.of(keyInfo));

        when(encryptionAdapter.decrypt("cipher-key")).thenReturn("decrypted-val");

        AuthInfo result = pluginService.anonymizeAuthInfo(authInfo);
        assertNotNull(result);
        assertNotEquals("cipher-key", result.getAuthKeys().get(0).getAuthKey());
    }

    @Test
    void testAnonymizeAuthInfo_HisIamScope() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.HIS_IAM);
        HisIamInfo hisIamInfo = new HisIamInfo();
        hisIamInfo.setIamSecret("cipher-secret");
        authInfo.setHisIamInfo(hisIamInfo);

        when(encryptionAdapter.decrypt("cipher-secret")).thenReturn("decrypted-secret");

        AuthInfo result = pluginService.anonymizeAuthInfo(authInfo);
        assertNotNull(result);
        assertNotEquals("cipher-secret", result.getHisIamInfo().getIamSecret());
    }

    @Test
    void testAnonymizeAuthInfo_CustomIamScope() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.CUSTOM_IAM);
        PluginIAMAuthInfo iamInfo = new PluginIAMAuthInfo();
        iamInfo.setIamPassword("cipher-pass");
        authInfo.setCustomIamCredentials(iamInfo);

        when(encryptionAdapter.decrypt("cipher-pass")).thenReturn("decrypted-pass");

        AuthInfo result = pluginService.anonymizeAuthInfo(authInfo);
        assertNotNull(result);
        assertNotEquals("cipher-pass", result.getCustomIamCredentials().getIamPassword());
    }

    @Test
    void testEncryptedAuthInfo_ServiceScope() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setAuthKey("raw-key");
        authInfo.setAuthKeys(List.of(keyInfo));

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            when(encryptionAdapter.encrypt("raw-key", "domain-1")).thenReturn("enc-key");

            AuthInfo result = pluginService.encryptedAuthInfo(authInfo);
            assertNotNull(result);
            assertEquals("enc-key", result.getAuthKeys().get(0).getAuthKey());
        }
    }

    @Test
    void testEncryptedAuthInfo_ServiceScope_BlankKey() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setAuthKey("");
        authInfo.setAuthKeys(List.of(keyInfo));

        AuthInfo result = pluginService.encryptedAuthInfo(authInfo);
        assertNull(result);
    }

    @Test
    void testEncryptedAuthInfo_HisIamScope() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.HIS_IAM);
        HisIamInfo hisIamInfo = new HisIamInfo();
        hisIamInfo.setIamSecret("raw-secret");
        authInfo.setHisIamInfo(hisIamInfo);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            when(encryptionAdapter.encrypt("raw-secret", "domain-1")).thenReturn("enc-secret");

            AuthInfo result = pluginService.encryptedAuthInfo(authInfo);
            assertNotNull(result);
            assertEquals("enc-secret", result.getHisIamInfo().getIamSecret());
        }
    }

    @Test
    void testEncryptedAuthInfo_CustomIamScope_Password() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.CUSTOM_IAM);
        PluginIAMAuthInfo iamInfo = new PluginIAMAuthInfo();
        iamInfo.setIamPassword("raw-pass");
        iamInfo.setIamAk("raw-ak");
        authInfo.setCustomIamCredentials(iamInfo);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            when(encryptionAdapter.encrypt("raw-pass", "domain-1")).thenReturn("enc-pass");

            AuthInfo result = pluginService.encryptedAuthInfo(authInfo);
            assertNotNull(result);
            assertEquals("enc-pass", result.getCustomIamCredentials().getIamPassword());
        }
    }



    @Test
    void testCreateTool_PluginNotExist() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        CreatePluginToolReq req = new CreatePluginToolReq();
        req.setPluginId("p-1");

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testCreateTool_RejectsMissingParamDescription() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_desc_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"location\":\"Body\"}},\"required\":[\"city\"]}",
            VALID_OUTPUT_SCHEMA);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_INPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertTrue(ex.getDetails().get(0).contains("[city]"));
        assertTrue(ex.getDetails().get(0).contains("[description]"));
        verify(toolManagementService).checkToolInfo(eq("bad_desc_tool"), anyString(), anyString(), isNull(),
            eq("blocking"));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testCreateTool_RejectsInvalidLocation() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_loc_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"description\":\"城市\",\"location\":\"Invalid\"}},\"required\":[\"city\"]}",
            VALID_OUTPUT_SCHEMA);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_INPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertTrue(ex.getDetails().get(0).contains("[city]"));
        assertTrue(ex.getDetails().get(0).contains("[location]"));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testCreateTool_RejectsNestedArray() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_matrix_tool",
            "{\"type\":\"object\",\"properties\":{\"matrix\":{\"type\":\"array\",\"description\":\"二维\",\"location\":\"Body\",\"items\":{\"type\":\"array\",\"items\":{\"type\":\"string\"}}}},\"required\":[\"matrix\"]}",
            VALID_OUTPUT_SCHEMA);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_INPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertEquals("The parameter [matrix] cannot be nested array.", ex.getDetails().get(0));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testCreateTool_RejectsEmptyOutputProperties() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_out_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"description\":\"城市\",\"location\":\"Body\"}},\"required\":[\"city\"]}",
            "{\"type\":\"object\",\"properties\":{}}");

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_OUTPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertEquals("The schema root field [properties] cannot be empty.", ex.getDetails().get(0));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testModifyTool_RejectsMissingParamDescription() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_desc_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"location\":\"Body\"}},\"required\":[\"city\"]}",
            VALID_OUTPUT_SCHEMA);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.modifyTool("proj-1", "ws-1", "tool-1", req));
        assertEquals(StudioError.TOOL_INPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertTrue(ex.getDetails().get(0).contains("[city]"));
        assertTrue(ex.getDetails().get(0).contains("[description]"));
        verify(toolManagementService).checkToolInfo(eq("bad_desc_tool"), anyString(), anyString(), isNull(),
            eq("blocking"));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testModifyTool_RejectsEmptyOutputProperties() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "bad_out_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"description\":\"城市\",\"location\":\"Body\"}},\"required\":[\"city\"]}",
            "{\"type\":\"object\",\"properties\":{}}");

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.modifyTool("proj-1", "ws-1", "tool-1", req));
        assertEquals(StudioError.TOOL_OUTPUT_SCHEMA_INVALID, ex.getErrorCode());
        assertEquals("The schema root field [properties] cannot be empty.", ex.getDetails().get(0));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testCreateTool_RejectsNullRequestInfo() {
        stubPluginReadyForCreateTool();
        stubCheckToolInfoWithRealValidation();

        CreatePluginToolReq req = baseCreatePluginToolReq(
            "no_ri_tool",
            "{\"type\":\"object\",\"properties\":{\"city\":{\"type\":\"string\",\"description\":\"城市\",\"location\":\"Body\"}},\"required\":[\"city\"]}",
            VALID_OUTPUT_SCHEMA);
        req.setRequestInfo(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.createTool("proj-1", "ws-1", req));
        assertEquals(StudioError.TOOL_INPUT_INVALID, ex.getErrorCode());
        assertEquals("request_info is required.", ex.getDetails().get(0));
        verify(pluginMapper, never()).updateByPrimaryKeySelective(any());
    }

    @Test
    void testCreatePlugin_DefaultsVisibilityToProjectWhenMissing() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");

            when(pluginMapper.selectByDisplayNameAndWorkspaceId(anyString(), anyString())).thenReturn(0);
            when(pluginBase.transformDTOtoNewEntity(any(PluginDTO.class))).thenAnswer(invocation -> {
                PluginDTO dto = invocation.getArgument(0);
                PluginEntity entity = new PluginEntity();
                entity.setPluginId(dto.getPluginId());
                entity.setVisibility(dto.getVisibility());
                return entity;
            });

            CreatePluginToolReq req = new CreatePluginToolReq();
            req.setToolDisplayName("NoVisPlugin");
            req.setToolChineseName("无可见性插件");
            req.setToolDesc("visibility 不传应默认 project");
            RequestInfo ri = new RequestInfo();
            ri.setUrl("https://example.com/api");
            ri.setMethod(RequestInfo.MethodEnum.GET);
            req.setRequestInfo(ri);
            // visibility 不传

            CreatePluginToolRsp rsp = pluginService.createPlugin("proj-1", "ws-1", req);

            assertNotNull(rsp.getToolId());
            ArgumentCaptor<PluginEntity> captor = ArgumentCaptor.forClass(PluginEntity.class);
            verify(pluginMapper).insert(captor.capture());
            assertEquals("project", captor.getValue().getVisibility());
        }
    }

    private static final String VALID_OUTPUT_SCHEMA =
        "{\"type\":\"object\",\"properties\":{\"ok\":{\"type\":\"boolean\",\"description\":\"ok\"}}}";

    /** 插件存在 + 可 transform；schema 负向用例在 checkToolInfo 就会失败，不会写库。 */
    private void stubPluginReadyForCreateTool() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);

        PluginDTO pluginDTO = new PluginDTO();
        ToolRequestInfo requestInfo = new ToolRequestInfo();
        requestInfo.setToolsInfoList(new ArrayList<>());
        BasicInfo basicInfo = BasicInfo.builder().host("example.com").protocol("https").path("/api").build();
        requestInfo.setBasicInfo(basicInfo);
        pluginDTO.setToolRequestInfo(requestInfo);
        pluginDTO.setToolInputSchemaList(new ArrayList<>());
        pluginDTO.setToolOutputSchemaList(new ArrayList<>());
        pluginDTO.setToolIntfTypeList(new ArrayList<>());
        pluginDTO.setToolTestStatusList(new ArrayList<>());
        pluginDTO.setIsInputList(new ArrayList<>());
        pluginDTO.setIsOutputList(new ArrayList<>());
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);
    }

    /** 委托真实 checkToolInfo / requireHttpRequestInfo，避免只测 mock 透传。 */
    private void stubCheckToolInfoWithRealValidation() {
        ToolManagementService real = new ToolManagementService(
            mock(ToolMapper.class),
            mock(MappingMapper.class),
            mock(UrlCheckUtils.class),
            mock(MgObsService.class),
            mock(ReleaseVersionMapper.class),
            mock(AgentCommonService.class),
            mock(com.openjiuwen.studio.agent.manager.mapper.ToolCredentialMapper.class),
            mock(MessageSource.class),
            mock(com.openjiuwen.studio.agent.manager.mapper.AgentMapper.class),
            mock(com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper.class),
            mock(I18nUtil.class),
            mock(PluginMapper.class),
            mock(com.openjiuwen.studio.agent.manager.service.proxy.AgentServiceProxyService.class));
        ReflectionTestUtils.setField(real, "maxPropNum", 50);
        ReflectionTestUtils.setField(real, "maxPropDepth", 5);
        ReflectionTestUtils.setField(real, "toolNameBlackList", "");
        doAnswer(invocation -> {
            real.checkToolInfo(
                invocation.getArgument(0),
                invocation.getArgument(1),
                invocation.getArgument(2),
                invocation.getArgument(3),
                invocation.getArgument(4));
            return null;
        }).when(toolManagementService).checkToolInfo(any(), any(), any(), any(), any());
        // schema 负向用例在 checkToolInfo 就失败，未必走到 requireHttpRequestInfo
        lenient().doAnswer(invocation -> {
            real.requireHttpRequestInfo(invocation.getArgument(0));
            return null;
        }).when(toolManagementService).requireHttpRequestInfo(any());
    }

    private CreatePluginToolReq baseCreatePluginToolReq(String displayName, String inputSchema, String outputSchema) {
        CreatePluginToolReq req = new CreatePluginToolReq();
        req.setPluginId("p-1");
        req.setToolDisplayName(displayName);
        req.setToolChineseName("坏工具");
        req.setToolDesc("schema 负向");
        req.setIntfType("blocking");
        RequestInfo ri = new RequestInfo();
        ri.setUrl("https://example.com/api/x");
        ri.setMethod(RequestInfo.MethodEnum.POST);
        req.setRequestInfo(ri);
        req.setInputSchema(inputSchema);
        req.setOutputSchema(outputSchema);
        return req;
    }

    @Test
    void testAdapterOldPlugin_FillMissingFields() {
        PluginEntity target = new PluginEntity();
        target.setPluginId("p-1");
        target.setWorkspaceId("");
        target.setType("");

        PluginEntity source = new PluginEntity();
        source.setWorkspaceId("ws-1");
        source.setType("custom");

        when(pluginMapper.selectInfo("p-1")).thenReturn(source);

        pluginService.adapterOldPlugin(target);

        assertEquals("ws-1", target.getWorkspaceId());
        assertEquals("custom", target.getType());
    }

    @Test
    void testAdapterOldPlugin_NoMissingFields() {
        PluginEntity target = new PluginEntity();
        target.setPluginId("p-1");
        target.setWorkspaceId("ws-1");
        target.setType("inner");

        PluginEntity source = new PluginEntity();
        source.setWorkspaceId("other-ws");
        source.setType("custom");

        when(pluginMapper.selectInfo("p-1")).thenReturn(source);

        pluginService.adapterOldPlugin(target);

        assertEquals("ws-1", target.getWorkspaceId());
        assertEquals("inner", target.getType());
    }

    @Test
    void testAdapterPlugin_NullAuthInfo() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setAuthInfo(null);

        pluginService.adapterPlugin(pluginEntity);

        verify(encryptionAdapter, never()).encrypt(anyString(), anyString());
    }

    @Test
    void testAdapterPlugin_PlaintextKey() {
        AuthInfo authInfo = new AuthInfo();
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setAuthKey("plaintext-key");
        authInfo.setAuthKeys(List.of(keyInfo));

        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setAuthInfo(authInfo);

        when(encryptionAdapter.decrypt("plaintext-key")).thenReturn("plaintext-key");
        when(encryptionAdapter.encrypt(eq("plaintext-key"), anyString())).thenReturn("encrypted-key");

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            pluginService.adapterPlugin(pluginEntity);

            assertEquals("encrypted-key", pluginEntity.getAuthInfo().getAuthKeys().get(0).getAuthKey());
        }
    }

    @Test
    void testAdaptPluginUrlWhenCreateOrModify_TrailingSlash() {
        BasicInfo basicInfo = BasicInfo.builder().path("/api/").build();
        UrlInfo urlInfo = UrlInfo.builder().basePath("/api/").build();

        pluginService.adaptPluginUrlWhenCreateOrModify(basicInfo, urlInfo);

        assertEquals("/api", basicInfo.getPath());
    }

    @Test
    void testAdaptPluginUrlWhenCreateOrModify_NoTrailingSlash() {
        BasicInfo basicInfo = BasicInfo.builder().path("/api").build();
        UrlInfo urlInfo = UrlInfo.builder().basePath("/api").build();

        pluginService.adaptPluginUrlWhenCreateOrModify(basicInfo, urlInfo);

        assertEquals("/api", basicInfo.getPath());
    }

    @Test
    void testAdaptDescOfToolInfo_BlankEnDesc() {
        ToolInfo toolInfo = ToolInfo.builder()
            .toolDesc("中文描述")
            .toolDescEn("")
            .build();
        ToolRequestInfo toolRequestInfo = ToolRequestInfo.builder()
            .toolsInfoList(List.of(toolInfo))
            .build();

        pluginService.adaptDescOfToolInfo(toolRequestInfo);

        assertEquals("中文描述", toolRequestInfo.getToolsInfoList().get(0).getToolDescEn());
    }

    @Test
    void testAdaptDescOfToolInfo_EnDescPresent() {
        ToolInfo toolInfo = ToolInfo.builder()
            .toolDesc("中文描述")
            .toolDescEn("English desc")
            .build();
        ToolRequestInfo toolRequestInfo = ToolRequestInfo.builder()
            .toolsInfoList(List.of(toolInfo))
            .build();

        pluginService.adaptDescOfToolInfo(toolRequestInfo);

        assertEquals("English desc", toolRequestInfo.getToolsInfoList().get(0).getToolDescEn());
    }

    @Test
    void testAdaptDescOfPluginInfo_BlankEnDesc() {
        PluginDTO pluginDTO = PluginDTO.builder()
            .pluginDesc("中文描述")
            .pluginDescEn("")
            .build();

        pluginService.adaptDescOfPluginInfo(pluginDTO);

        assertEquals("中文描述", pluginDTO.getPluginDescEn());
    }

    @Test
    void testAdaptDescOfPluginInfo_EnDescPresent() {
        PluginDTO pluginDTO = PluginDTO.builder()
            .pluginDesc("中文描述")
            .pluginDescEn("English desc")
            .build();

        pluginService.adaptDescOfPluginInfo(pluginDTO);

        assertEquals("English desc", pluginDTO.getPluginDescEn());
    }

    @Test
    void testParsePlugin_BlankContent() {
        ParsePluginReq req = new ParsePluginReq();
        req.setContent("");

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.parsePlugin("proj-1", "ws-1", req));
        assertEquals(StudioError.OPENAPI_FILE_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testGenerate16BitId() {
        String id = PluginService.generate16BitId();
        assertNotNull(id);
        assertEquals(16, id.length());
    }

    @Test
    void testReleasePluginVersion_NoPermission() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("other-user");

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", "proj-1", "ws-1"))
            .thenReturn(pluginEntity);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> pluginService.releasePluginVersion("proj-1", "p-1", "ws-1", new CreateVersionReq()));
            assertEquals(StudioError.NO_CREATOR_PERMISSION, ex.getErrorCode());
        }
    }

    @Test
    void testReleasePluginVersion_ExceedMaxSize() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("uid-1");

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", "proj-1", "ws-1"))
            .thenReturn(pluginEntity);
        when(releaseVersionMapper.selectByAppId("p-1")).thenReturn(Collections.nCopies(15, new ReleaseVersion()));

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> pluginService.releasePluginVersion("proj-1", "p-1", "ws-1", new CreateVersionReq()));
            assertEquals(StudioError.RELEASE_VERSION_SIZE_EXCEED_LIMIT, ex.getErrorCode());
        }
    }

    @Test
    void testRetrievePlugin_PluginNotExist() {
        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.retrievePlugin("proj-1", "p-1", "ws-1"));
        assertEquals(StudioError.TOOL_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testRetrievePlugin_InnerNotPublished() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.INNER.type);
        pluginEntity.setWorkspaceId("other-ws");
        pluginEntity.setPublished(0);

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-1")).thenReturn(pluginEntity);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.retrievePlugin("proj-1", "p-1", "ws-1"));
        assertEquals(StudioError.PLUGIN_NO_PERMISSION_VIEW, ex.getErrorCode());
    }

    @Test
    void testRetrievePlugin_CustomNoPermission() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("other-ws");

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-1")).thenReturn(pluginEntity);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.retrievePlugin("proj-1", "p-1", "ws-1"));
        assertEquals(StudioError.TOOLS_NOT_EXIST_OR_NO_PERMISSION, ex.getErrorCode());
    }

    @Test
    void testRetrievePlugin_CustomPublishedToPlazaVisible() {
        // 已上架到资产广场（platform_published=1 and published=1）的自定义插件，跨工作空间应放行（FRS-091）
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("other-ws");
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPublished(1);

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setToolRequestInfo(ToolRequestInfo.builder()
            .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
            .toolsInfoList(new ArrayList<>(List.of(
                ToolInfo.builder().toolId("t-1").build())))
            .build());

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-1")).thenReturn(pluginEntity);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-1"), eq("workflow"), isNull()))
            .thenReturn(Collections.emptyList());
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-1"), eq("agent"), isNull()))
            .thenReturn(Collections.emptyList());

        BaseResp resp = pluginService.retrievePlugin("proj-1", "p-1", "ws-1");

        assertEquals(200, resp.getCode());
    }

    @Test
    void testRetrievePlugin_ToolDependencyDedupByApp() {
        // 工具引用数口径：与引用插件列表(listResourceRelations)完全一致，仅按工具粒度分组。
        // SQL 前缀匹配捞取 pluginId 与 pluginId#* 全部行（含双后缀脏数据）；
        // 分组时 resource_id 规范化为 pluginId#toolId，使双后缀 pluginId#toolId#toolId 归到对应工具；
        // 去重键 = appId|appVersion|resourceId|resourceVersion（resourceId 取完整原值，与引用插件列表一致）：
        // 同一工作流草稿(null)+发布(v1)算 2 条；完全重复行算 1 条。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-1");

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setToolRequestInfo(ToolRequestInfo.builder()
            .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
            .toolsInfoList(new ArrayList<>(List.of(
                ToolInfo.builder().toolId("t-1").build(),
                ToolInfo.builder().toolId("t-2").build())))
            .build());

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-1")).thenReturn(pluginEntity);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);

        // 工具t-1: wf-1草稿(null,双后缀脏数据)+wf-1发布(v1)+wf-2草稿 + wf-1草稿重复行 → 去重后3条
        // 工具t-2: wf-3草稿(单后缀)+wf-4草稿(双后缀脏数据) → 规范化后都归 t-2，去重2条
        MappingEntity wf1Draft = mapping("p-1#t-1#t-1", "wf-1", null);
        MappingEntity wf1Published = mapping("p-1#t-1#t-1", "wf-1", "v1");
        MappingEntity wf1DraftDup = mapping("p-1#t-1#t-1", "wf-1", null); // 与wf1Draft同key，去重掉
        MappingEntity wf2 = mapping("p-1#t-1", "wf-2", null);
        MappingEntity wf3 = mapping("p-1#t-2", "wf-3", null);
        MappingEntity wf4 = mapping("p-1#t-2#t-2", "wf-4", null);
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-1"), eq("workflow"), isNull()))
            .thenReturn(List.of(wf1Draft, wf1Published, wf1DraftDup, wf2, wf3, wf4));

        MappingEntity ag1 = mapping("p-1#t-1", "ag-1", null);
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-1"), eq("agent"), isNull()))
            .thenReturn(List.of(ag1));

        BaseResp resp = pluginService.retrievePlugin("proj-1", "p-1", "ws-1");

        assertEquals(200, resp.getCode());
        PluginDTO data = (PluginDTO) resp.getData();
        assertEquals(2, data.getToolDependencyList().size());
        // t-1: wf-1(草稿)+wf-1(发布)+wf-2 = 3（双后缀已归一）
        assertEquals(3, data.getToolDependencyList().get(0).getDependencyOnWorkflow());
        assertEquals(1, data.getToolDependencyList().get(0).getDependencyOnAgent());
        // t-2: wf-3 + wf-4 = 2（单/双后缀都归 t-2）
        assertEquals(2, data.getToolDependencyList().get(1).getDependencyOnWorkflow());
        assertEquals(0, data.getToolDependencyList().get(1).getDependencyOnAgent());
    }

    private static MappingEntity mapping(String resourceId, String appId, String appVersion) {
        MappingEntity entity = new MappingEntity();
        entity.setResourceId(resourceId);
        entity.setAppId(appId);
        entity.setAppVersion(appVersion);
        return entity;
    }

    @Test
    void testBatchCreateTool_PluginNotExist() {
        CreatePluginToolReq toolReq = new CreatePluginToolReq();
        toolReq.setPluginId("p-1");

        BatchCreatePluginToolReq batchReq = new BatchCreatePluginToolReq();
        batchReq.setTools(List.of(toolReq));

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(null);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.batchCreateTool("proj-1", "ws-1", batchReq));
        assertEquals(StudioError.TOOL_NOT_EXIST, ex.getErrorCode());
    }

    @Test
    void testIncrementPluginFreeTrialUsageQuota_NoRecord() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(lock.tryLock(any())).thenReturn(true);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(redisClient.get(anyString())).thenReturn(null);

        BaseResp result = pluginService.incrementPluginFreeTrialUsageQuota("proj-1", "domain-1", "p-1", "ws-1");

        assertNotNull(result);
        assertEquals(1, result.getCode());
        verify(lock).unlock();
    }

    @Test
    void testIncrementPluginFreeTrialUsageQuota_ExceedLimit() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(lock.tryLock(any())).thenReturn(true);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(redisClient.get(anyString())).thenReturn("15");

        BaseResp result = pluginService.incrementPluginFreeTrialUsageQuota("proj-1", "domain-1", "p-1", "ws-1");

        assertNotNull(result);
        assertEquals(0, result.getCode());
        verify(lock).unlock();
    }

    @Test
    void testIncrementPluginFreeTrialUsageQuota_LockFailed() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(lock.tryLock(any())).thenReturn(false);
        when(redisClient.getLock(anyString())).thenReturn(lock);

        BaseResp result = pluginService.incrementPluginFreeTrialUsageQuota("proj-1", "domain-1", "p-1", "ws-1");

        assertNotNull(result);
        assertEquals(0, result.getCode());
        verify(lock).unlock();
    }

    @Test
    void testUpdateHost() {
        PluginDTO pluginDTO = PluginDTO.builder()
            .toolRequestInfo(ToolRequestInfo.builder()
                .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
                .toolsInfoList(List.of(
                    ToolInfo.builder().toolId("0").url("http://host/api").build()
                ))
                .build())
            .build();

        pluginService.updateHost(pluginDTO);

        assertEquals("******", pluginDTO.getToolRequestInfo().getToolsInfoList().get(0).getUrl());
    }

    @Test
    void testUpdatePluginVersionByVersionId_Success() {
        String projectId = "project-123";
        String pluginId = "plugin-456";
        String versionId = "version-789";
        String workspaceId = "workspace-001";

        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId(pluginId);
        pluginEntity.setVersionId(versionId);
        pluginEntity.setPluginChineseName("Test Plugin");

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId(pluginId);
        pluginDTO.setVersionId(versionId);
        pluginDTO.setPluginChineseName("Test Plugin");

        when(pluginBase.getPluginEntityByVersion(pluginId, versionId)).thenReturn(pluginEntity);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);
        when(pluginMapper.updateByPrimaryKeySelective(pluginEntity)).thenReturn(1);

        BaseResp result = pluginService.updatePluginVersionByVersionId(projectId, pluginId, versionId, workspaceId);

        assertEquals(200, result.getCode());
        assertEquals("success", result.getMessage());
    }

    @Test
    void testUpdatePluginVersionByVersionId_PluginNotFound() {
        String projectId = "project-123";
        String pluginId = "plugin-456";
        String versionId = "version-789";
        String workspaceId = "workspace-001";

        when(pluginBase.getPluginEntityByVersion(pluginId, versionId)).thenReturn(null);

        BaseResp result = pluginService.updatePluginVersionByVersionId(projectId, pluginId, versionId, workspaceId);

        assertEquals(200, result.getCode());
    }

    @Test
    void testBuildImportRspDistinguishesImportedUpdatedAndFailedPlugins() {
        WfImportDataWrapper wrapper = new WfImportDataWrapper();

        pluginService.recordImportResult(wrapper, "new-plugin", "new-plugin", false, true);
        pluginService.recordImportResult(wrapper, "existing-plugin", "existing-plugin", true, true);
        pluginService.recordImportResult(wrapper, "failed-plugin", "failed-plugin", false, false);

        ImportRsp response = new ImportRsp();
        pluginService.buildImportRsp(response, wrapper);

        assertEquals(2, response.getSucceedLen());
        assertEquals(1, response.getImportedLen());
        assertEquals(1, response.getUpdatedLen());
        assertEquals(0, response.getSkippedLen());
        assertEquals(1, response.getFailedLen());
        assertEquals(3, response.getCount());
        assertEquals(List.of("new-plugin", "existing-plugin"), response.getSucceedIds());
        assertEquals(List.of("failed-plugin"), response.getFailedIds());
    }

    @Test
    void testPublishPlugin_NotPublished_Rejected() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setPublished(0);
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.publishPlugin("proj-1", "ws-1", "p-1", new PluginShelfReq()));
        assertEquals(StudioError.ASSET_NOT_PUBLISHABLE, ex.getErrorCode());
        verify(pluginMapper, never()).updatePlazaShelf(anyString(), anyInt(), anyString());
    }

    @Test
    void testPublishPlugin_Success_AnchorLatestWithCategory() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setPublished(1);
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        ReleaseVersion releaseVersion = new ReleaseVersion();
        releaseVersion.setVersionId("v2");
        when(releaseVersionMapper.selectByAppIdWithLimit("p-1", 1)).thenReturn(List.of(releaseVersion));
        PluginShelfReq body = new PluginShelfReq();
        body.setCategory("cat-1");

        String anchorVersion = pluginService.publishPlugin("proj-1", "ws-1", "p-1", body);

        assertEquals("v2", anchorVersion);
        verify(pluginMapper).updateCategoryById("p-1", "proj-1", "cat-1");
        verify(pluginMapper).updatePlazaShelf("p-1", 1, "v2");
    }

    @Test
    void testPublishPlugin_InnerPreset_Rejected() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.INNER.type);
        pluginEntity.setPublished(1);
        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.publishPlugin("proj-1", "ws-1", "p-1", new PluginShelfReq()));
        assertEquals(StudioError.USER_NO_PERMISSION_DO_THIS, ex.getErrorCode());
        verify(pluginMapper, never()).updatePlazaShelf(anyString(), anyInt(), anyString());
    }

    @Test
    void testUnpublishPlugin_NotPublished_Idempotent() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setPublished(1);
        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(pluginEntity);

        String pluginId = pluginService.unpublishPlugin("proj-1", "ws-1", "p-1");

        assertEquals("p-1", pluginId);
        verify(pluginMapper, never()).updatePlazaShelf(anyString(), anyInt(), anyString());
    }

    @Test
    void testUnpublishPlugin_NotOwner_Forbidden() {
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setPublished(1);
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setCreatorId("other-user");
        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(pluginEntity);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("request-user");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> pluginService.unpublishPlugin("proj-1", "ws-1", "p-1"));
            assertEquals(StudioError.USER_NO_PERMISSION_DO_THIS, ex.getErrorCode());
            verify(pluginMapper, never()).updatePlazaShelf(anyString(), anyInt(), anyString());
        }
    }

    @Test
    void testGetPluginVersion_PlazaPublished_CrossWorkspaceAllowed() {
        // 资产广场已上架插件跨工作空间查看版本应放行（FRS-091）
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-other");
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setRequestInfo("{\"basic_info\":{},\"tool_info\":[{\"tool_id\":\"t1\"}]}");

        when(pluginBase.getPluginEntityByVersion("p-1", "v1")).thenReturn(pluginEntity);
        when(pluginMapper.selectInfo("p-1")).thenReturn(pluginEntity);

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setType(ToolType.CUSTOM.type);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);

        GetPluginVersionQo qo = new GetPluginVersionQo();
        qo.setWorkspaceId("ws-1");

        BaseResp resp = pluginService.getPluginVersion("proj-1", "v1", "p-1", qo);

        assertEquals(200, resp.getCode());
        verify(shareScopeMapper, never()).selectShareScopesByResourceIdAndWorkspaceId(anyString(), anyString());
    }

    @Test
    void testGetPluginVersion_NotPlazaPublished_CrossWorkspaceRejected() {
        // 未上架尚未共享的自定义插件跨工作空间查看版本应拒绝
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-other");
        pluginEntity.setPlatformPublished(0);

        when(pluginBase.getPluginEntityByVersion("p-1", "v1")).thenReturn(pluginEntity);
        when(pluginMapper.selectInfo("p-1")).thenReturn(pluginEntity);

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setType(ToolType.CUSTOM.type);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);

        GetPluginVersionQo qo = new GetPluginVersionQo();
        qo.setWorkspaceId("ws-1");

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.getPluginVersion("proj-1", "v1", "p-1", qo));
        assertEquals(StudioError.PLUGIN_PRIVILEGE_ERROR, ex.getErrorCode());
    }

    @Test
    void testGetPluginVersion_SnapshotNoFlag_DbPlazaPublished_CrossWorkspaceAllowed() {
        // 版本快照无上架标记时回查数据库，数据库已上架 → 放行（FRS-091）
        PluginEntity snapshot = new PluginEntity();
        snapshot.setPluginId("p-1");
        snapshot.setType(ToolType.CUSTOM.type);
        snapshot.setWorkspaceId("ws-other");
        snapshot.setPlatformPublished(null);

        PluginEntity dbPlugin = new PluginEntity();
        dbPlugin.setPluginId("p-1");
        dbPlugin.setWorkspaceId("ws-other");
        dbPlugin.setPlatformPublished(1);

        when(pluginBase.getPluginEntityByVersion("p-1", "v1")).thenReturn(snapshot);
        when(pluginMapper.selectInfo("p-1")).thenReturn(snapshot);
        when(pluginMapper.selectByPrimaryKey("p-1", null)).thenReturn(dbPlugin);

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setType(ToolType.CUSTOM.type);
        when(pluginBase.transformEntityToDTO(snapshot)).thenReturn(pluginDTO);

        GetPluginVersionQo qo = new GetPluginVersionQo();
        qo.setWorkspaceId("ws-1");

        BaseResp resp = pluginService.getPluginVersion("proj-1", "v1", "p-1", qo);

        assertEquals(200, resp.getCode());
        verify(shareScopeMapper, never()).selectShareScopesByResourceIdAndWorkspaceId(anyString(), anyString());
    }

    /**
     * #1731：publishPlugin 校验 category 存在性——不存在于 t_pe_industry(library_type='plugin')时
     * 抛 INDUSTRY_ID_NOT_EXIST，fail-closed 不写 category 不写 platform_published，无半成品。
     * 覆盖 consistency-check 同类入口点：plugin 上架链路也接入了 AssetCategoryValidator。
     */
    @Test
    void testPublishPlugin_NonExistCategory_Rejected() {
        String pluginId = "p-shelf-001";
        String projectId = "proj-1";
        String workspaceId = "ws-1";
        String nonExistCategory = "bbbb2222-3333-4444-5555-666677778888";
        try (MockedStatic<RequestContextUtils> mockedReq = mockStatic(RequestContextUtils.class)) {
            mockedReq.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            PluginEntity plugin = new PluginEntity();
            plugin.setPluginId(pluginId);
            plugin.setType(ToolType.CUSTOM.type);
            plugin.setPublished(1); // 已发布，过上架门槛
            plugin.setCategory("a1020001-0000-4000-8000-000000000001"); // 既有合法分类
            when(pluginMapper.selectByPrimaryKeyAndWorkspace(pluginId, projectId, workspaceId)).thenReturn(plugin);
            ReleaseVersion latest = new ReleaseVersion();
            latest.setVersionId("v-1");
            when(releaseVersionMapper.selectByAppIdWithLimit(pluginId, 1)).thenReturn(List.of(latest));
            // category 校验失败：抛 INDUSTRY_ID_NOT_EXIST
            doThrow(new AgentStudioException(StudioError.INDUSTRY_ID_NOT_EXIST, nonExistCategory))
                .when(assetCategoryValidator).validateCategoryExists(eq(nonExistCategory),
                eq(AssetCategoryValidator.LIBRARY_TYPE_PLUGIN));
            PluginShelfReq body = new PluginShelfReq().setCategory(nonExistCategory);
            AgentStudioException ex = assertThrows(AgentStudioException.class, () ->
                pluginService.publishPlugin(projectId, workspaceId, pluginId, body));
            assertEquals(StudioError.INDUSTRY_ID_NOT_EXIST, ex.getErrorCode());
            verify(pluginMapper, never()).updateCategoryById(anyString(), anyString(), anyString());
            verify(pluginMapper, never()).updatePlazaShelf(anyString(), anyInt(), anyString());
        }
    }

    // ===== #1735 复审：retrievePlugin 资产广场详情内容锚定 plaza_version_id（只覆盖内容字段，保留调用方凭证） =====

    @Test
    void testRetrievePlugin_CrossWorkspace_PlazaPublished_AnchorContentFieldsOnly() {
        // 消费方视角（跨工作空间）查资产广场上架插件详情：只按 plaza_version_id 从 OBS 取锚定版快照覆盖
        // 内容字段（request_info/input_schema/output_schema 等），不整体替换 pluginEntity——保留调用方工作空间
        // JOIN 得到的 credentials/credential_status（review #1735 问题2/3：整体替换会丢失消费方凭证状态、
        // 泄露属主凭证密文）。状态字段（workspaceId/type/platformPublished 等）保留 t_tool 当前行。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-owner"); // 属主工作空间（与调用方不同 → 跨空间）
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPublished(1);
        pluginEntity.setPlazaVersionId("v2-anchor");
        pluginEntity.setPluginDesc("desc-v100"); // t_tool 当前行（最新版 v100）描述
        pluginEntity.setMetadata("meta-v100"); // t_tool 当前行（最新版）metadata
        pluginEntity.setRequestInfo("req-v100"); // t_tool 当前行（最新版）request_info
        pluginEntity.setInputSchema("input-v100"); // t_tool 当前行（最新版）input_schema
        pluginEntity.setOutputSchema("output-v100"); // t_tool 当前行（最新版）output_schema
        pluginEntity.setCredentialStatus("AUTHENTICATED"); // 调用方凭证状态（须保留，不被快照覆盖）
        AuthInfo authInfoV100 = new AuthInfo();
        authInfoV100.setScope(AuthInfo.ScopeEnum.USER); // t_tool 当前行鉴权定义（须保留，不被快照覆盖）
        pluginEntity.setAuthInfo(authInfoV100);
        pluginEntity.setAuthRequired(true);

        // OBS 锚定版快照（内容是 v2 的，与 t_tool 当前行 v100 不同）
        PluginEntity anchoredEntity = new PluginEntity();
        anchoredEntity.setPluginId("p-1");
        anchoredEntity.setPluginDesc("desc-v2"); // v2 锚定版描述
        anchoredEntity.setMetadata("meta-v2"); // v2 锚定版 metadata
        anchoredEntity.setRequestInfo("req-v2"); // v2 锚定版 request_info
        anchoredEntity.setInputSchema("input-v2"); // v2 锚定版 input_schema
        anchoredEntity.setOutputSchema("output-v2"); // v2 锚定版 output_schema
        AuthInfo authInfoV2 = new AuthInfo();
        authInfoV2.setScope(AuthInfo.ScopeEnum.HIS_IAM); // v2 锚定版鉴权定义（不应覆盖 t_tool 当前行）
        anchoredEntity.setAuthInfo(authInfoV2);
        anchoredEntity.setAuthRequired(false);
        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setCredentialStatus("AUTHENTICATED"); // 凭证状态经 DTO 回显（须保留调用方状态）
        pluginDTO.setToolRequestInfo(ToolRequestInfo.builder()
            .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
            .toolsInfoList(new ArrayList<>(List.of(ToolInfo.builder().toolId("t-1").build())))
            .build());

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-consumer")).thenReturn(pluginEntity);
        when(pluginBase.getPluginEntityByVersion("p-1", "v2-anchor")).thenReturn(anchoredEntity);
        // transformEntityToDTO 用 thenAnswer 从入参现场构造 DTO，避免固定桩掩盖覆盖时序/漏拷问题
        //（review #1735 四轮：固定桩 + 事后断言同一对象对漂移无回归保护）
        when(pluginBase.transformEntityToDTO(any(PluginEntity.class))).thenAnswer(inv -> {
            PluginEntity src = inv.getArgument(0);
            PluginDTO dto = new PluginDTO();
            dto.setPluginId(src.getPluginId());
            dto.setPluginDesc(src.getPluginDesc());
            dto.setMetadata(src.getMetadata());
            dto.setCredentialStatus(src.getCredentialStatus());
            dto.setToolRequestInfo(ToolRequestInfo.builder()
                .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
                .toolsInfoList(new ArrayList<>(List.of(ToolInfo.builder().toolId("t-1").build())))
                .build());
            return dto;
        });
        ReleaseVersion anchorVersion = new ReleaseVersion();
        anchorVersion.setVersionId("v2-anchor");
        anchorVersion.setVersionName("v2");
        when(releaseVersionMapper.selectByAppIdAndVersionId("p-1", "v2-anchor")).thenReturn(anchorVersion);
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-consumer"), eq("workflow"), isNull()))
            .thenReturn(Collections.emptyList());
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-consumer"), eq("agent"), isNull()))
            .thenReturn(Collections.emptyList());

        BaseResp resp = pluginService.retrievePlugin("proj-1", "p-1", "ws-consumer");

        assertEquals(200, resp.getCode());
        // 关键断言：用 ArgumentCaptor 捕获 transformEntityToDTO 入参，验证调用那一刻内容字段已是 v2 锚定版
        //（若覆盖在 transformEntityToDTO 之后或漏拷 request_info/input_schema，此处会失败）
        ArgumentCaptor<PluginEntity> captor = ArgumentCaptor.forClass(PluginEntity.class);
        verify(pluginBase).getPluginEntityByVersion("p-1", "v2-anchor");
        verify(pluginBase).transformEntityToDTO(captor.capture());
        PluginEntity passedToTransform = captor.getValue();
        assertEquals("req-v2", passedToTransform.getRequestInfo(), "request_info 必须是 v2 锚定版");
        assertEquals("input-v2", passedToTransform.getInputSchema(), "input_schema 必须是 v2 锚定版");
        assertEquals("output-v2", passedToTransform.getOutputSchema(), "output_schema 必须是 v2 锚定版");
        assertEquals("desc-v2", passedToTransform.getPluginDesc(), "plugin_desc 必须是 v2 锚定版");
        assertEquals("meta-v2", passedToTransform.getMetadata(), "metadata 必须是 v2 锚定版");
        // 状态字段保留 t_tool 当前行（凭证状态未被快照覆盖）
        assertEquals("AUTHENTICATED", passedToTransform.getCredentialStatus(),
            "凭证状态必须保留调用方工作空间 JOIN 结果，不被属主快照覆盖");
        // 鉴权字段保留 t_tool 当前行（与 credentialStatus 同源，review #1735 六轮：不覆盖 authInfo/authRequired）
        assertEquals(AuthInfo.ScopeEnum.USER, passedToTransform.getAuthInfo().getScope(),
            "authInfo 必须保留 t_tool 当前行，不被锚定版快照覆盖");
        assertTrue(passedToTransform.getAuthRequired(),
            "authRequired 必须保留 t_tool 当前行，不被锚定版快照覆盖");
        // 响应体内容字段 + 凭证状态断言（不仅断言版本号）
        PluginDTO data = JsonUtils.json2ObjQuietly(JsonUtils.toJson(resp.getData()), PluginDTO.class);
        assertEquals("v2", data.getPlazaVersionName());
        assertEquals("desc-v2", data.getPluginDesc(), "响应 plugin_desc 必须是 v2 锚定版");
        assertEquals("meta-v2", data.getMetadata(), "响应 metadata 必须是 v2 锚定版");
        assertEquals("AUTHENTICATED", data.getCredentialStatus(), "响应凭证状态必须保留调用方状态");
    }

    @Test
    void testRetrievePlugin_OwnerWorkspace_PlazaPublished_NotAnchored() {
        // 属主视角（同工作空间）查自己已上架插件详情：内容不锚定 plaza_version_id，显示最新发布版（t_tool 当前行）；
        // 版本号回填 plaza_version_name（锚定版名），与消费方视角一致（FRS-091「属主与他人视角均一致」，
        // review #1735 四轮：plazaVersionName 字段语义=锚定版名，属主/消费方统一显示锚定版名）。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-owner"); // 属主工作空间（调用方同空间）
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPublished(1);
        pluginEntity.setPlazaVersionId("v2-anchor");
        pluginEntity.setLastVersionId("v100-latest"); // 最新发布版 ID（属主视角内容显示这个）
        pluginEntity.setPluginDesc("desc-v100"); // 最新发布版描述（属主视角内容应显示这个）

        PluginDTO pluginDTO = new PluginDTO();
        pluginDTO.setPluginId("p-1");
        pluginDTO.setToolRequestInfo(ToolRequestInfo.builder()
            .basicInfo(BasicInfo.builder().host("host").protocol("https").build())
            .toolsInfoList(new ArrayList<>(List.of(ToolInfo.builder().toolId("t-1").build())))
            .build());

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-owner")).thenReturn(pluginEntity);
        when(pluginBase.transformEntityToDTO(pluginEntity)).thenReturn(pluginDTO);
        // 属主视角版本号查锚定版名（plaza_version_id），与消费方视角一致
        ReleaseVersion anchorVersion = new ReleaseVersion();
        anchorVersion.setVersionId("v2-anchor");
        anchorVersion.setVersionName("v2");
        when(releaseVersionMapper.selectByAppIdAndVersionId("p-1", "v2-anchor")).thenReturn(anchorVersion);
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-owner"), eq("workflow"), isNull()))
            .thenReturn(Collections.emptyList());
        when(mappingMapper.selectByResourceIdAndVersionId(eq("p-1"), isNull(), eq("ws-owner"), eq("agent"), isNull()))
            .thenReturn(Collections.emptyList());

        BaseResp resp = pluginService.retrievePlugin("proj-1", "p-1", "ws-owner");

        assertEquals(200, resp.getCode());
        // 关键断言：属主同空间不锚定内容，不取 OBS 快照，用 t_tool 当前行（最新版）转 DTO
        verify(pluginBase, never()).getPluginEntityByVersion(anyString(), anyString());
        verify(pluginBase).transformEntityToDTO(pluginEntity);
        // 内容描述未被覆盖（仍是最新版 v100）
        assertEquals("desc-v100", pluginEntity.getPluginDesc());
        // 版本号显示锚定版名（v2），与消费方视角一致
        PluginDTO data = JsonUtils.json2ObjQuietly(JsonUtils.toJson(resp.getData()), PluginDTO.class);
        assertEquals("v2", data.getPlazaVersionName());
    }

    @Test
    void testRetrievePlugin_CrossWorkspace_PlazaAnchorVersionNotFound_FailClosed() {
        // 消费方视角（跨空间）悬空锚定 fail-closed：getPluginEntityByVersion 内部查 t_release_version 缺失
        // 时抛 TOOL_VERSION_NOT_EXIST（真实 fail-closed chokepoint 路径，review #1735 五轮：不 mock 绕过），
        // retrievePlugin 透传该异常，不降级到最新版（降级复现版本漂移，#1735）。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setPluginId("p-1");
        pluginEntity.setType(ToolType.CUSTOM.type);
        pluginEntity.setWorkspaceId("ws-owner"); // 属主工作空间（调用方跨空间）
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPublished(1);
        pluginEntity.setPlazaVersionId("v2-anchor"); // 锚定版记录缺失（悬空锚定）

        when(pluginMapper.selectByPrimaryKeyAndWorkspaceAndCredential("p-1", null, "ws-consumer")).thenReturn(pluginEntity);
        // 真实路径：getPluginEntityByVersion 内部 selectByAppIdAndVersionId 返回 null → 抛 TOOL_VERSION_NOT_EXIST
        when(pluginBase.getPluginEntityByVersion("p-1", "v2-anchor"))
            .thenThrow(new AgentStudioException(StudioError.TOOL_VERSION_NOT_EXIST, "p-1", "v2-anchor"));

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> pluginService.retrievePlugin("proj-1", "p-1", "ws-consumer"));
        assertEquals(StudioError.TOOL_VERSION_NOT_EXIST, ex.getErrorCode());
    }

    // ===== #1735 六轮：deletePluginVersion 锚定版本保护（阻止删除产生悬空锚定） =====

    @Test
    void testDeletePluginVersion_PlazaAnchorVersion_Rejected() {
        // 删除广场上架锚定版本会产生悬空锚定，导致消费方详情抛 TOOL_VERSION_NOT_EXIST、仍上架插件对消费方
        // 完全不可见。阻止删除锚定版本，提示先重新上架换锚定（review #1735 六轮）。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("uid-1");
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPlazaVersionId("v2-anchor"); // 锚定版本

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(shareInnerService.cancelPluginVersionShared(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(true);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1"); // 属主校验通过

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> pluginService.deletePluginVersion("proj-1", "v2-anchor", "p-1", "ws-1"));
            assertEquals(StudioError.RESOURCE_PUBLISHED_CANNOT_BE_DELETE, ex.getErrorCode());
            // 关键断言：未执行删除（OBS 文件/版本记录/last_version_id 均未动）
            verify(releaseVersionMapper, never()).selectByAppIdAndVersionId(anyString(), anyString());
            verify(mgObsService, never()).deleteObsFile(anyString());
            verify(releaseVersionMapper, never()).deleteByAppIdAndVersionId(anyString(), anyString());
        }
    }

    @Test
    void testDeletePluginVersion_NonAnchorVersion_Allowed() {
        // 删除非锚定版本（versionId != plaza_version_id）不受锚定保护，正常删除。
        PluginEntity pluginEntity = new PluginEntity();
        pluginEntity.setCreatorId("uid-1");
        pluginEntity.setPlatformPublished(1);
        pluginEntity.setPlazaVersionId("v2-anchor"); // 锚定版本是 v2-anchor

        ReleaseVersion rv = new ReleaseVersion();
        rv.setDslPath("/dsl/path");
        rv.setVersionId("v1"); // 删除 v1（非锚定版本）

        when(pluginMapper.selectByPrimaryKeyAndWorkspace("p-1", "proj-1", "ws-1")).thenReturn(pluginEntity);
        when(shareInnerService.cancelPluginVersionShared(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(true);
        when(releaseVersionMapper.selectByAppIdAndVersionId("p-1", "v1")).thenReturn(rv);
        when(releaseVersionMapper.selectByAppId("p-1")).thenReturn(List.of(rv));

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1"); // 属主校验通过

            CommonDeleteRsp result = pluginService.deletePluginVersion("proj-1", "v1", "p-1", "ws-1");

            assertNotNull(result);
            assertEquals("v1", result.getVersionId());
            // 关键断言：非锚定版本正常删除（执行了 OBS 文件删除 + 版本记录删除）
            verify(mgObsService).deleteObsFile("/dsl/path");
            verify(releaseVersionMapper).deleteByAppIdAndVersionId("p-1", "v1");
        }
    }
}

/* Copyright (c) Huawei Technologies Co., Ltd. 2024-2026. All rights reserved. */
package com.openjiuwen.studio.agent.manager.service;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.openjiuwen.studio.agent.agentbase.service.KnowledgeBaseServiceImpl;
import com.openjiuwen.studio.agent.common.dto.TriggerConfig;
import com.openjiuwen.studio.agent.manager.a2a.A2aRegistrationService;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.LanguageUtils;
import com.openjiuwen.studio.agent.common.utils.PublishUtils;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.common.utils.ThreadLocalUtils;
import com.openjiuwen.studio.agent.manager.a2a.A2aRegistrationService;
import com.openjiuwen.studio.agent.manager.constant.CommonConstant;
import com.openjiuwen.studio.agent.manager.dto.*;
import com.openjiuwen.studio.agent.manager.entity.*;
import com.openjiuwen.studio.agent.manager.entity.MappingEntity;
import com.openjiuwen.studio.agent.manager.enums.ResourceTypeEnum;
import com.openjiuwen.studio.agent.manager.enums.VisibilityEnum;
import com.openjiuwen.studio.agent.manager.mapper.AppMapper;
import com.openjiuwen.studio.agent.manager.mapper.MappingMapper;
import com.openjiuwen.studio.agent.manager.mapper.MemoryRepoMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseChannelMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.mapper.TagMapper;
import com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper;
import com.openjiuwen.studio.agent.manager.mapper.md.RouterStrategyMapper;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;
import com.openjiuwen.studio.agent.manager.rce.client.AgentRuntimeClient;
import com.openjiuwen.studio.agent.manager.rce.client.JiuWenClient;
import com.openjiuwen.studio.agent.manager.service.asset.AssetFreeTrialMgmtService;
import com.openjiuwen.studio.agent.manager.service.environment.EnvironmentServiceManagerService;
import com.openjiuwen.studio.agent.manager.service.md.ModelServiceManager;
import com.openjiuwen.studio.agent.manager.service.memory.AgentMemoryConfigService;
import com.openjiuwen.studio.agent.manager.service.plugin.impl.PluginBaseImpl;
import com.openjiuwen.studio.agent.manager.service.serializer.YamlSerializer;
import com.openjiuwen.studio.agent.manager.service.workspace.WorkspaceMemberService;
import com.openjiuwen.studio.agent.manager.workflow.convert.adapt.ThirdpartyWorkflowAdapter;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.MockedStatic;
import org.mockito.junit.jupiter.MockitoExtension;
import org.quartz.Scheduler;
import org.quartz.SchedulerException;
import org.quartz.Trigger;
import org.quartz.TriggerKey;
import org.springframework.context.MessageSource;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.*;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@ExtendWith(MockitoExtension.class)
class WorkflowManagementServiceTest {

    @Mock private A2aRegistrationService a2aRegistrationService;
    @Mock private WorkflowMapper workflowMapper;
    @Mock private MgObsService obsService;
    @Mock private Scheduler scheduler;
    @Mock private AppMapper appMapper;
    @Mock private MappingMapper mappingMapper;
    @Mock private TagMapper tagMapper;
    @Mock private ReleaseVersionMapper releaseVersionMapper;
    @Mock private ReleaseChannelMapper releaseChannelMapper;
    @Mock private JiuWenClient jiuWenClient;
    @Mock private PublishUtils publishUtils;
    @Mock private AgentCommonService agentCommonService;
    @Mock private IrAdapterService irAdapterService;
    @Mock private WorkflowValidationService workflowValidationService;
    @Mock private MessageSource messageSource;
    @Mock private SkuManageService skuManageService;
    @Mock private ModelServiceManager modelServiceManager;
    @Mock private MemoryRepoMapper memoryRepoMapper;
    @Mock private AssetFreeTrialMgmtService assetFreeTrialMgmtService;
    @Mock private AgentMemoryConfigService agentMemoryConfigService;
    @Mock private WorkspaceMemberService workspaceMemberService;
    @Mock private PluginBaseImpl pluginBase;
    @Mock private EnvironmentServiceManagerService environmentServiceManagerService;
    @Mock private ShareResourceManagerService shareResourceManagerService;
    @Mock private WorkflowCommonService workflowCommonService;
    @Mock private AgentSpaceService agentSpaceService;
    @Mock private AgentRuntimeClient agentRuntimeClient;
    @Mock private ObjectMapper mapper;
    @Mock private RouterStrategyMapper routerStrategyMapper;
    @Mock private ThirdpartyWorkflowAdapter thirdpartyWorkflowAdapter;
    @Mock private AgentImportExportService agentImportExportService;
    @Mock private AgentImportService agentImportService;
    @Mock private AgentManagementService agentManagementService;
    @Mock private AiGenService aiGenerateService;
    @Mock private YamlSerializer yamlSerializer;
    @Mock private KnowledgeBaseServiceImpl knowledgeBaseService;
    @Mock private WorkspacePermissionValidator workspacePermissionValidator;
    @Mock private A2aRegistrationService a2aRegistrationService;

    @InjectMocks private WorkflowManagementService workflowManagementService;

    @BeforeEach
    void setUp() {
        ReflectionTestUtils.setField(workflowManagementService, "opSvcProjectId", "op-project-id");
        ReflectionTestUtils.setField(workflowManagementService, "defaultIcon", "default-icon");
        ReflectionTestUtils.setField(workflowManagementService, "releaseMaxSize", 10);
        ReflectionTestUtils.setField(workflowManagementService, "nestedLevel", 10);
        ReflectionTestUtils.setField(workflowManagementService, "knowledgeRepoLimit", 3);
        ReflectionTestUtils.setField(workflowManagementService, "isSoftDelete", true);
        ReflectionTestUtils.setField(workflowManagementService, "publishAgentBuilderEnable", false);
        ReflectionTestUtils.setField(workflowManagementService, "publishCrossWorkspace", false);
        ReflectionTestUtils.setField(workflowManagementService, "publishAppEnable", false);
        ReflectionTestUtils.setField(workflowManagementService, "envType", "poc");
        ReflectionTestUtils.setField(workflowManagementService, "endpointTemplate", "http://endpoint/%s/%s");
        ReflectionTestUtils.setField(workflowManagementService, "webpageEndpoint", "http://webpage/");
        ReflectionTestUtils.setField(workflowManagementService, "agentRuntimeEndpoint", "http://runtime");
        ReflectionTestUtils.setField(workflowManagementService, "runWorkflowStreamUrl", "/stream");
        ReflectionTestUtils.setField(workflowManagementService, "knowledgeSource", "custom");
        ReflectionTestUtils.setField(workflowManagementService, "contentReviewConfigs", "{}");
        ReflectionTestUtils.setField(workflowManagementService, "fileMaxSize", 10240L);
        ReflectionTestUtils.setField(workflowManagementService, "assetAppFreeTrialQuotaLimit", 10);
    }

    @Test
    void importReusesSharedResourceLookupUntilItChanges() {
        ShareResourceEntity updated = new ShareResourceEntity();
        updated.setResourceId("plugin-1");
        updated.setWorkspaceId("other-space");
        when(shareResourceManagerService.queryShareResourceEntityByResourceIdList(List.of("plugin-1")))
            .thenReturn(List.of(), List.of(updated));
        try (ImportWorkflowReferences scope = ImportWorkflowReferences.open();
             MockedStatic<RequestContextUtils> request = mockStatic(RequestContextUtils.class)) {
            request.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("space");
            workflowManagementService.updateRefResources(workflowWithPlugin("new-1"), null);
            workflowManagementService.updateRefResources(workflowWithPlugin("new-2"), "1");
            ImportWorkflowReferences.invalidateSharedResource("plugin-1");
            workflowManagementService.updateRefResources(workflowWithPlugin("new-3"), null);
        }

        verify(shareResourceManagerService, times(2)).queryShareResourceEntityByResourceIdList(List.of("plugin-1"));
        ArgumentCaptor<List<MappingEntity>> mappings = ArgumentCaptor.captor();
        verify(mappingMapper, times(3)).insertBatch(mappings.capture());
        assertEquals("space", mappings.getAllValues().get(0).get(0).getResourceWorkspaceId());
        assertEquals("space", mappings.getAllValues().get(1).get(0).getResourceWorkspaceId());
        assertEquals("other-space", mappings.getAllValues().get(2).get(0).getResourceWorkspaceId());
    }

    @Test
    void newDraftsSkipCleanupButExistingMappingsStillRetainInvalidFlags() {
        when(mappingMapper.selectAppIdsWithMappings(anyList())).thenReturn(List.of("orphan"));
        MappingEntity invalid = new MappingEntity();
        invalid.setResourceId("plugin-1#0");
        invalid.setResourceVersion("7");
        invalid.setResourceType(ResourceTypeEnum.TOOL.toString());
        invalid.setValid(false);
        when(mappingMapper.selectByAppIdAndAppVersion("new", null, null, false)).thenReturn(List.of());
        when(mappingMapper.selectByAppIdAndAppVersion("orphan", null, null, false))
            .thenReturn(List.of(invalid));

        try (ImportWorkflowReferences scope = ImportWorkflowReferences.open();
             MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestProjectId).thenReturn("project-1");
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("workspace-1");
            ImportWorkflowReferences.markNewWorkflow("new");
            ImportWorkflowReferences.markNewWorkflow("orphan");
            ImportWorkflowReferences.checkNewWorkflowMappings(mappingMapper);
            workflowManagementService.updateRefResources(workflowWithPlugin("new"), null);
            workflowManagementService.updateRefResources(workflowWithPlugin("new"), "1");
            workflowManagementService.updateRefResources(workflowWithPlugin("orphan"), null);
        }

        verify(mappingMapper).selectByAppIdAndAppVersion("new", null, null, false);
        verify(mappingMapper, never()).deleteBatchByAppId("new", null, false);
        verify(mappingMapper).deleteBatchByAppId("orphan", null, false);
        ArgumentCaptor<List<MappingEntity>> mappings = ArgumentCaptor.captor();
        verify(mappingMapper, times(3)).insertBatch(mappings.capture());
        assertTrue(mappings.getAllValues().get(0).get(0).isValid());
        assertEquals("1", mappings.getAllValues().get(1).get(0).getAppVersion());
        assertFalse(mappings.getAllValues().get(2).get(0).isValid());
    }

    private WorkflowVO workflowWithPlugin(String id) {
        WorkflowNodeVO plugin = new WorkflowNodeVO().setName("Plugin").setType("Plugin");
        plugin.setConfigs(new HashMap<>(Map.of("id", "plugin-1", "tool_id", "0", "version_id", "7")));
        return new WorkflowVO().setId(id).setName(id).setConfigs(Map.of()).setNodes(List.of(plugin));
    }

    // ==================== getWorkflow ====================

    @Test
    void testGetWorkflow_Success() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setName("Test Workflow");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(obsService.downloadObsFile(any())).thenReturn("{\"nodes\":[]}");

        var result = workflowManagementService.getWorkflow("p1", "wf-1", "w1");

        assertNotNull(result);
    }

    @Test
    void testGetWorkflow_NotFound() {
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.getWorkflow("p1", "wf-1", "w1"));
    }

    // ==================== getWorkflowInfo ====================

    @Test
    void testGetWorkflowInfo_UserVisibilityPrivilegeError() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("other-user");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setName("Test Workflow");
            entity.setVisibility(VisibilityEnum.USER.getValue());
            entity.setCreatorId("creator-user");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.getWorkflowInfo("p1", "wf-1", "w1"));
        }
    }

    @Test
    void testGetWorkflowInfo_UserVisibilitySameCreator() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("creator-user");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setName("Test Workflow");
            entity.setVisibility(VisibilityEnum.USER.getValue());
            entity.setCreatorId("creator-user");
            entity.setDslPath("workflow/flow/wf-1.json");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
            when(obsService.downloadObsFile(anyString())).thenReturn("{\"nodes\":[],\"configs\":{}}");
            when(obsService.getAbsolutePath(anyString())).thenReturn("/abs/path");

            var result = workflowManagementService.getWorkflowInfo("p1", "wf-1", "w1");

            assertNotNull(result);
            assertEquals("wf-1", result.getWorkflowId());
        }
    }

    @Test
    void testGetWorkflowInfo_ProjectVisibility() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setName("Test Workflow");
        entity.setVisibility(VisibilityEnum.PROJECT.getValue());
        entity.setDslPath("workflow/flow/wf-1.json");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(obsService.downloadObsFile(anyString())).thenReturn("{\"nodes\":[],\"configs\":{}}");
        when(obsService.getAbsolutePath(anyString())).thenReturn("/abs/path");

        var result = workflowManagementService.getWorkflowInfo("p1", "wf-1", "w1");

        assertNotNull(result);
        assertEquals("wf-1", result.getWorkflowId());
    }

    // ==================== deleteWorkflow ====================

    @Test
    void testDeleteWorkflow_Success() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("test-token");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("p1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            var result = workflowManagementService.deleteWorkflow("p1", "wf-1", "w1");

            assertNotNull(result);
        }
    }

    @Test
    void testDeleteWorkflow_NotFound() {
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.deleteWorkflow("p1", "wf-1", "w1"));
    }

    @Test
    void testDeleteWorkflow_WrongProject() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setProjectId("other-project");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        doThrow(new AgentStudioException(StudioError.PRIVILEGE_ERROR))
            .when(workflowValidationService).validateModifyPrivilege(any(), anyString(), anyString(), anyString());

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.deleteWorkflow("p1", "wf-1", "w1"));
    }

    @Test
    void testDeleteWorkflow_WithTimerTriggers() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("test-token");

            TriggerConfig timerTrigger = new TriggerConfig();
            timerTrigger.setTriggerId("trigger-1");
            timerTrigger.setName("timer-trigger");
            timerTrigger.setType("TIMER");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("p1");
            entity.setWorkspaceId("w1");
            entity.setTriggerList(new ArrayList<>(List.of(timerTrigger)));
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            var result = workflowManagementService.deleteWorkflow("p1", "wf-1", "w1");

            assertNotNull(result);
        }
    }

    @Test
    void testDeleteWorkflow_SchedulerException() throws Exception {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("test-token");

            TriggerConfig timerTrigger = new TriggerConfig();
            timerTrigger.setTriggerId("trigger-1");
            timerTrigger.setName("timer-trigger");
            timerTrigger.setType("TIMER");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("p1");
            entity.setWorkspaceId("w1");
            entity.setTriggerList(new ArrayList<>(List.of(timerTrigger)));
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
            doThrow(new SchedulerException("test")).when(scheduler).pauseTrigger(any(TriggerKey.class));

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.deleteWorkflow("p1", "wf-1", "w1"));
        }
    }

    @Test
    void testDeleteWorkflow_HardDelete() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("test-token");
            ReflectionTestUtils.setField(workflowManagementService, "isSoftDelete", false);

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("p1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            var result = workflowManagementService.deleteWorkflow("p1", "wf-1", "w1");

            assertNotNull(result);
            verify(mappingMapper).deleteBatchByAppId(eq("wf-1"), isNull(), eq(true));
            verify(releaseVersionMapper).deleteByAppId(eq("wf-1"));
        }
    }

    @Test
    void testDeleteWorkflow_WithAgentBuilderEnabled() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("test-token");
            ReflectionTestUtils.setField(workflowManagementService, "publishAgentBuilderEnable", true);

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("p1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            var result = workflowManagementService.deleteWorkflow("p1", "wf-1", "w1");

            assertNotNull(result);
            verify(agentSpaceService).delete(eq("w1"), eq("wf-1"));
        }
    }

    // ==================== getWorkflowScene ====================

    @Test
    void testGetWorkflowScene_NotPublished() {
        when(releaseChannelMapper.selectByAppIdAndChannel(anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.getWorkflowScene("p1", "wf-1", "w1"));
    }

    @Test
    void testGetWorkflowScene_VersionNotFound() {
        ReleaseChannel channel = new ReleaseChannel();
        channel.setVersionId("v1");
        when(releaseChannelMapper.selectByAppIdAndChannel(anyString(), anyString())).thenReturn(channel);
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.getWorkflowScene("p1", "wf-1", "w1"));
    }

    // ==================== setWorkflowTestStatus ====================

    @Test
    void testSetWorkflowTestStatus_Success_True() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);

            var result = workflowManagementService.setWorkflowTestStatus("p1", "wf-1", "w1", true);

            assertNotNull(result);
            assertEquals("wf-1", result.getWorkflowId());
            assertEquals(1, result.getTestStatus());
            verify(workflowMapper).updateWorkflowEntity(eq("p1"), eq("wf-1"), any());
        }
    }

    @Test
    void testSetWorkflowTestStatus_Success_False() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);

            var result = workflowManagementService.setWorkflowTestStatus("p1", "wf-1", "w1", false);

            assertNotNull(result);
            assertEquals(0, result.getTestStatus());
        }
    }

    @Test
    void testSetWorkflowTestStatus_NotFound() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(null);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.setWorkflowTestStatus("p1", "wf-1", "w1", true));
        }
    }

    // ==================== addTrigger ====================

    @Test
    void testAddTrigger_InvalidType() {
        TriggerConfig body = new TriggerConfig();
        body.setType("INVALID");

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.addTrigger("p1", "wf-1", "w1", body));
    }

    @Test
    void testAddTrigger_TimerSuccess() throws Exception {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(null);
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
            when(scheduler.getTrigger(any(TriggerKey.class))).thenReturn(null);
            when(scheduler.isShutdown()).thenReturn(false);

            TriggerConfig body = new TriggerConfig();
            body.setType("TIMER");
            body.setName("test-trigger");
            body.setCron("0 0 * * * ?");
            body.setPrompt("test prompt");

            var result = workflowManagementService.addTrigger("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertNotNull(result.getTriggerId());
            verify(scheduler).scheduleJob(any(), any());
            verify(scheduler).start();
            verify(workflowMapper).updateWorkflowEntity(eq("p1"), eq("wf-1"), any());
        }
    }

    @Test
    void testAddTrigger_TriggerLimitReached() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        List<TriggerConfig> triggers = new ArrayList<>();
        for (int i = 0; i < CommonConstant.MAX_TRIGGER_WORKFLOW_NUMS; i++) {
            TriggerConfig tc = new TriggerConfig();
            tc.setTriggerId("trigger-" + i);
            tc.setType("TIMER");
            triggers.add(tc);
        }
        entity.setTriggerList(triggers);
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        TriggerConfig body = new TriggerConfig();
        body.setType("TIMER");
        body.setName("new-trigger");

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.addTrigger("p1", "wf-1", "w1", body));
    }

    @Test
    void testAddTrigger_EventType() throws Exception {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(new ArrayList<>());
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            TriggerConfig body = new TriggerConfig();
            body.setType("EVENT");
            body.setName("event-trigger");
            body.setTriggerId("evt-1");
            body.setPrompt("test prompt");

            var result = workflowManagementService.addTrigger("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertEquals("evt-1", result.getTriggerId());
            assertEquals(List.of(body), entity.getTriggerList());
            verifyNoInteractions(scheduler);
        }
    }

    @Test
    void testAddTrigger_WithExistingTriggerId() throws Exception {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(new ArrayList<>());
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
            when(scheduler.getTrigger(any(TriggerKey.class))).thenReturn(null);
            when(scheduler.isShutdown()).thenReturn(true);

            TriggerConfig body = new TriggerConfig();
            body.setType("TIMER");
            body.setName("test-trigger");
            body.setCron("0 0 * * * ?");
            body.setTriggerId("existing-id");

            var result = workflowManagementService.addTrigger("p1", "wf-1", "w1", body);

            assertEquals("existing-id", result.getTriggerId());
            verify(scheduler, never()).start();
        }
    }

    // ==================== deleteTrigger ====================

    @Test
    void testDeleteTrigger_Success() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            TriggerConfig tc = new TriggerConfig();
            tc.setTriggerId("trigger-1");
            tc.setName("my-trigger");
            tc.setType("EVENT");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(new ArrayList<>(List.of(tc)));
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            var result = workflowManagementService.deleteTrigger("p1", "wf-1", "trigger-1", "w1");

            assertNull(result);
            verify(workflowMapper).updateWorkflowEntity(eq("p1"), eq("wf-1"), any());
        }
    }

    @Test
    void testDeleteTrigger_TimerType() throws Exception {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            TriggerConfig tc = new TriggerConfig();
            tc.setTriggerId("trigger-1");
            tc.setName("my-trigger");
            tc.setType("TIMER");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(new ArrayList<>(List.of(tc)));
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            workflowManagementService.deleteTrigger("p1", "wf-1", "trigger-1", "w1");

            verify(scheduler).pauseTrigger(any(TriggerKey.class));
            verify(scheduler).unscheduleJob(any(TriggerKey.class));
        }
    }

    @Test
    void testDeleteTrigger_EmptyTriggerList() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(null);
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.deleteTrigger("p1", "wf-1", "trigger-1", "w1"));
        }
    }

    @Test
    void testDeleteTrigger_TriggerNotFoundInList() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            TriggerConfig tc = new TriggerConfig();
            tc.setTriggerId("trigger-other");
            tc.setName("other-trigger");
            tc.setType("EVENT");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setTriggerList(new ArrayList<>(List.of(tc)));
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.deleteTrigger("p1", "wf-1", "trigger-1", "w1"));
        }
    }

    // ==================== getTriggerConfigList ====================

    @Test
    void testGetTriggerConfigList_NullWorkflow() {
        var result = workflowManagementService.getTriggerConfigList(null);

        assertNotNull(result);
        assertTrue(result.isEmpty());
    }

    @Test
    void testGetTriggerConfigList_NullConfigs() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setConfigs(null);

        var result = workflowManagementService.getTriggerConfigList(workflow);

        assertNotNull(result);
        assertTrue(result.isEmpty());
    }

    @Test
    void testGetTriggerConfigList_NoTriggerList() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setConfigs(new HashMap<>());

        var result = workflowManagementService.getTriggerConfigList(workflow);

        assertNotNull(result);
        assertTrue(result.isEmpty());
    }

    @Test
    void testGetTriggerConfigList_TriggerListNotListType() {
        WorkflowVO workflow = new WorkflowVO();
        Map<String, Object> configs = new HashMap<>();
        configs.put("trigger_list", "not-a-list");
        workflow.setConfigs(configs);

        var result = workflowManagementService.getTriggerConfigList(workflow);

        assertNotNull(result);
        assertTrue(result.isEmpty());
    }

    @Test
    void testGetTriggerConfigList_ValidTriggerList() {
        Map<String, Object> triggerMap = new HashMap<>();
        triggerMap.put("triggerId", "t-1");
        triggerMap.put("name", "trigger-1");
        triggerMap.put("type", "TIMER");

        WorkflowVO workflow = new WorkflowVO();
        Map<String, Object> configs = new HashMap<>();
        configs.put("trigger_list", List.of(triggerMap));
        workflow.setConfigs(configs);

        TriggerConfig convertedTrigger = new TriggerConfig();
        convertedTrigger.setTriggerId("t-1");
        convertedTrigger.setName("trigger-1");
        convertedTrigger.setType("TIMER");
        when(mapper.convertValue(any(), eq(TriggerConfig.class))).thenReturn(convertedTrigger);

        var result = workflowManagementService.getTriggerConfigList(workflow);

        assertNotNull(result);
        assertEquals(1, result.size());
        assertEquals("t-1", result.get(0).getTriggerId());
    }

    @Test
    void testGetTriggerConfigList_TriggerWithEmptyId() {
        Map<String, Object> triggerMap = new HashMap<>();
        triggerMap.put("triggerId", "");
        triggerMap.put("name", "trigger-1");

        WorkflowVO workflow = new WorkflowVO();
        Map<String, Object> configs = new HashMap<>();
        configs.put("trigger_list", List.of(triggerMap));
        workflow.setConfigs(configs);

        TriggerConfig convertedTrigger = new TriggerConfig();
        convertedTrigger.setTriggerId("");
        convertedTrigger.setName("trigger-1");
        when(mapper.convertValue(any(), eq(TriggerConfig.class))).thenReturn(convertedTrigger);

        var result = workflowManagementService.getTriggerConfigList(workflow);

        assertNotNull(result);
        assertEquals(1, result.size());
        assertFalse(result.get(0).getTriggerId().isEmpty());
    }

    // ==================== buildGlobalModelReference ====================

    @Test
    void testBuildGlobalModelReference_NullWorkflow() {
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalModelReference("p1", "w1", null, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    @Test
    void testBuildGlobalModelReference_NullConfigs() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setConfigs(null);
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalModelReference("p1", "w1", workflow, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    @Test
    void testBuildGlobalModelReference_NoDefaultModel() {
        WorkflowVO workflow = new WorkflowVO();
        Map<String, Object> configs = new HashMap<>();
        workflow.setConfigs(configs);
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalModelReference("p1", "w1", workflow, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    @Test
    void testBuildGlobalModelReference_NoModelDeploymentId() {
        WorkflowVO workflow = new WorkflowVO();
        Map<String, Object> configs = new HashMap<>();
        Map<String, Object> defaultModel = new HashMap<>();
        defaultModel.put("model_type", "llm");
        configs.put("default_model", defaultModel);
        workflow.setConfigs(configs);
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalModelReference("p1", "w1", workflow, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    // ==================== buildGlobalMemoryRepo ====================

    @Test
    void testBuildGlobalMemoryRepo_NullWorkflow() {
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalMemoryRepo(null, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    @Test
    void testBuildGlobalMemoryRepo_NoMemoryConfig() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setId("wf-1");
        workflow.setName("Test");
        workflow.setConfigs(new HashMap<>());
        List<MappingEntity> relateComponents = new ArrayList<>();

        workflowManagementService.buildGlobalMemoryRepo(workflow, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    @Test
    void testBuildGlobalMemoryRepo_MemoryRepoExists() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setId("wf-1");
        workflow.setName("Test");
        Map<String, Object> configs = new HashMap<>();
        Map<String, Object> memoryConfig = new HashMap<>();
        memoryConfig.put("memory_repo_id", "repo-1");
        configs.put("memory_config", memoryConfig);
        workflow.setConfigs(configs);

        MemoryRepoEntity memoryRepoEntity = MemoryRepoEntity.builder()
            .name("Test Repo")
            .description("Test Description")
            .build();
        when(memoryRepoMapper.selectById("repo-1")).thenReturn(memoryRepoEntity);

        List<MappingEntity> relateComponents = new ArrayList<>();
        workflowManagementService.buildGlobalMemoryRepo(workflow, relateComponents, "v1");

        assertEquals(1, relateComponents.size());
        assertEquals("repo-1", relateComponents.get(0).getResourceId());
        assertEquals("memory", relateComponents.get(0).getResourceType());
    }

    @Test
    void testBuildGlobalMemoryRepo_MemoryRepoNotExist() {
        WorkflowVO workflow = new WorkflowVO();
        workflow.setId("wf-1");
        workflow.setName("Test");
        Map<String, Object> configs = new HashMap<>();
        Map<String, Object> memoryConfig = new HashMap<>();
        memoryConfig.put("memory_repo_id", "repo-1");
        configs.put("memory_config", memoryConfig);
        workflow.setConfigs(configs);

        when(memoryRepoMapper.selectById("repo-1")).thenReturn(null);

        List<MappingEntity> relateComponents = new ArrayList<>();
        workflowManagementService.buildGlobalMemoryRepo(workflow, relateComponents, "v1");

        assertTrue(relateComponents.isEmpty());
    }

    // ==================== getWorkflowObsPath ====================

    @Test
    void testGetWorkflowObsPath() {
        String result = workflowManagementService.getWorkflowObsPath("wf-1", "ir", "v1");

        assertEquals("workflow/ir/wf-1/wf-1_v1.json", result);
    }

    @Test
    void testGetWorkflowObsPath_FlowType() {
        String result = workflowManagementService.getWorkflowObsPath("wf-2", "flow", "v2");

        assertEquals("workflow/flow/wf-2/wf-2_v2.json", result);
    }

    // ==================== queryWorkflowList ====================

    @Test
    void testQueryWorkflowList() {
        List<WorkflowEntity> expected = List.of(new WorkflowEntity());
        when(workflowMapper.queryWorkflowList(10, 0)).thenReturn(expected);

        var result = workflowManagementService.queryWorkflowList(10, 0);

        assertEquals(1, result.size());
        verify(workflowMapper).queryWorkflowList(10, 0);
    }

    // ==================== workflowDslToIr ====================

    @Test
    void testWorkflowDslToIr_Delegation() {
        WorkflowEntity entity = new WorkflowEntity();
        WorkflowVO workflowVo = new WorkflowVO();
        when(workflowCommonService.workflowDslToIr(anyString(), any(), any(), isNull())).thenReturn("ir/path");

        String result = workflowManagementService.workflowDslToIr("wf-1", entity, workflowVo);

        assertEquals("ir/path", result);
        verify(workflowCommonService).workflowDslToIr(eq("wf-1"), eq(entity), eq(workflowVo), isNull());
    }

    @Test
    void testWorkflowDslToIr_WithVersionId() {
        WorkflowEntity entity = new WorkflowEntity();
        WorkflowVO workflowVo = new WorkflowVO();
        workflowVo.setId("wf-1");
        workflowVo.setName("Test");

        Map<String, Object> metadata = new HashMap<>();
        when(workflowCommonService.parseMetadata(any())).thenReturn(metadata);
        when(irAdapterService.adaptWorkflow(any(), any())).thenReturn(new HashMap<>());
        when(obsService.uploadObsFile(anyString(), anyString(), anyString(), anyString(), anyString()))
            .thenReturn("ir/path");

        String result = workflowManagementService.workflowDslToIr("wf-1", entity, workflowVo, "v1");

        assertEquals("ir/path", result);
        verify(obsService).uploadObsFile(eq("wf-1"), eq("wf-1_v1"), anyString(), anyString(), anyString());
    }

    @Test
    void testWorkflowDslToIr_WithoutVersionId() {
        WorkflowEntity entity = new WorkflowEntity();
        WorkflowVO workflowVo = new WorkflowVO();
        workflowVo.setId("wf-1");
        workflowVo.setName("Test");

        Map<String, Object> metadata = new HashMap<>();
        when(workflowCommonService.parseMetadata(any())).thenReturn(metadata);
        when(irAdapterService.adaptWorkflow(any(), any())).thenReturn(new HashMap<>());
        when(obsService.uploadObsFile(anyString(), anyString(), anyString(), anyString(), anyString()))
            .thenReturn("ir/path");

        String result = workflowManagementService.workflowDslToIr("wf-1", entity, workflowVo, null);

        assertEquals("ir/path", result);
        verify(obsService).uploadObsFile(eq("wf-1"), eq("wf-1"), anyString(), anyString(), anyString());
    }

    // ==================== listWorkflowVersions ====================

    @Test
    void testListWorkflowVersions_Success() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        VersionListRsp expectedRsp = new VersionListRsp();
        when(agentCommonService.listVersions(eq("wf-1"), eq(10))).thenReturn(expectedRsp);

        ListWorkflowVersionsQo qo = new ListWorkflowVersionsQo();
        qo.setWorkspaceId("w1");

        var result = workflowManagementService.listWorkflowVersions("p1", "wf-1", qo);

        assertNotNull(result);
        verify(agentCommonService).listVersions("wf-1", 10);
    }

    @Test
    void testListWorkflowVersions_WorkflowNotFound() {
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(null);

        ListWorkflowVersionsQo qo = new ListWorkflowVersionsQo();
        qo.setWorkspaceId("w1");

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.listWorkflowVersions("p1", "wf-1", qo));
    }

    @Test
    void testListWorkflowVersions_CrossWorkspace() {
        ReflectionTestUtils.setField(workflowManagementService, "publishCrossWorkspace", true);

        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), any(), anyString())).thenReturn(entity);

        VersionListRsp expectedRsp = new VersionListRsp();
        when(agentCommonService.listVersions(eq("wf-1"), eq(10))).thenReturn(expectedRsp);

        ListWorkflowVersionsQo qo = new ListWorkflowVersionsQo();
        qo.setWorkspaceId("w1");

        var result = workflowManagementService.listWorkflowVersions("p1", "wf-1", qo);

        assertNotNull(result);
        assertNull(qo.getWorkspaceId());
    }

    // ==================== deleteWorkflowVersion ====================

    @Test
    void testDeleteWorkflowVersion_NoPermission() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("other-workspace");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1"));
        }
    }

    @Test
    void testDeleteWorkflowVersion_SharedVersion_throwsCannotDelete() {
        // 已共享到资产广场的版本不允许删除——应抛 SHARE_RESOURCE_CANNOT_BE_DELETE_DIRECTLY
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            doThrow(new AgentStudioException(StudioError.SHARE_RESOURCE_CANNOT_BE_DELETE_DIRECTLY))
                .when(shareResourceManagerService).checkVersionSharedOrNot(eq("wf-1"), eq("v1"));

            AgentStudioException ex = assertThrows(AgentStudioException.class, () ->
                workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1"));
            assertEquals(StudioError.SHARE_RESOURCE_CANNOT_BE_DELETE_DIRECTLY, ex.getErrorCode());
            // 共享校验抛错后不应走到删除逻辑
            verify(releaseVersionMapper, never()).deleteByPrimaryKey(any());
            verify(agentCommonService, never()).softDeleteReleaseVersionById(any());
        }
    }

    @Test
    void testDeleteWorkflowVersion_callsVersionSharedCheck() {
        // 未共享版本应顺利调用删除流程，且校验方法以正确参数被调用
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(Collections.emptyList());

            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1");

            verify(shareResourceManagerService).checkVersionSharedOrNot("wf-1", "v1");
        }
    }

    @Test
    void testDeleteWorkflowVersion_SoftDelete_AllVersionsDeleted() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(Collections.emptyList());

            var result = workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1");

            assertNotNull(result);
            assertEquals("v1", result.getId());
            verify(workflowMapper).updateWorkflowEntity(eq("p1"), eq("wf-1"), any());
        }
    }

    @Test
    void testDeleteWorkflowVersion_AllVersionsDeleted_ClearLastVersionId() {
        // 删除唯一版本后，last_version_id 应置空（以被删版本号为期望值的条件更新）
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            entity.setLastVersionId("v1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(Collections.emptyList());

            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1");

            verify(workflowMapper).updateLastVersionIdIfMatch("p1", "wf-1", "v1", null);
        }
    }

    @Test
    void testDeleteWorkflowVersion_DeleteLatestVersion_RollbackLastVersionId() {
        // 删除最新版本后还剩旧版本，last_version_id 应回退到现存最新版本
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            entity.setLastVersionId("200");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-2");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            ReleaseVersion remaining = new ReleaseVersion();
            remaining.setAppId("wf-1");
            remaining.setVersionId("100");
            remaining.setVersionName("v1");
            remaining.setReleasedOn(new Date());
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(List.of(remaining));

            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "200", "w1");

            // 条件更新：期望被删版本号200，回退到现存最新版本100
            verify(workflowMapper).updateLastVersionIdIfMatch("p1", "wf-1", "200", "100");
        }
    }

    @Test
    void testDeleteWorkflowVersion_DeleteMiddleVersion_LastVersionIdUnchanged() {
        // 删除中间版本时，回退SQL以中间版本号为期望值，条件不命中即无副作用，last_version_id不受影响
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            entity.setLastVersionId("300");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            ReleaseVersion remaining = new ReleaseVersion();
            remaining.setAppId("wf-1");
            remaining.setVersionId("300");
            remaining.setVersionName("v3");
            remaining.setReleasedOn(new Date());
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(List.of(remaining));

            // 删除中间版本100，现存最新300
            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "100", "w1");

            // 期望值为被删版本号100，DB中last_version_id=300不匹配，条件更新不生效
            verify(workflowMapper).updateLastVersionIdIfMatch("p1", "wf-1", "100", "300");
        }
    }

    @Test
    void testDeleteWorkflowVersion_AllVersionsDeleted_ClearDanglingMappingVersion() {
        // 删除唯一版本后，引用该版本的mapping记录（agent绑定）应回退为null（跟随最新），避免悬空引用
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            entity.setLastVersionId("v1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-1");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(Collections.emptyList());

            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "v1", "w1");

            verify(mappingMapper).updateResourceVersionIfMatch("wf-1", "v1", null);
        }
    }

    @Test
    void testDeleteWorkflowVersion_DeleteLatestVersion_RollbackMappingVersion() {
        // 删除最新版本后还剩旧版本，引用被删版本的mapping应回退到现存最新版本
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setWorkspaceId("w1");
            entity.setLastVersionId("200");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setId("rv-2");
            releaseVersion.setDslPath("dsl/path");
            releaseVersion.setIrPath("ir/path");
            releaseVersion.setAppId("wf-1");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            ReleaseVersion remaining = new ReleaseVersion();
            remaining.setAppId("wf-1");
            remaining.setVersionId("100");
            remaining.setVersionName("v1");
            remaining.setReleasedOn(new Date());
            when(releaseVersionMapper.selectByAppId(anyString())).thenReturn(List.of(remaining));

            workflowManagementService.deleteWorkflowVersion("p1", "wf-1", "200", "w1");

            // 引用版本回退与last_version_id回退语义一致：期望被删版本号200，回退到现存最新版本100
            verify(mappingMapper).updateResourceVersionIfMatch("wf-1", "200", "100");
        }
    }

    // ==================== getWorkflowVersion ====================

    @Test
    void testGetWorkflowVersion_Success() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            when(shareResourceManagerService.queryShareResourceEntityByResourceIdAndVersionId(anyString(), anyString(), anyString()))
                .thenReturn(null);

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setName("Test");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

            ReleaseVersion releaseVersion = new ReleaseVersion();
            releaseVersion.setDslPath("dsl/path");
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(releaseVersion);

            WorkflowEntity wfEntity = new WorkflowEntity();
            wfEntity.setId("wf-1");
            wfEntity.setName("Test");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(wfEntity);
            when(obsService.downloadObsFile(anyString())).thenReturn("{\"nodes\":[],\"configs\":{}}");
            when(obsService.getAbsolutePath(any())).thenReturn("/abs/path");

            GetWorkflowVersionQo qo = new GetWorkflowVersionQo();
            var result = workflowManagementService.getWorkflowVersion("p1", "wf-1", "v1", null, qo);

            assertNotNull(result);
        }
    }

    @Test
    void testGetWorkflowVersion_VersionNotFound() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            when(shareResourceManagerService.queryShareResourceEntityByResourceIdAndVersionId(anyString(), anyString(), anyString()))
                .thenReturn(null);

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
            when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(null);

            GetWorkflowVersionQo qo = new GetWorkflowVersionQo();
            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.getWorkflowVersion("p1", "wf-1", "v1", null, qo));
        }
    }

    // ==================== deleteWorkflowChannel ====================

    @Test
    void testDeleteWorkflowChannel_AgentBuilderChannel() {
        ReflectionTestUtils.setField(workflowManagementService, "publishAgentBuilderEnable", true);
        // validator 移到 publishAgentBuilderEnable 分支之前，需 mock workflow 存在
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        var result = workflowManagementService.deleteWorkflowChannel("p1", "wf-1", "wf-1", "w1");

        assertNull(result);
        verify(agentSpaceService).unpublish("w1", "wf-1");
    }

    @Test
    void testDeleteWorkflowChannel_ChannelNotExist() {
        // validator 需 workflow 存在(mock)，validateWorkflow 默认 doNothing 放行
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.deleteWorkflowChannel("p1", "wf-1", "ch-1", "w1"));
    }

    @Test
    void testDeleteWorkflowChannel_UnsupportedChannelType() {
        // validator 需 workflow 存在(mock)
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setWorkspaceId("w1");
        channel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(channel);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.deleteWorkflowChannel("p1", "wf-1", "ch-1", "w1"));
    }

    @Test
    void testDeleteWorkflowChannel_AppStoreChannel() {
        // validator 需 workflow 存在(mock)
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            ReleaseChannel channel = new ReleaseChannel();
            channel.setId("ch-1");
            channel.setWorkspaceId("w1");
            channel.setChannelType(CommonConstant.APP_STORE_CHANNEL);
            channel.setAppId("wf-1");
            when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
                .thenReturn(channel);

            var result = workflowManagementService.deleteWorkflowChannel("p1", "wf-1", "ch-1", "w1");

            assertNotNull(result);
            assertEquals("ch-1", result.getId());
            verify(appMapper).deleteByResourceId("wf-1", "p1", "w1");
            verify(publishUtils).deletePublish(eq("wf-1"), anyString(), any());
        }
    }

    // ==================== modifyWorkflowChannel ====================

    @Test
    void testModifyWorkflowChannel_ChannelNotExist() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(null);

        ModifyChannelReq body = new ModifyChannelReq();
        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.modifyWorkflowChannel("p1", "wf-1", "ch-1", "w1", body));
    }

    /**
     * 用例描述：createWorkflowChannel 新建通道分支查询版本为空时，抛出 WORKFLOW_VERSION_NOT_FOUND
     * 预制条件：工作流存在，通道不存在（走新建分支），版本查询返回 null
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=WEB_PAGE, versionId=v-not-exist
     * 预期结果：抛出 AgentStudioException，错误码为 WORKFLOW_VERSION_NOT_FOUND
     */
    @Test
    void testCreateWorkflowChannel_VersionNotFound_ThrowsException() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(null);
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(null);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        body.setVersionId("v-not-exist");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body));
            assertEquals(StudioError.WORKFLOW_VERSION_NOT_FOUND, ex.getErrorCode());
        }
    }

    /**
     * 用例描述：modifyWorkflowChannel 修改通道时版本查询为空，抛出 WORKFLOW_VERSION_NOT_FOUND
     * 预制条件：工作流存在，通道存在（oldChannel 非空），版本查询返回 null
     * 输入参数：projectId=p1, workflowId=wf-1, channelId=ch-1, workspaceId=w1, versionId=v-not-exist
     * 预期结果：抛出 AgentStudioException，错误码为 WORKFLOW_VERSION_NOT_FOUND
     */
    @Test
    void testModifyWorkflowChannel_VersionNotFound_ThrowsException() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setWorkspaceId("w1");
        when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(null);

        ModifyChannelReq body = new ModifyChannelReq();
        body.setVersionId("v-not-exist");
        body.setVisibilityScope(ModifyChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        AgentStudioException ex = assertThrows(AgentStudioException.class,
            () -> workflowManagementService.modifyWorkflowChannel("p1", "wf-1", "ch-1", "w1", body));
        assertEquals(StudioError.WORKFLOW_VERSION_NOT_FOUND, ex.getErrorCode());
    }

    /**
     * 用例描述：createWorkflowChannel 新建通道分支版本存在，应正常返回 VersionChannelInfo
     * 预制条件：工作流存在，通道不存在（走新建分支），版本查询返回有效版本
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=WEB_PAGE, versionId=v-1
     * 预期结果：返回非空 VersionChannelInfo，insert 与 agent-runtime createReleaseInfo 被调用
     */
    @Test
    void testCreateWorkflowChannel_NewChannelSuccess() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(null);

        ReleaseVersion version = new ReleaseVersion();
        version.setVersionId("v-1");
        version.setVersionName("Version 1.0");
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(version);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("channel-1");
        channel.setAppId("wf-1");
        channel.setAppType("WORKFLOW");
        channel.setVersionId("v-1");
        channel.setVersionName("Version 1.0");
        channel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        channel.setStatus("released");
        when(releaseChannelMapper.selectByPrimaryKey(any())).thenReturn(channel);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        body.setVersionId("v-1");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            VersionChannelInfo result = workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertEquals("channel-1", result.getId());
            assertEquals("v-1", result.getVersionId());
            verify(releaseChannelMapper).insert(any(ReleaseChannel.class));
            verify(agentRuntimeClient).createReleaseInfo(eq("token"), eq("p1"), any());
        }
    }

    /**
     * 用例描述：createWorkflowChannel 通道已存在（更新分支），版本存在时直接更新通道记录
     * 预制条件：工作流存在，通道已存在（oldChannel 非空，WEB_PAGE 渠道）
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=WEB_PAGE, versionId=v-1
     * 预期结果：updateByPrimaryKeySelective 被调用，同步删除旧发布信息并新建发布信息
     */
    @Test
    void testCreateWorkflowChannel_UpdateBranchSuccess() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        oldChannel.setShortCode("short-001");
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);

        ReleaseVersion version = new ReleaseVersion();
        version.setVersionId("v-1");
        version.setVersionName("Version 1.0");
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(version);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setAppId("wf-1");
        channel.setAppType("WORKFLOW");
        channel.setVersionId("v-1");
        channel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        channel.setStatus("released");
        when(releaseChannelMapper.selectByPrimaryKey(any())).thenReturn(channel);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        body.setVersionId("v-1");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            VersionChannelInfo result = workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertEquals("ch-1", result.getId());
            verify(releaseChannelMapper).updateByPrimaryKeySelective(any(ReleaseChannel.class));
            verify(agentRuntimeClient).deleteReleaseInfo(eq("token"), eq("p1"), eq("short-001"),
                eq(CommonConstant.WEB_PAGE_CHANNEL), any());
            verify(agentRuntimeClient).createReleaseInfo(eq("token"), eq("p1"), any());
        }
    }

    /**
     * 用例描述：createWorkflowChannel 发布到 agentBuilder 空间时直接调用 agentSpaceService.publish
     * 预制条件：工作流存在，channelType=agentBuilder
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1
     * 预期结果：返回非空 VersionChannelInfo，agentSpaceService.publish 被调用
     */
    @Test
    void testCreateWorkflowChannel_AgentBuilderChannel() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setWorkflowType("chat");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.AGENT_BUILDER);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            VersionChannelInfo result = workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body);

            assertNotNull(result);
            verify(agentSpaceService).publish(any(ReleaseChannel.class));
        }
    }

    /**
     * 用例描述：createWorkflowChannel 百宝箱发布通道未启用时抛出 WORKFLOW_CHANNEL_TYPE_INCORRECT
     * 预制条件：工作流存在，publishAppEnable=false（默认），channelType=APP_STORE
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1
     * 预期结果：抛出 AgentStudioException，错误码为 WORKFLOW_CHANNEL_TYPE_INCORRECT
     */
    @Test
    void testCreateWorkflowChannel_AppStoreNotSupported() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.APP_STORE_CHANNEL);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body));
            assertEquals(StudioError.WORKFLOW_CHANNEL_TYPE_INCORRECT, ex.getErrorCode());
        }
    }

    /**
     * 用例描述：createWorkflowChannel 通道类型非法时抛出 WORKFLOW_CHANNEL_TYPE_INCORRECT
     * 预制条件：工作流存在，channelType=INVALID
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1
     * 预期结果：抛出 AgentStudioException，错误码为 WORKFLOW_CHANNEL_TYPE_INCORRECT
     */
    @Test
    void testCreateWorkflowChannel_InvalidChannelType() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType("INVALID");

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body));
            assertEquals(StudioError.WORKFLOW_CHANNEL_TYPE_INCORRECT, ex.getErrorCode());
        }
    }

    /**
     * 用例描述：createWorkflowChannel 更新分支（通道已存在）版本查询为空时，抛出 WORKFLOW_VERSION_NOT_FOUND
     * 预制条件：工作流存在，通道已存在（oldChannel 非空，WEB_PAGE 渠道），版本查询返回 null
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=WEB_PAGE, versionId=v-not-exist
     * 预期结果：抛出 AgentStudioException 错误码 WORKFLOW_VERSION_NOT_FOUND，且不执行通道更新
     */
    @Test
    void testCreateWorkflowChannel_UpdateBranchVersionNotFound_ThrowsException() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        oldChannel.setShortCode("short-001");
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(null);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        body.setVersionId("v-not-exist");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");

            AgentStudioException ex = assertThrows(AgentStudioException.class,
                () -> workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body));
            assertEquals(StudioError.WORKFLOW_VERSION_NOT_FOUND, ex.getErrorCode());
            verify(releaseChannelMapper, never()).updateByPrimaryKeySelective(any(ReleaseChannel.class));
        }
    }

    /**
     * 用例描述：createWorkflowChannel 更新分支版本存在时，正确设置 versionId/versionName 并更新通道记录
     * 预制条件：工作流存在，通道已存在（oldChannel 非空，WEB_PAGE 渠道），版本查询返回 v-1/Version 1.0
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=WEB_PAGE, versionId=v-1
     * 预期结果：updateByPrimaryKeySelective 更新参数中 versionId=v-1、versionName=Version 1.0
     */
    @Test
    void testCreateWorkflowChannel_UpdateBranchShouldSetVersionInfo() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        oldChannel.setShortCode("short-001");
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);

        ReleaseVersion version = new ReleaseVersion();
        version.setVersionId("v-1");
        version.setVersionName("Version 1.0");
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(version);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setAppId("wf-1");
        channel.setAppType("WORKFLOW");
        channel.setVersionId("v-1");
        channel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        channel.setStatus("released");
        when(releaseChannelMapper.selectByPrimaryKey(any())).thenReturn(channel);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        body.setVersionId("v-1");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            VersionChannelInfo result = workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertEquals("ch-1", result.getId());
            ArgumentCaptor<ReleaseChannel> captor = ArgumentCaptor.forClass(ReleaseChannel.class);
            verify(releaseChannelMapper).updateByPrimaryKeySelective(captor.capture());
            ReleaseChannel updated = captor.getValue();
            assertEquals("v-1", updated.getVersionId());
            assertEquals("Version 1.0", updated.getVersionName());
        }
    }

    /**
     * 用例描述：createWorkflowChannel 更新分支为 CLOUD_STORE 渠道时，同样校验版本并同步删除旧发布信息
     * 预制条件：工作流存在，通道已存在（oldChannel 非空，CLOUD_STORE 渠道），版本查询返回 v-1/Version 1.0
     * 输入参数：projectId=p1, workflowId=wf-1, workspaceId=w1, channelType=CLOUD_STORE, versionId=v-1
     * 预期结果：updateByPrimaryKeySelective 参数 versionId/versionName 正确，
     *           deleteReleaseInfo 以 CLOUD_STORE 渠道调用
     */
    @Test
    void testCreateWorkflowChannel_UpdateBranchCloudStoreShouldSyncReleaseInfo() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setChannelType(CommonConstant.CLOUD_STORE_CHANNEL);
        oldChannel.setShortCode("short-002");
        when(releaseChannelMapper.selectByAppIdAndTypeAndWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);

        ReleaseVersion version = new ReleaseVersion();
        version.setVersionId("v-1");
        version.setVersionName("Version 1.0");
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(version);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setAppId("wf-1");
        channel.setAppType("WORKFLOW");
        channel.setVersionId("v-1");
        channel.setChannelType(CommonConstant.CLOUD_STORE_CHANNEL);
        channel.setStatus("released");
        when(releaseChannelMapper.selectByPrimaryKey(any())).thenReturn(channel);

        CreateChannelReq body = new CreateChannelReq();
        body.setChannelType(CommonConstant.CLOUD_STORE_CHANNEL);
        body.setVersionId("v-1");
        body.setVisibilityScope(CreateChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user1");
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            VersionChannelInfo result = workflowManagementService.createWorkflowChannel("p1", "wf-1", "w1", body);

            assertNotNull(result);
            assertEquals("ch-1", result.getId());
            ArgumentCaptor<ReleaseChannel> captor = ArgumentCaptor.forClass(ReleaseChannel.class);
            verify(releaseChannelMapper).updateByPrimaryKeySelective(captor.capture());
            ReleaseChannel updated = captor.getValue();
            assertEquals("v-1", updated.getVersionId());
            assertEquals("Version 1.0", updated.getVersionName());
            verify(agentRuntimeClient).deleteReleaseInfo(eq("token"), eq("p1"), eq("short-002"),
                eq(CommonConstant.CLOUD_STORE_CHANNEL), any());
            verify(agentRuntimeClient).createReleaseInfo(eq("token"), eq("p1"), any());
        }
    }

    /**
     * 用例描述：modifyWorkflowChannel 版本存在时正常修改通道并同步发布信息
     * 预制条件：工作流存在，通道存在（WEB_PAGE 渠道），版本查询返回有效版本
     * 输入参数：projectId=p1, workflowId=wf-1, channelId=ch-1, workspaceId=w1, versionId=v-2
     * 预期结果：返回非空 VersionChannelInfo，updateByPrimaryKeySelective 与 createReleaseInfo 被调用
     */
    @Test
    void testModifyWorkflowChannel_Success() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel oldChannel = new ReleaseChannel();
        oldChannel.setId("ch-1");
        oldChannel.setWorkspaceId("w1");
        oldChannel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        oldChannel.setShortCode("short-001");
        when(releaseChannelMapper.selectByIdAppIdWorkspaceId(anyString(), anyString(), anyString(), anyString()))
            .thenReturn(oldChannel);

        ReleaseVersion version = new ReleaseVersion();
        version.setVersionId("v-2");
        version.setVersionName("Version 2.0");
        when(releaseVersionMapper.selectByAppIdAndVersionId(anyString(), anyString())).thenReturn(version);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setAppId("wf-1");
        channel.setAppType("WORKFLOW");
        channel.setVersionId("v-2");
        channel.setChannelType(CommonConstant.WEB_PAGE_CHANNEL);
        when(releaseChannelMapper.selectByPrimaryKey("ch-1")).thenReturn(channel);

        ModifyChannelReq body = new ModifyChannelReq();
        body.setVersionId("v-2");
        body.setVisibilityScope(ModifyChannelReq.VisibilityScopeEnum.TENANT);
        body.setCallCount(100);

        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserId).thenReturn("uid-1");
            ctx.when(RequestContextUtils::getRequestAuthToken).thenReturn("token");

            VersionChannelInfo result = workflowManagementService.modifyWorkflowChannel("p1", "wf-1", "ch-1", "w1", body);

            assertNotNull(result);
            assertEquals("ch-1", result.getId());
            assertEquals("v-2", result.getVersionId());
            verify(releaseChannelMapper).updateByPrimaryKeySelective(any(ReleaseChannel.class));
            verify(agentRuntimeClient).deleteReleaseInfo(eq("token"), eq("p1"), eq("short-001"),
                eq(CommonConstant.WEB_PAGE_CHANNEL), any());
            verify(agentRuntimeClient).createReleaseInfo(eq("token"), eq("p1"), any());
        }
    }

    // ==================== exportWorkflows ====================

    @Test
    void testExportWorkflows() {
        ExportParams body = new ExportParams();
        org.springframework.core.io.Resource mockResource = mock(org.springframework.core.io.Resource.class);
        when(agentImportExportService.exportWorkflows(anyString(), anyString(), any())).thenReturn(mockResource);

        var result = workflowManagementService.exportWorkflows("p1", "w1", body);

        assertNotNull(result);
        verify(agentImportExportService).exportWorkflows("p1", "w1", body);
    }

    // ==================== getReferenceType ====================

    @Test
    void testGetReferenceType_SameWorkspace() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("wf-1");
            shareResource.setWorkspaceId("w1");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.WORKFLOW, shareResource);

            assertEquals("direct", result);
        }
    }

    @Test
    void testGetReferenceType_DifferentWorkspace() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("wf-1");
            shareResource.setWorkspaceId("w2");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.WORKFLOW, shareResource);

            assertEquals("share", result);
        }
    }

    @Test
    void testGetReferenceType_WorkflowCrossWorkspace_SkipsInnerTypeCheck() {
        // 历史bug回归：workflow 的 id 查 t_tool 必然落空（isInnerType 恒为 true），
        // 修复前跨空间共享引用被误判为 direct；修复后 workflow 不再走 isInnerType 判断
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("wf-1");
            shareResource.setWorkspaceId("w2");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.WORKFLOW, shareResource);

            assertEquals("share", result);
            verify(pluginBase, never()).isInnerType(anyString());
        }
    }

    @Test
    void testGetReferenceType_McpCrossWorkspace_SkipsInnerTypeCheck() {
        // MCP 资源 id 同样不在 t_tool 中，跨空间共享引用不应因 isInnerType 误判为 direct
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("mcp-1");
            shareResource.setWorkspaceId("w2");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.MCP, shareResource);

            assertEquals("share", result);
            verify(pluginBase, never()).isInnerType(anyString());
        }
    }

    @Test
    void testGetReferenceType_ToolInnerType_Direct() {
        // 内置插件为全局资源，即使跨空间存在共享记录也按直接引用处理（保持既有 TOOL 行为）
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            when(pluginBase.isInnerType("tool-1")).thenReturn(true);

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("tool-1");
            shareResource.setWorkspaceId("w2");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.TOOL, shareResource);

            assertEquals("direct", result);
        }
    }

    @Test
    void testGetReferenceType_ToolCustomCrossWorkspace_Share() {
        // 自定义插件跨空间共享引用按 share 记录（保持既有 TOOL 行为）
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            when(pluginBase.isInnerType("tool-1")).thenReturn(false);

            ShareResourceEntity shareResource = new ShareResourceEntity();
            shareResource.setResourceId("tool-1");
            shareResource.setWorkspaceId("w2");

            String result = workflowManagementService.getReferenceType(ResourceTypeEnum.TOOL, shareResource);

            assertEquals("share", result);
        }
    }

    // ==================== listWorkflowLastVersions ====================

    @Test
    void testListWorkflowLastVersions_Success() {
        ListWorkflowLastVersionsQo qo = new ListWorkflowLastVersionsQo();
        qo.setOffset(0);
        qo.setLimit(10);

        WorkflowVersionEntity versionEntity = new WorkflowVersionEntity();
        versionEntity.setId("wf-1");
        versionEntity.setName("Test");
        versionEntity.setVersionId("v1");
        versionEntity.setVersionName("Version 1");
        List<WorkflowVersionEntity> versionList = List.of(versionEntity);

        when(workflowMapper.selectLastVersionByWorkflowSearchCriteria(anyString(), any())).thenReturn(versionList);

        var result = workflowManagementService.listWorkflowLastVersions("p1", qo);

        assertNotNull(result);
        assertEquals(1, result.getWorkflowVersionList().size());
    }

    @Test
    void testListWorkflowLastVersions_EmptyList() {
        ListWorkflowLastVersionsQo qo = new ListWorkflowLastVersionsQo();
        qo.setOffset(0);
        qo.setLimit(10);

        when(workflowMapper.selectLastVersionByWorkflowSearchCriteria(anyString(), any()))
            .thenReturn(Collections.emptyList());

        var result = workflowManagementService.listWorkflowLastVersions("p1", qo);

        assertNotNull(result);
        assertTrue(result.getWorkflowVersionList().isEmpty());
    }

    @Test
    void testListWorkflowLastVersions_CrossWorkspace() {
        ReflectionTestUtils.setField(workflowManagementService, "publishCrossWorkspace", true);

        ListWorkflowLastVersionsQo qo = new ListWorkflowLastVersionsQo();
        qo.setOffset(0);
        qo.setLimit(10);
        qo.setWorkspaceId("w1");

        when(workflowMapper.selectLastVersionByWorkflowSearchCriteria(anyString(), any()))
            .thenReturn(Collections.emptyList());

        var result = workflowManagementService.listWorkflowLastVersions("p1", qo);

        assertNotNull(result);
        assertNull(qo.getWorkspaceId());
    }

    // ==================== listWorkflowChannels ====================

    @Test
    void testListWorkflowChannels_Success() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        ReleaseChannel channel = new ReleaseChannel();
        channel.setId("ch-1");
        channel.setChannelType("web_page");
        List<ReleaseChannel> channels = new ArrayList<>(List.of(channel));
        when(releaseChannelMapper.selectByAppId(anyString(), anyString())).thenReturn(channels);

        VersionListRsp versionListRsp = new VersionListRsp();
        versionListRsp.setVersionList(Collections.emptyList());
        when(agentCommonService.listVersions(anyString(), anyInt())).thenReturn(versionListRsp);

        ListWorkflowChannelsQo qo = new ListWorkflowChannelsQo();
        qo.setWorkspaceId("w1");

        var result = workflowManagementService.listWorkflowChannels("p1", "wf-1", qo);

        assertNotNull(result);
        assertEquals(1, result.getCount());
    }

    @Test
    void testListWorkflowChannels_WithAgentBuilder() {
        ReflectionTestUtils.setField(workflowManagementService, "publishAgentBuilderEnable", true);

        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(entity);

        when(releaseChannelMapper.selectByAppId(anyString(), anyString())).thenReturn(new ArrayList<>());

        ReleaseChannel agentBuilderChannel = new ReleaseChannel();
        agentBuilderChannel.setId("ab-1");
        when(agentSpaceService.publishQuery(anyString(), anyString())).thenReturn(agentBuilderChannel);

        VersionListRsp versionListRsp = new VersionListRsp();
        versionListRsp.setVersionList(Collections.emptyList());
        when(agentCommonService.listVersions(anyString(), anyInt())).thenReturn(versionListRsp);

        ListWorkflowChannelsQo qo = new ListWorkflowChannelsQo();
        qo.setWorkspaceId("w1");

        var result = workflowManagementService.listWorkflowChannels("p1", "wf-1", qo);

        assertNotNull(result);
        assertEquals(1, result.getCount());
    }

    // ==================== publishWorkflow ====================

    @Test
    void testPublishWorkflow_Success() {
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class);
             MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            ctx.when(RequestContextUtils::getRequestUserDomainId).thenReturn("domain-1");
            ctx.when(RequestContextUtils::getRequestUserName).thenReturn("user");
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setProjectId("op-project-id");
            entity.setDslPath("dsl/path");
            entity.setWorkflowType("chat");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);
            when(obsService.downloadObsFile(anyString())).thenReturn("{\"configs\":{}}");

            var result = workflowManagementService.publishWorkflow("op-project-id", "wf-1", List.of("tag1"));

            assertNull(result);
            verify(appMapper).deleteByResourceId(eq("wf-1"), eq("op-project-id"), anyString());
            verify(appMapper).insert(any());
            verify(workflowMapper).updateWorkflowEntity(eq("op-project-id"), eq("wf-1"), any());
        }
    }

    // ==================== releaseWorkflowVersion ====================

    @Test
    void testReleaseWorkflowVersion_WorkflowNotFound() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(null);

            CreateVersionReq req = new CreateVersionReq();
            req.setVersionName("v1");

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.releaseWorkflowVersion("p1", "wf-1", "w1", req));
        }
    }

    @Test
    void testReleaseWorkflowVersion_VersionNameAlreadyExists() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);

            ReleaseVersion existingVersion = new ReleaseVersion();
            existingVersion.setVersionName("v1");
            when(releaseVersionMapper.selectByAppId("wf-1")).thenReturn(List.of(existingVersion));

            CreateVersionReq req = new CreateVersionReq();
            req.setVersionName("v1");

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.releaseWorkflowVersion("p1", "wf-1", "w1", req));
        }
    }

    @Test
    void testReleaseWorkflowVersion_ExceedsMaxSize() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);

            List<ReleaseVersion> versions = new ArrayList<>();
            for (int i = 0; i <= 10; i++) {
                ReleaseVersion rv = new ReleaseVersion();
                rv.setVersionName("v" + i);
                versions.add(rv);
            }
            when(releaseVersionMapper.selectByAppId("wf-1")).thenReturn(versions);

            CreateVersionReq req = new CreateVersionReq();
            req.setVersionName("new-version");

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.releaseWorkflowVersion("p1", "wf-1", "w1", req));
        }
    }

    // ==================== updateWorkflow ====================

    @Test
    void testUpdateWorkflow_NotFound() {
        WorkflowInfo body = new WorkflowInfo();
        body.setUpdateTime(System.currentTimeMillis());
        when(workflowMapper.getWorkflowEntityByWorkspaceId(anyString(), anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.updateWorkflow("p1", "wf-1", "w1", body));
    }

    @Test
    void testUpdateWorkflow_NameOnlyRefreshReturnsUpdatedWorkflowDetails() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setProjectId("op-project-id");
        entity.setWorkspaceId("w1");
        entity.setName("旧名称");
        entity.setCode("old-code");
        entity.setDescription("旧描述");
        entity.setWorkflowType("chat");
        entity.setDslPath("dsl/path");
        when(workflowMapper.getWorkflowEntityByWorkspaceId("op-project-id", "w1", "wf-1")).thenReturn(entity);
        String originDsl = "{\"id\":\"wf-1\",\"name\":\"旧名称\",\"code\":\"old-code\","
            + "\"description\":\"旧描述\",\"nodes\":[],\"configs\":{}}";
        when(obsService.downloadObsFile("dsl/path")).thenReturn(originDsl);
        when(obsService.uploadObsFile(eq("wf-1"), eq("wf-1"), anyString(), anyString(), anyString()))
            .thenReturn("flow/path");
        when(workflowCommonService.workflowDslToIr(eq("wf-1"), any(), any(), isNull())).thenReturn("ir/path");

        WorkflowInfo body = new WorkflowInfo();
        body.setName("新名称");
        body.setDescription("新描述");
        body.setUpdateTime(System.currentTimeMillis());

        WorkflowInfo result;
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestProjectId).thenReturn("op-project-id");
            ctx.when(RequestContextUtils::getRequestWorkspaceId).thenReturn("w1");
            result = workflowManagementService.updateWorkflow("op-project-id", "wf-1", "w1", body);
        }

        ArgumentCaptor<String> dslCaptor = ArgumentCaptor.forClass(String.class);
        verify(obsService).uploadObsFile(eq("wf-1"), eq("wf-1"), anyString(), dslCaptor.capture(), anyString());
        assertTrue(dslCaptor.getValue().contains("新名称"));
        assertTrue(dslCaptor.getValue().contains("新描述"));
        assertFalse(dslCaptor.getValue().contains("旧名称"));
        assertEquals("新名称", result.getName());
        assertNotNull(result.getWorkflowDetails());
        assertEquals("新名称", result.getWorkflowDetails().get("name"));
        assertEquals("新描述", result.getWorkflowDetails().get("description"));
    }

    // ==================== getWorkflowEnvs ====================

    @Test
    void testGetWorkflowEnvs_WorkflowNotFound() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(null);

            GetWorkflowEnvsQo qo = new GetWorkflowEnvsQo();
            qo.setVersionId("");
            qo.setNestedCheck(false);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.getWorkflowEnvs("p1", "wf-1", qo));
        }
    }

    @Test
    void testGetWorkflowEnvs_NoEnvironment() {
        try (MockedStatic<ThreadLocalUtils> tl = mockStatic(ThreadLocalUtils.class)) {
            tl.when(ThreadLocalUtils::getWorkspaceId).thenReturn("w1");

            WorkflowEntity entity = new WorkflowEntity();
            entity.setId("wf-1");
            entity.setDslPath("dsl/path");
            when(workflowCommonService.getWorkflowByWorkspaceAndOpProject(anyString(), anyString(), anyString()))
                .thenReturn(entity);
            when(obsService.downloadObsFile(anyString())).thenReturn("{\"nodes\":[],\"configs\":{}}");

            GetWorkflowEnvsQo qo = new GetWorkflowEnvsQo();
            qo.setVersionId("");
            qo.setNestedCheck(false);

            var result = workflowManagementService.getWorkflowEnvs("p1", "wf-1", qo);

            assertNotNull(result);
            assertTrue(result.getVariables().isEmpty());
        }
    }

    // ==================== generateWorkflowPrologue ====================

    @Test
    void testGenerateWorkflowPrologue_WorkflowNotFound() {
        when(workflowMapper.selectByWorkflowId(anyString(), anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.generateWorkflowPrologue("p1", "wf-1", "w1"));
    }

    @Test
    void testGenerateWorkflowPrologue_NoDefaultModel() {
        WorkflowEntity entity = new WorkflowEntity();
        entity.setId("wf-1");
        entity.setDslPath("dsl/path");
        when(workflowMapper.selectByWorkflowId(anyString(), anyString(), anyString())).thenReturn(entity);
        when(obsService.downloadObsFile(anyString())).thenReturn("{\"configs\":{}}");

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.generateWorkflowPrologue("p1", "wf-1", "w1"));
    }

    // ==================== recommendedWorkflowQuestions ====================

    @Test
    void testRecommendedWorkflowQuestions_WorkflowNotFound() {
        when(workflowMapper.selectByWorkflowId(anyString(), anyString(), anyString())).thenReturn(null);

        assertThrows(AgentStudioException.class, () ->
            workflowManagementService.recommendedWorkflowQuestions("p1", "wf-1", "w1"));
    }

    // ==================== parseThirdpartyWorkflowFile ====================

    @Test
    void testParseThirdpartyWorkflowFile_Exception() {
        try (MockedStatic<com.openjiuwen.studio.agent.common.utils.FileCommonUtils> fu =
                 mockStatic(com.openjiuwen.studio.agent.common.utils.FileCommonUtils.class)) {
            fu.when(() -> com.openjiuwen.studio.agent.common.utils.FileCommonUtils.validatedFile(any(), anyLong(), anyString()))
                .thenThrow(new RuntimeException("file error"));

            org.springframework.web.multipart.MultipartFile file = mock(org.springframework.web.multipart.MultipartFile.class);

            assertThrows(AgentStudioException.class, () ->
                workflowManagementService.parseThirdpartyWorkflowFile("dify", "w1", "p1", file));
        }
    }
}

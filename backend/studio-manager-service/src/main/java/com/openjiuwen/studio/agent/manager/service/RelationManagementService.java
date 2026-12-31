/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.service;

import com.alibaba.fastjson2.JSON;
import com.alibaba.fastjson2.JSONArray;
import com.alibaba.fastjson2.JSONObject;
import com.alibaba.fastjson2.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.github.pagehelper.PageHelper;
import com.github.pagehelper.PageInfo;
import com.openjiuwen.studio.agent.agentbase.service.KnowledgeBaseServiceImpl;
import com.openjiuwen.studio.agent.common.constant.Constants;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.LanguageUtils;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.bo.SkillDetails;
import com.openjiuwen.studio.agent.manager.constant.CommonConstant;
import com.openjiuwen.studio.agent.manager.dto.KnowledgeBaseListItem;
import com.openjiuwen.studio.agent.manager.dto.ListAppRelationsQo;
import com.openjiuwen.studio.agent.manager.dto.ListDependencyQo;
import com.openjiuwen.studio.agent.manager.dto.ListKnowledgeBasesQo;
import com.openjiuwen.studio.agent.manager.dto.ListResourceRelationsQo;
import com.openjiuwen.studio.agent.manager.dto.ListResourcesRelationsQo;
import com.openjiuwen.studio.agent.manager.dto.ListVersionsQo;
import com.openjiuwen.studio.agent.manager.dto.McpServerReference;
import com.openjiuwen.studio.agent.manager.dto.McpServiceToolEntity;
import com.openjiuwen.studio.agent.manager.dto.Relation;
import com.openjiuwen.studio.agent.manager.dto.RelationList;
import com.openjiuwen.studio.agent.manager.dto.ResourceMapping;
import com.openjiuwen.studio.agent.manager.dto.ResourceMappingList;
import com.openjiuwen.studio.agent.manager.dto.ResourceDependency;
import com.openjiuwen.studio.agent.manager.dto.ResourceDependencyResponseBody;
import com.openjiuwen.studio.agent.manager.dto.ResourceVersionResponseBody;
import com.openjiuwen.studio.agent.manager.dto.ResourceVersionInfo;
import com.openjiuwen.studio.agent.manager.dto.VersionInfo;
import com.openjiuwen.studio.agent.manager.dto.VersionReference;
import com.openjiuwen.studio.agent.manager.dto.VersionReferenceCount;
import com.openjiuwen.studio.agent.manager.dto.VersionReferenceListRsp;
import com.openjiuwen.studio.agent.manager.dto.SkillReference;
import com.openjiuwen.studio.agent.manager.dto.ToolReference;
import com.openjiuwen.studio.agent.manager.dto.WorkflowFieldVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowNodeVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowVO;
import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.ResourceParam;
import com.openjiuwen.studio.agent.manager.service.IrAdapterService;
import com.openjiuwen.studio.agent.manager.dto.plugin.ToolInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.ToolInputSchema;
import com.openjiuwen.studio.agent.manager.entity.Agent;
import com.openjiuwen.studio.agent.manager.entity.KnowledgeRepoEntity;
import com.openjiuwen.studio.agent.manager.entity.MappingEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;
import com.openjiuwen.studio.agent.manager.entity.MemoryRepoEntity;
import com.openjiuwen.studio.agent.manager.entity.ReleaseVersion;
import com.openjiuwen.studio.agent.manager.entity.ShareResourceEntity;
import com.openjiuwen.studio.agent.manager.entity.ShareScopeEntity;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;
import com.openjiuwen.studio.agent.manager.entity.WorkflowEntity;
import com.openjiuwen.studio.agent.manager.entity.WorkspaceEntity;
import com.openjiuwen.studio.agent.manager.entity.md.ModelServiceBase;
import com.openjiuwen.studio.agent.manager.entity.plugin.PluginEntity;
import com.openjiuwen.studio.agent.manager.enums.AgentType;
import com.openjiuwen.studio.agent.manager.enums.ResourceTypeEnum;
import com.openjiuwen.studio.agent.manager.enums.relation.ReferenceTypeEnum;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.mapper.HistoryWorkflowMapper;
import com.openjiuwen.studio.agent.manager.mapper.MappingMapper;
import com.openjiuwen.studio.agent.manager.mapper.MemoryRepoMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.mapper.ShareResourceMapper;
import com.openjiuwen.studio.agent.manager.mapper.ShareScopeMapper;
import com.openjiuwen.studio.agent.manager.mapper.SkillMapper;
import com.openjiuwen.studio.agent.manager.mapper.ToolMapper;
import com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper;
import com.openjiuwen.studio.agent.manager.mapper.plugin.PluginMapper;
import com.openjiuwen.studio.agent.manager.mapper.workspace.WorkspaceMapper;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;
import com.openjiuwen.studio.agent.manager.rce.models.assistant.KnowledgeRepoListRsp;
import com.openjiuwen.studio.agent.manager.service.mcp.auth.IMcpBase;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServiceDao;
import com.openjiuwen.studio.agent.manager.service.md.ModelServiceManager;
import com.openjiuwen.studio.agent.manager.service.plugin.IPlugin;
import com.openjiuwen.studio.agent.manager.service.plugin.IPluginBase;
import com.openjiuwen.studio.agent.manager.service.share.ShareInnerService;
import com.openjiuwen.studio.agent.manager.utils.CommonUtil;
import com.openjiuwen.studio.agent.manager.utils.JsonUtils;
import com.openjiuwen.studio.agent.manager.utils.McpJsonUtils;
import com.openjiuwen.studio.agent.manager.utils.WorkflowUtils;
import com.openjiuwen.studio.agent.manager.workflow.jiuwen.models.SchemaConfig;

import jakarta.annotation.Resource;
import lombok.extern.slf4j.Slf4j;

import org.apache.commons.collections4.CollectionUtils;
import org.apache.commons.lang3.ObjectUtils;
import org.apache.commons.lang3.StringUtils;
import org.apache.commons.lang3.Strings;
import org.jetbrains.annotations.NotNull;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeSet;
import java.util.UUID;
import java.util.function.Function;
import java.util.stream.Collectors;

/**
 * 依赖管理
 *
 */
@Slf4j
@Service
public class RelationManagementService implements IRelationManagementService {
    /**
     * 最大递归深度
     */
    private static final int NESTED_DEEP = 10;

    @Autowired
    private ReleaseVersionMapper releaseVersionMapper;

    @Autowired
    private AgentMapper agentMapper;

    @Autowired
    private MappingMapper mappingMapper;

    @Autowired
    private WorkflowMapper workflowMapper;

    @Autowired
    private HistoryWorkflowMapper historyWorkflowMapper;

    @Autowired
    private PluginMapper pluginMapper;

    @Autowired
    private ToolMapper toolMapper;

    @Autowired
    private WorkspaceMapper workspaceMapper;

    @Autowired
    private MemoryRepoMapper memoryRepoMapper;

    @Autowired
    private IPlugin pluginService;

    @Value("${tool.bound.limit:20}")
    private int toolBoundLimit;

    @Value("${knowledge.bound.limit:3}")
    private int knowledgeRepoBoundLimit;

    @Value("${workflow.bound.limit:5}")
    private int workflowBoundLimit;

    @Value("${controller.workflow-limit}")
    private int controllerWorkflowLimit;

    @Value("${controller.sub-agent-limit}")
    private int controllerSubAgentLimit;

    @Value("${agent.mcp-bound-limit:5}")
    private int mcpBoundLimit;

    @Value("${mcp.default-icon}")
    private String defaultMcpIcon;

    @Resource
    private McpServiceDao serviceDao;

    @Autowired
    private ModelServiceManager modelServiceManager;

    @Autowired
    private ShareResourceManagerService shareResourceManagerService;

    @Autowired
    private ShareResourceMapper shareResourceMapper;

    @Autowired
    private ShareScopeMapper shareScopeMapper;

    @Autowired
    private MgObsService mgObsService;

    @Autowired
    private IPluginBase pluginBase;

    @Autowired
    private ResourceService resourceService;

    @Autowired
    private ShareInnerService shareInnerService;

    @Autowired
    private IMcpBase mcpBase;

    @Autowired
    private SkillMapper skillMapper;

    @Autowired
    private KnowledgeBaseServiceImpl knowledgeBaseService;

    /**
     * 生成去重的key，用于根据 appId、appVersion、resourceId、resourceVersion 进行去重
     * appVersion 和 resourceVersion 可能为空，需要使用空字符串处理
     *
     * @param entity MappingEntity 实体
     * @return 去重key
     */
    private String getDeduplicationKey(MappingEntity entity) {
        return entity.getAppId() + "|" + (entity.getAppVersion() == null ? "" : entity.getAppVersion())
                + "|" + entity.getResourceId() + "|"
                + (entity.getResourceVersion() == null ? "" : entity.getResourceVersion());
    }

    /**
     * 解析资源的真实属主空间。mapping 落库时 resource_workspace_id 记的是保存方空间，
     * 跨空间判定必须回资源表查询。目前 tool（插件）与 skill 类型需要该口径（资产广场下架前统计），
     * 其余类型返回 null，调用方回退到 mapping 行内字段比较。
     * 资源不存在返回 null（调用方按"宁多报"保守口径放行）；查询异常直接上抛，
     * 与 resolveShareScopeWorkspaces 的失败方向保持一致——宁可接口报错，
     * 也不按"属主未知"全量放行产生误导性的下架确认列表。
     *
     * @param resourceId   资源 id（插件场景可能带 #toolId 后缀）
     * @param resourceType 资源类型
     * @param projectId    项目 id
     * @return 资源真实属主空间 id，资源不存在或不支持的类型返回 null
     */
    private String resolveRealResourceWorkspaceId(String resourceId, String resourceType, String projectId) {
        if (ResourceTypeEnum.TOOL.name().equalsIgnoreCase(resourceType)) {
            String pluginId = StringUtils.substringBefore(resourceId, "#");
            // 按 pluginId 全局查询（projectId 传 null，与 PluginAdapterImpl/unpublishPlugin
            // 口径一致）：广场资产真实属主可能不在当前 project，按 projectId 限定会查成 null，
            // 导致跨空间判定走"无法解析不过滤"而把同空间/共享覆盖引用多计进下架确认。
            PluginEntity pluginEntity = pluginMapper.selectByPrimaryKey(pluginId, null);
            return pluginEntity == null ? null : pluginEntity.getWorkspaceId();
        }
        if (ResourceTypeEnum.SKILL.name().equalsIgnoreCase(resourceType)) {
            SkillDetails skillDetails = skillMapper.searchBySkillId(resourceId);
            return skillDetails == null ? null : skillDetails.getWorkspaceId();
        }
        return null;
    }

    /**
     * 解析资源当前的共享范围（t_share_scope），返回被共享到的空间 id 集合，
     * 包含 'all' 时表示全员共享。资源 id 可能带 #toolId 后缀，共享范围按资源主 id 查询。
     * 查询失败直接上抛（由外层统一转为错误响应）：两个统计口径的失败方向必须一致——
     * 吞掉异常会让 cross_space_only 按无共享多报、reference_type=share 漏报为 0，
     * 均为误导性统计，宁可接口报错也不返回错误口径的数字。
     *
     * @param resourceId 资源 id
     * @return 共享范围覆盖的空间 id 集合
     */
    private Set<String> resolveShareScopeWorkspaces(String resourceId) {
        String scopeResourceId = StringUtils.substringBefore(resourceId, "#");
        List<ShareScopeEntity> shareScopes = shareScopeMapper.selectShareScopesByResourceId(scopeResourceId);
        if (shareScopes == null) {
            return Collections.emptySet();
        }
        return shareScopes.stream()
                .map(ShareScopeEntity::getWorkspaceId)
                .filter(Objects::nonNull)
                .collect(Collectors.toSet());
    }

    /**
     * 判断消费方空间是否被资源共享范围覆盖（含 'all' 全员共享）。
     */
    private boolean isCoveredByShareScope(Set<String> shareScopeWorkspaces, String appWorkspaceId) {
        return appWorkspaceId != null
                && (shareScopeWorkspaces.contains(CommonConstant.ALL)
                        || shareScopeWorkspaces.contains(appWorkspaceId));
    }

    private @NotNull List<Relation> buildRelationsFromMapping(List<MappingEntity> mappingEntities,
        Map<String, String> workspaceInfoMap) {
        return mappingEntities.stream().map(entity -> {
            Relation relation = new Relation();

            relation.setRelationId(entity.getMappingId());

            relation.setAppId(entity.getAppId());
            relation.setAppVersion(entity.getAppVersion());
            relation.setAppType(entity.getAppType());
            // 获取应用名称，根据语言环境和应用类型决定是否从WorkflowEntity获取中文名称
            String appName = entity.getAppName();
            if (LanguageUtils.isChinese() && Constants.AppType.WORKFLOW.equals(entity.getAppType())) {
                WorkflowEntity workflow = workflowMapper.getWorkflowById(entity.getAppId());
                if (!ObjectUtils.isEmpty(workflow)) {
                    appName = workflow.getName();
                }
            }
            relation.setAppName(appName);
            relation.setResourceId(entity.getResourceId());
            relation.setResourceVersion(entity.getResourceVersion());
            relation.setResourceType(entity.getResourceType());
            relation.setResourceName(entity.getResourceName());
            relation.setIsController(false);
            if (Strings.CS.equals(entity.getAppType(), CommonConstant.AGENT)) {
                Agent agent = agentMapper.selectById(entity.getAppId());
                relation.setIsController(
                        agent != null && Strings.CS.equals(agent.getType(), CommonConstant.CONTROLLER));
            }
            String pluginId = StringUtils.substringBefore(entity.getResourceId(), "#");
            PluginEntity plugin = pluginMapper.selectByPrimaryKeyAndWorkspace(pluginId, null, null);
            if (StringUtils.isEmpty(relation.getResourceVersion()) && plugin != null) {
                relation.setResourceVersion(plugin.getLastVersionId());
            }
            relation.setValid(entity.isValid());
            relation.setReferenceType(entity.getReferenceType());
            relation.setAppWorkspaceId(entity.getAppWorkspaceId());
            relation.setAppWorkspaceName(workspaceInfoMap.get(entity.getAppWorkspaceId()));

            // skill版本系统号
            if (ResourceTypeEnum.SKILL.toString().equals(entity.getReferenceType())) {
                relation.setResourceVersionName(entity.getExtendInfo());
            }

            return relation;
        }).collect(Collectors.toList());
    }

    private static @NotNull Relation buildRelationFromMapping(MappingEntity entity) {
        Relation relation = new Relation();
        relation.setRelationId(entity.getMappingId());
        relation.setAppId(entity.getAppId());
        relation.setAppVersion(entity.getAppVersion());
        relation.setAppType(entity.getAppType());
        relation.setAppName(entity.getAppName());
        relation.setResourceId(entity.getResourceId());
        relation.setResourceVersion(entity.getResourceVersion());
        relation.setResourceType(entity.getResourceType());
        relation.setResourceName(entity.getResourceName());
        relation.setReferenceType(entity.getReferenceType());
        relation.setValid(entity.isValid());
        return relation;
    }

    /**
     * 根据传入的知识库绑定信息关联agent
     *
     * @param projectId projectId
     * @param agentId agentId
     * @param knowledgeReferences knowledgeReferences
     * @return List
     */
    @Transactional
    public List<MappingEntity> createAgentKnowledge(String projectId, String workspaceId, String agentId,
        String versionId, List<MappingEntity> knowledgeReferences) {
        log.debug(
            "Entering createAgentKnowledge with parameters: projectId={}, workspaceId={}, agentId={}, versionId={}, knowledgeReferences.size={}",
            projectId, workspaceId, agentId, versionId, knowledgeReferences != null ? knowledgeReferences.size() : 0);

        if (CollectionUtils.isEmpty(knowledgeReferences)) {
            return new ArrayList<>();
        }
        if (knowledgeReferences.size() > knowledgeRepoBoundLimit) {
            throw new AgentStudioException(StudioError.KNOWLEDGE_REPO_NUMBER_EXCEED_LIMIT);
        }

        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }

        // 校验知识库是否存在
        List<String> knowledgeRepoIds = knowledgeReferences.stream()
            .map(MappingEntity::getResourceId)
            .distinct()
            .toList();
        final List<KnowledgeRepoEntity> knowledgeRepos = getExistKnowledgeRepos(projectId, workspaceId,
            knowledgeRepoIds);
        final List<String> existRepoIds = knowledgeRepos.stream()
            .map(KnowledgeRepoEntity::getKnowledgeRepoId)
            .toList(); // 取出目前存在所有知识库id
        List<String> notExistRepoIds = knowledgeRepoIds.stream().filter(id -> !existRepoIds.contains(id)).toList();
        if (!CollectionUtils.isEmpty(notExistRepoIds)) {
            log.error("These knowledge repos does not exist: {}", notExistRepoIds);
        }

        // 校验知识库绑定数量
        final List<MappingEntity> agentKnowledgeList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.REPO_TYPE);
        if (!CollectionUtils.isEmpty(agentKnowledgeList) && versionId == null) {
            List<String> boundRepoIds = agentKnowledgeList.stream().map(MappingEntity::getResourceId).toList();
            knowledgeRepos.removeIf(knowledgeRepo -> boundRepoIds.contains(knowledgeRepo.getKnowledgeRepoId()));

            // 传入的知识库都是已绑定的，直接返回
            if (CollectionUtils.isEmpty(knowledgeRepos)) {
                return knowledgeReferences;
            }
            if (knowledgeRepos.size() + boundRepoIds.size() > knowledgeRepoBoundLimit) {
                throw new AgentStudioException(StudioError.KNOWLEDGE_REPO_NUMBER_EXCEED_LIMIT);
            }
        }

        // 关联agent和knowledgeRepos
        List<MappingEntity> agentKnowledges = new ArrayList<>();
        for (KnowledgeRepoEntity knowledgeRepo : knowledgeRepos) {
            MappingEntity agentKnowledge = new MappingEntity();
            agentKnowledge.setMappingId(UUID.randomUUID().toString());
            agentKnowledge.setAppId(agentId);
            agentKnowledge.setAppType(CommonConstant.AGENT_TYPE);
            agentKnowledge.setAppName(agent.getName());
            agentKnowledge.setAppVersion(versionId);
            agentKnowledge.setResourceId(knowledgeRepo.getKnowledgeRepoId());
            agentKnowledge.setResourceType(CommonConstant.REPO_TYPE);
            agentKnowledge.setResourceName(knowledgeRepo.getDisplayName());
            agentKnowledges.add(agentKnowledge);
        }

        if (!CollectionUtils.isEmpty(agentKnowledges)) {
            mappingMapper.insertBatch(agentKnowledges);
        }
        return knowledgeReferences;
    }

    /**
     * 根据传入的插件绑定信息关联agent
     *
     * @param projectId projectId
     * @param agentId agentId
     * @param toolReferences toolReferences
     * @return List
     */
    @Transactional
    public List<MappingEntity> createAgentTool(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> toolReferences) {
        if (toolReferences == null || toolReferences.isEmpty()) {
            return new ArrayList<>();
        }
        if (toolReferences.size() > toolBoundLimit) {
            throw new AgentStudioException(StudioError.TOOL_NUMBER_EXCEED_LIMIT);
        }

        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }

        // 校验tools是否都存在
        List<MappingEntity> uniqueToolReferences = toolReferences.stream()
            .collect(Collectors.collectingAndThen(
                Collectors.toCollection(() -> new TreeSet<>(Comparator.comparing(MappingEntity::getResourceId))),
                ArrayList::new));

        List<String> pluginIds = uniqueToolReferences.stream()
            .map(MappingEntity::getResourceId)
            .map(id -> id.split("#"))
            .map(id -> id[0])
            .toList();

        final List<PluginEntity> pluginLists = pluginService.getPlugin(projectId, workspaceId, pluginIds);
        Set<String> dbPluginAndToolIdSet = new HashSet<>();
        for (PluginEntity pluginEntity : pluginLists) {
            if (StringUtils.isNotBlank(pluginEntity.getRequestInfo())
                    || "custom".equals(pluginEntity.getCallMode())) {
                dbPluginAndToolIdSet.add(pluginEntity.getPluginId());
            } else {
                // 未知格式
                String detail = String.format(
                    "Plugin [%s] has empty request_info and call_mode is not custom.",
                    pluginEntity.getPluginId());
                throw new AgentStudioException(StudioError.TOOL_INPUT_INVALID, List.of(detail), detail);
            }
        }

        List<String> extrasPluginAndToolId = uniqueToolReferences.stream()
            .map(MappingEntity::getResourceId)
            .map(id -> id.split("#"))
            .map(id -> id[0])
            .filter(id -> !dbPluginAndToolIdSet.contains(id))
            .toList();
        if (!CollectionUtils.isEmpty(extrasPluginAndToolId)) {
            log.error("These tool does not exist: {}", extrasPluginAndToolId);
            throw new AgentStudioException(StudioError.TOOL_NOT_EXIST,
                String.format("tool ids %s not exist", extrasPluginAndToolId));
        }

        // 去除已绑定的ToolReference
        List<MappingEntity> mappingAgentTools = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.TOOL_TYPE);

        if (!CollectionUtils.isEmpty(mappingAgentTools) && versionId == null) {
            List<String> boundToolId = mappingAgentTools.stream().map(MappingEntity::getResourceId).toList();
            log.info("These tools have been bound: {}", boundToolId);
            uniqueToolReferences.removeIf(toolReference -> boundToolId.contains(toolReference.getResourceId()));
            if (uniqueToolReferences.size() + boundToolId.size() > toolBoundLimit) {
                throw new AgentStudioException(StudioError.TOOL_NUMBER_EXCEED_LIMIT);
            }
        }

        // 传入的ToolReference都是已绑定的，直接返回
        if (CollectionUtils.isEmpty(uniqueToolReferences)) {
            return toolReferences;
        }

        // 关联agent和tools
        List<MappingEntity> agentToolSet = new ArrayList<>();
        for (PluginEntity pluginEntity : pluginLists) {
            if (StringUtils.isNotBlank(pluginEntity.getRequestInfo())
                    || "custom".equals(pluginEntity.getCallMode())) {
                if (pluginService.isNewTool(pluginEntity)) {
                    JSONObject jsonObject = JSON.parseObject(pluginEntity.getRequestInfo());
                    List<ToolInfo> toolsInfo = jsonObject.getList("tool_info", ToolInfo.class);
                    for (ToolInfo tool : toolsInfo) {
                        String resourceId = pluginEntity.getPluginId() + "#" + tool.getToolId();
                        if (uniqueToolReferences.stream()
                            .noneMatch(toolReference -> toolReference.getResourceId().equals(resourceId))) {
                            continue;
                        }
                        MappingEntity agentTools = new MappingEntity();
                        agentTools.setMappingId(UUID.randomUUID().toString());
                        agentTools.setAppId(agentId);
                        agentTools.setAppType(CommonConstant.AGENT_TYPE);
                        agentTools.setAppName(agent.getName());
                        agentTools.setAppVersion(versionId);
                        agentTools.setResourceId(resourceId);
                        agentTools.setAppWorkspaceId(workspaceId);
                        // 记录资源真实属主空间：共享统计 SQL 按 resource_workspace_id=属主空间 过滤，
                        // Agent→插件引用历史上不写该列（恒 NULL）导致共享统计漏算 Agent 侧引用（#1733 测试反馈）
                        agentTools.setResourceWorkspaceId(pluginEntity.getWorkspaceId());
                        // 获取插件版本号
                        for (MappingEntity toolReference : toolReferences) {
                            if (toolReference.getResourceId().equals(resourceId)) {
                                agentTools.setResourceVersion(toolReference.getResourceVersion());
                                break;
                            }
                        }
                        agentTools.setResourceType(CommonConstant.TOOL_TYPE);
                        agentTools.setResourceName(tool.getToolDisplayName());
                        agentTools.setResourceDesc(tool.getToolDesc());
                        agentTools.setReferenceType(toolReferences.stream()
                            .filter(toolReference -> toolReference.getResourceId().equals(resourceId))
                            .findFirst()
                            .map(MappingEntity::getReferenceType)
                            .orElse(ReferenceTypeEnum.DIRECT.getValue()));
                        String resourceVersion = agentTools.getResourceVersion();
                        agentTools.setExtendInfo(
                            parseToolInput2ResourceParameter(resourceId, resourceVersion, tool.getToolId(),
                                pluginService.isNewTool(pluginEntity)));
                        agentToolSet.add(agentTools);
                    }
                } else {
                    MappingEntity agentTools = new MappingEntity();
                    agentTools.setMappingId(UUID.randomUUID().toString());
                    agentTools.setAppId(agentId);
                    agentTools.setAppType(CommonConstant.AGENT_TYPE);
                    agentTools.setAppName(agent.getName());
                    agentTools.setAppVersion(versionId);
                    agentTools.setResourceId(pluginEntity.getPluginId() + "#0");
                    // 获取插件版本号
                    for (MappingEntity toolReference : toolReferences) {
                        if (toolReference.getResourceId().equals(pluginEntity.getPluginId() + "#0")) {
                            agentTools.setResourceVersion(toolReference.getResourceVersion());
                            break;
                        }
                    }
                    agentTools.setResourceType(CommonConstant.TOOL_TYPE);
                    agentTools.setResourceName(pluginEntity.getPluginDisplayName());
                    agentTools.setResourceDesc(pluginEntity.getPluginDesc());
                    agentTools.setReferenceType(toolReferences.stream()
                        .filter(
                            toolReference -> toolReference.getResourceId().equals(pluginEntity.getPluginId() + "#0"))
                        .findFirst()
                        .map(MappingEntity::getReferenceType)
                        .orElse(ReferenceTypeEnum.DIRECT.getValue()));
                    agentTools.setAppWorkspaceId(workspaceId);
                    // 同上：记录资源真实属主空间，避免共享统计漏算 Agent 侧引用（#1733 测试反馈）
                    agentTools.setResourceWorkspaceId(pluginEntity.getWorkspaceId());
                    String resourceVersion = agentTools.getResourceVersion();
                    agentTools.setExtendInfo(
                        parseToolInput2ResourceParameter(pluginEntity.getPluginId(), resourceVersion, null,
                            pluginService.isNewTool(pluginEntity)));
                    agentToolSet.add(agentTools);
                }
            } else {
                // 未知格式
                String detail = String.format(
                    "Plugin [%s] has empty request_info and call_mode is not custom.",
                    pluginEntity.getPluginId());
                throw new AgentStudioException(StudioError.TOOL_INPUT_INVALID, List.of(detail), detail);
            }
        }
        log.debug("Mappings to insert: {}", agentToolSet);

        if (!CollectionUtils.isEmpty(agentToolSet)) {
            mappingMapper.insertBatch(agentToolSet);
        }
        return toolReferences;
    }

    /**
     * 解析工具的InputSchema
     *
     * @param resourceId 资源Id
     * @param versionId 版本Id
     * @param toolId 工具Id
     * @param newTool
     * @return resourceParameter
     */
    private String parseToolInput2ResourceParameter(String resourceId, String versionId, String toolId,
        boolean newTool) {
        // 未发布的工具查询tool表，已发布的查询obs
        ToolEntity toolEntity;
        String inputSchemaStr;
        if (StringUtils.isBlank(versionId)) {
            toolEntity = toolMapper.selectById(resourceId.split("#")[0]);
            inputSchemaStr = toolEntity != null ? toolEntity.getInputSchema() : null;
            if (!newTool) {
                return buildResourceInputSchema(inputSchemaStr, resourceId);
            }
            // 若为新工具类型,根据toolId更新inputSchemaStr
            if (toolId != null && inputSchemaStr != null) {
                JSONArray jsonArray = JSON.parseArray(inputSchemaStr);
                for (int i = 0; i < jsonArray.size(); i++) {
                    ToolInputSchema toolInputSchema = jsonArray.getObject(i, ToolInputSchema.class);
                    if (toolId.equals(toolInputSchema.getToolId())) {
                        inputSchemaStr = toolInputSchema.getInputSchema();
                        break;
                    }
                }
            }
        } else {
            toolEntity = pluginBase.getToolEntityByVersion(resourceId, versionId);
            inputSchemaStr = toolEntity.getInputSchema();
        }

        return buildResourceInputSchema(inputSchemaStr, resourceId);
    }

    /**
     * FEAT-093：解析插件的 DYNAMIC 鉴权（按 resourceId 前缀取插件行；
     * 查库失败返回 null，调用方跳过追加不阻断）。
     */
    private AuthInfo resolveDynamicAuthByResource(String resourceId) {
        try {
            String pluginId = resourceId.split("#")[0];
            com.openjiuwen.studio.agent.manager.entity.plugin.PluginEntity plugin =
                    pluginMapper.selectByPrimaryKey(pluginId, null);
            return Objects.isNull(plugin) ? null : plugin.getAuthInfo();
        } catch (Exception e) {
            log.warn("Failed to resolve plugin auth for dynamic param append, resourceId {}: {}",
                    resourceId, e.getMessage());
            return null;
        }
    }

    private String buildResourceInputSchema(String inputSchemaStr, String resourceId) {
        // 如果inputSchemaStr为空，则抛异常
        if (inputSchemaStr == null || inputSchemaStr.isEmpty()) {
            String detail = String.format(
                    "input_schema is empty for resource [%s]; cannot build resource parameter.",
                    resourceId);
            throw new AgentStudioException(StudioError.TOOL_INPUT_SCHEMA_INVALID, List.of(detail), detail);
        }

        SchemaConfig inputSchema;
        try {
            // input_schema 可能为 tool_id 数组包装格式或损坏 JSON，解析失败统一转成业务异常而非裸 500（issue #1758）
            inputSchema = JSON.parseObject(inputSchemaStr, SchemaConfig.class);
        } catch (Exception e) {
            String detail = String.format(
                    "input_schema is invalid for resource [%s]; cannot build resource parameter.",
                    resourceId);
            log.warn("Failed to parse input_schema for resource {}: {}", resourceId, e.getMessage(), e);
            throw new AgentStudioException(StudioError.TOOL_INPUT_SCHEMA_INVALID, e, detail);
        }
        if (inputSchema == null) {
            String detail = String.format(
                    "input_schema is null for resource [%s]; cannot build resource parameter.",
                    resourceId);
            throw new AgentStudioException(StudioError.TOOL_INPUT_SCHEMA_INVALID, List.of(detail), detail);
        }
        // required/properties 为 JSON Schema 可选节点：缺省（如 {"type":"object"}）时按空集合处理，
        // 避免 new HashSet<>(null) / keySet() NPE（issue #1758）
        Set<String> requiredSet = inputSchema.getRequired() == null
                ? Collections.emptySet()
                : new HashSet<>(inputSchema.getRequired());
        Map<String, SchemaConfig> schemaProperties = inputSchema.getProperties() == null
                ? Collections.emptyMap()
                : inputSchema.getProperties();

        List<ResourceParam> toolParams = new ArrayList<>();
        for (String paramName : schemaProperties.keySet()) {
            SchemaConfig property = schemaProperties.get(paramName);
            // 属性值为 null（如 {"properties":{"a":null}}）：跳过，避免解析时 NPE（issue #1758）
            if (property == null) {
                continue;
            }
            ResourceParam resourceParam = ResourceParam.builder()
                .name(paramName)
                .type(property.getType())
                .description(property.getDescription())
                .defaultValue(parseDefaultValue(property.getDefaultValue(), property.getType()))
                .value(ResourceParam.ValueDTO.builder()
                    // 参数类型默认 literal
                    .type("literal")
                    // 设置为默认值
                    .content(parseDefaultValue(property.getDefaultValue(), property.getType()))
                    .build())
                // 参数可见性默认 true
                .visibility(true)
                .required(requiredSet.contains(paramName))
                .build();
            // 处理Object类型多层嵌套
            if (property.getProperties() != null && "object".equals(property.getType())) {
                resourceParam.setSchema(parseNestedProperties(property.getProperties()));
            }
            // 处理Array类型
            if (property.getItems() != null && "array".equals(property.getType())) {
                Map<String, Object> schema = new HashMap<>();
                schema.put("type", property.getItems().getType());
                // <Array<Object>类型：items 的 object 节点按 JSON Schema 规范 properties 为可选字段，
                // 缺省（如 {"type":"object"}）时 parseNestedProperties 返回空列表，输出空 schema 列表（issue #1758）
                if ("object".equals(property.getItems().getType())) {
                    List<Map<String, Object>> schemaList = parseNestedProperties(property.getItems().getProperties());
                    schema.put("schema", schemaList);
                }
                resourceParam.setSchema(schema);
            }
            toolParams.add(resourceParam);
        }
        // FEAT-093 动态鉴权：auth_keys 头名追加为参数条目（值恒空不落库，
        // 绑定关系由前端参数配置保存进 mapping extends——与 MCP
        // parseMcpInput2ResourceParameter 的追加语义一致）
        IrAdapterService.appendDynamicAuthParamsToResourceParam(
                resolveDynamicAuthByResource(resourceId), toolParams, schemaProperties.keySet());
        return JSON.toJSONString(toolParams);
    }

    /**
     * 解析defaultValue
     * @param defaultValue defaultValue
     * @param type type
     * @return object
     */
    private static Object parseDefaultValue(Object defaultValue, String type) {
        if ("boolean".equals(type)) {
            return Boolean.parseBoolean(String.valueOf(defaultValue));
        }
        return defaultValue == null ? "" : defaultValue;
    }

    /**
     * 解析工具插件InputSchema复杂嵌套逻辑
     * @param properties Map<String, SchemaConfig>
     * @return List<Map<String, Object>>
     */
    public List<Map<String, Object>> parseNestedProperties(Map<String, SchemaConfig> properties) {
        if (properties == null) {
            return new ArrayList<>();
        }
        List<Map<String, Object>> result = new ArrayList<>();
        // properties 为 JSON Schema 可选节点：null 时返回空列表，避免 entrySet() NPE（issue #1758）
        if (properties == null) {
            return result;
        }
        for (Map.Entry<String, SchemaConfig> entry : properties.entrySet()) {
            String paramName = entry.getKey();
            SchemaConfig property = entry.getValue();
            // 属性值为 null（如 "properties":{"a":null}）：跳过，避免解析时 NPE（issue #1758）
            if (property == null) {
                continue;
            }
            Map<String, Object> parsedObject = new HashMap<>();
            parsedObject.put("description", property.getDescription());
            parsedObject.put("name", paramName);
            parsedObject.put("type", property.getType());
            // 处理Object类型
            if (property.getProperties() != null && "object".equals(property.getType())) {
                List<Map<String, Object>> schemaList = parseNestedProperties(property.getProperties());
                parsedObject.put("schema", schemaList);
            }
            // 处理Array类型
            if (property.getItems() != null && "array".equals(property.getType())) {
                Map<String, Object> schema = new HashMap<>();
                schema.put("type", property.getItems().getType());
                // Array<Object>类型：items 的 object 节点按 JSON Schema 规范 properties 为可选字段，
                // 缺省（如 {"type":"object"}）时 parseNestedProperties 返回空列表，输出空 schema 列表（issue #1758）
                if ("object".equals(property.getItems().getType())) {
                    List<Map<String, Object>> schemaList = parseNestedProperties(property.getItems().getProperties());
                    schema.put("schema", schemaList);
                }
                parsedObject.put("schema", schema);
            }
            // value字段
            parsedObject.put("value", ResourceParam.ValueDTO.builder()
                .type("literal")
                .content(parseDefaultValue(property.getDefaultValue(), property.getType()))
                .build());
            result.add(parsedObject);
        }
        return result;
    }

    /**
     * 根据传入的工作流绑定信息关联agent
     *
     * @param projectId projectId
     * @param agentId agentId
     * @param workflowReferences workflowReferences
     * @return List
     */
    @Transactional
    public void createAgentWorkflow(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> workflowReferences) {
        // 静态代码检查G.OTH.02：日志中全角冒号替换为半角冒号，避免日志采集系统解析异常
        log.info("input param: projectId={}, workspaceId={}, agentId={}, versionId={}, workflowReferences.size={}",
            projectId, workspaceId, agentId, versionId, workflowReferences == null ? 0 : workflowReferences.size());

        if (CollectionUtils.isEmpty(workflowReferences)) {
            return;
        }

        // 查询Agent
        Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }
        log.info("find Agent, agentId={}, agentType={}", agentId, agent.getType());

        // 构建工作流版本映射
        Map<String, MappingEntity> versionMap = workflowReferences.stream()
            .collect(Collectors.toMap(
                MappingEntity::getResourceId,
                Function.identity(),
                (existing, replacement) -> existing
            ));

        // 校验工作流数量是否超出限制
        int limit = (AgentType.naValueOf(agent.getType()) == AgentType.CONTROLLER) ? controllerWorkflowLimit : workflowBoundLimit;
        if (workflowReferences.size() > limit) {
            throw new AgentStudioException(StudioError.WORKFLOW_NUMBER_EXCEED_LIMIT);
        }

        List<String> workflowIds = workflowReferences.stream()
            .map(MappingEntity::getResourceId)
            .distinct()
            .collect(Collectors.toList());
        List<WorkflowEntity> workflowEntityList = workflowMapper.selectByWorkflowIds(projectId, workspaceId, workflowIds);

        // 获取共享的工作流
        List<ShareResourceEntity> shareResourceEntities = shareResourceManagerService.queryShareResourceEntityByResourceIdList(workflowIds);
        List<String> shareWorkflowIdList = shareResourceEntities.stream()
            .map(ShareResourceEntity::getResourceId)
            .collect(Collectors.toList());

        Map<String, WorkflowEntity> shareWorkflowEntityMap = new HashMap<>();
        if (CollectionUtils.isNotEmpty(shareWorkflowIdList)) {
            List<WorkflowEntity> shareWorkflowList = workflowMapper.selectByWorkflowIds(projectId, null, workflowIds);
            List<WorkflowEntity> filteredShareWorkflowList = shareWorkflowList.stream()
                .filter(workflow -> !RequestContextUtils.getRequestWorkspaceId().equals(workflow.getWorkspaceId()))
                .toList();
            shareWorkflowEntityMap = filteredShareWorkflowList.stream()
                .collect(Collectors.toMap(WorkflowEntity::getId, Function.identity()));
            workflowEntityList.addAll(filteredShareWorkflowList);
        }

        // 校验工作流是否存在
        List<String> notExistWorkflowIds = workflowIds.stream()
            .filter(id -> workflowEntityList.stream().noneMatch(workflow -> workflow.getId().equals(id)))
            .collect(Collectors.toList());

        if (!notExistWorkflowIds.isEmpty()) {
            log.error("These workflows do not exist: {}", notExistWorkflowIds);
        }

        // 校验工作流绑定数量是否超出限制
        List<MappingEntity> agentWorkflowList = mappingMapper.selectByAppIdAndResourceType(agentId, CommonConstant.WORKFLOW_TYPE);
        if (!agentWorkflowList.isEmpty() && versionId == null) {
            List<String> boundWorkflowIds = agentWorkflowList.stream().map(MappingEntity::getResourceId).toList();

            workflowEntityList.removeIf(workflow -> boundWorkflowIds.contains(workflow.getId()));

            if (workflowEntityList.size() + boundWorkflowIds.size() > workflowBoundLimit) {
                throw new AgentStudioException(StudioError.WORKFLOW_NUMBER_EXCEED_LIMIT);
            }

            // 传入的工作流都是已绑定的，直接返回
            if (workflowEntityList.isEmpty()) {
                return;
            }
        }

        List<MappingEntity> agentWorkflows = new ArrayList<>();
        for (WorkflowEntity workflow : workflowEntityList) {
            MappingEntity originMapping = versionMap.get(workflow.getId());
            MappingEntity workflowMapping = createWorkflowMapping(workflow, originMapping, agent, versionId, shareWorkflowEntityMap);
            agentWorkflows.add(workflowMapping);
        }

        // 发布版本失效的子工作流，关联关系需要创建
        if (!notExistWorkflowIds.isEmpty()) {
            for (String notExistWorkflowId : notExistWorkflowIds) {
                MappingEntity originMapping = versionMap.get(notExistWorkflowId);
                MappingEntity workflowMapping = createWorkflowMapping(new WorkflowEntity(), originMapping, agent, versionId, shareWorkflowEntityMap);
                workflowMapping.setValid(false);
                agentWorkflows.add(workflowMapping);
            }
        }

        log.info("create {} MappingEntities and insert", agentWorkflows.size());

        if (!agentWorkflows.isEmpty()) {
            mappingMapper.insertBatch(agentWorkflows);
        }
    }

    private MappingEntity createWorkflowMapping(WorkflowEntity workflow, MappingEntity originMapping, Agent agent,
        String versionId, Map<String, WorkflowEntity> shareWorkflowEntityMap) {
        MappingEntity workflowMapping = new MappingEntity();
        workflowMapping.setMappingId(UUID.randomUUID().toString());
        workflowMapping.setAppId(agent.getAgentId());
        workflowMapping.setAppType(CommonConstant.AGENT_TYPE);
        workflowMapping.setAppName(agent.getName());
        workflowMapping.setAppVersion(versionId);
        workflowMapping.setAppWorkspaceId(RequestContextUtils.getRequestWorkspaceId());
        workflowMapping.setResourceId(StringUtils.isNotEmpty(workflow.getId()) ? workflow.getId() : originMapping.getResourceId());
        workflowMapping.setResourceType(CommonConstant.WORKFLOW_TYPE);
        String originResourceVersion = originMapping.getResourceVersion();
        // 防御悬空版本引用：原引用版本已被删除时回退跟随最新版本，避免下载不存在的版本DSL导致OBS 404。
        // 同时可自愈存量脏数据（删除版本时未同步回退引用的历史记录）
        if (StringUtils.isNotEmpty(originResourceVersion) && StringUtils.isNotEmpty(workflow.getId())
            && releaseVersionMapper.selectByAppIdAndVersionId(workflow.getId(), originResourceVersion) == null) {
            log.warn("referenced workflow version {} does not exist, fallback to latest, workflowId={}",
                originResourceVersion, workflow.getId());
            originResourceVersion = null;
        }
        workflowMapping.setResourceVersion(StringUtils.isEmpty(originResourceVersion)
            ? workflow.getLastVersionId()
            : originResourceVersion);
        workflowMapping.setResourceName(StringUtils.isEmpty(originMapping.getResourceName())
            ? workflow.getName()
            : originMapping.getResourceName());
        workflowMapping.setResourceWorkspaceId(StringUtils.isNotEmpty(workflow.getWorkspaceId())
            ? workflow.getWorkspaceId()
            : originMapping.getResourceWorkspaceId());
        workflowMapping.setReferenceType(shareWorkflowEntityMap.containsKey(
            StringUtils.isNotEmpty(workflow.getId()) ? workflow.getId() : originMapping.getResourceId())
            ? ReferenceTypeEnum.SHARE.getValue()
            : ReferenceTypeEnum.DIRECT.getValue());
        workflowMapping.setExtendInfo(
            StringUtils.isNotEmpty(workflow.getDslPath()) ? parseWorkflowInput2ResourceParameter(workflow.getDslPath(),
                workflowMapping.getResourceVersion()) : null);
        return workflowMapping;
    }

    /**
     * 解析workflowDSL文件中开始节点node_start输入参数
     * @param workflowDslPath workflowDsl路径
     * @return resourceParameter
     */
    public String parseWorkflowInput2ResourceParameter(String workflowDslPath, String resourceVersion) {
        String workflowDslPathWithVersion = resourceVersion != null
            ? workflowDslPath.replace(".json", "_" + resourceVersion + ".json")
            : workflowDslPath;
        String workflowJson = mgObsService.downloadObsFile(workflowDslPathWithVersion);

        WorkflowVO workflowDetail = JSON.parseObject(workflowJson, WorkflowVO.class);
        List<WorkflowNodeVO> workflowNodes = workflowDetail.getNodes();
        WorkflowNodeVO startNode = WorkflowUtils.getWorkflowNodeID("node_start", workflowNodes);
        List<WorkflowFieldVO> inputs = startNode == null ? null : startNode.getOutputs();

        // 将开始节点参数复制到ResourceParam
        List<ResourceParam> workflowParams = new ArrayList<>();
        if (inputs != null) {
            for (WorkflowFieldVO input : inputs) {
                // 跳过sys参数
                if (input.getName().startsWith(CommonConstant.SYS)) {
                    continue;
                }
                // 如果存在schema字段，表明为Object，Array类型
                if (input.getSchema() != null) {
                    Object schema = parseSchema(input.getSchema(), input.getType());
                    input.setSchema(schema);
                }
                Object defaultValue = parseDefaultValue(input.getValue().getDefault()
                    , input.getType());
                ResourceParam workflowParam = ResourceParam.builder()
                    .defaultValue(defaultValue)
                    .name(input.getName())
                    .type(input.getType())
                    .description(input.getDescription())
                    .schema(input.getSchema())
                    .value(ResourceParam.ValueDTO.builder()
                        // 参数类型默认 literal
                        .type("literal")
                        .content(defaultValue)
                        .build())
                    // 参数可见性默认 true
                    .visibility(true)
                    .required(input.isRequired())
                    .build();
                workflowParams.add(workflowParam);
            }
        }
        return JSON.toJSONString(workflowParams);
    }

    /**
     * 解析开始节点输入参数的schema字段
     * @param schema 输入参数schema字段
     * @param inputType 输入参数的类型（Object\Array)
     * @return Object 如果是Object类型，返回List，如果是Array类型，返回Map
     */
    private static Object parseSchema(Object schema, String inputType) {
        ObjectMapper objectMapper = new ObjectMapper();
        // type为Object或Array时分别处理
        if ("object".equals(inputType)) {
            List<Map<String, Object>> result = new ArrayList<>();
            WorkflowFieldVO[] schemaConfigs = objectMapper.convertValue(schema, WorkflowFieldVO[].class);
            for (WorkflowFieldVO schemaConfig : schemaConfigs) {
                Map<String, Object> parsedObject = new HashMap<>();
                Object defaultValue = parseDefaultValue(schemaConfig.getValue().getDefault()
                    , schemaConfig.getType());
                parsedObject.put("name", schemaConfig.getName());
                parsedObject.put("description", schemaConfig.getDescription());
                parsedObject.put("type", schemaConfig.getType());
                parsedObject.put("value", ResourceParam.ValueDTO.builder()
                    .type("literal")
                    .content(defaultValue)
                    .build());
                // 涉及多层Object类型嵌套
                if (schemaConfig.getSchema() != null) {
                    Object schemaList = parseSchema(schemaConfig.getSchema(),
                        schemaConfig.getType());
                    parsedObject.put("schema", schemaList);
                }
                result.add(parsedObject);
            }
            return result;
        } else {
            WorkflowFieldVO schemaConfig = objectMapper.convertValue(schema, WorkflowFieldVO.class);
            Map<String, Object> parsedObject = new HashMap<>();
            parsedObject.put("type", schemaConfig.getType());
            // Array<Object>
            if ("object".equals(schemaConfig.getType())) {
                Object schemaList = parseSchema(schemaConfig.getSchema(), schemaConfig.getType());
                parsedObject.put("schema", schemaList);
            }
            return parsedObject;
        }
    }

    /**
     * 根据传入的agent绑定信息关联agent
     *
     * @param projectId projectId
     * @param workspaceId workspaceId
     * @param agentId agentId
     * @param agentReferences agentReferences
     */
    @Transactional
    public void createAgentSubController(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> agentReferences) {
        if (CollectionUtils.isEmpty(agentReferences)) {
            return;
        }
        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.MULTI_AGENT_VERSION_NOT_EXIST, agentId, versionId);
        }

        if (agentReferences.size() > controllerSubAgentLimit) {
            throw new AgentStudioException(StudioError.MULTI_AGENT_NUMBER_EXCEED_LIMIT);
        }

        Map<String, MappingEntity> versionMap = new HashMap<>();
        agentReferences.forEach(agentRef -> versionMap.put(agentRef.getResourceId(), agentRef));

        // 校验agent是否存在
        List<String> agentIds = agentReferences.stream().map(MappingEntity::getResourceId).distinct().toList();
        final List<Agent> agents = agentMapper.selectByAgentIds(projectId, AgentType.CONTROLLER.getValue(), agentIds);
        final List<String> existAgentIds = agents.stream().map(Agent::getAgentId).toList();
        List<String> notExistAgentIds = agentIds.stream().filter(id -> !existAgentIds.contains(id)).toList();
        if (!CollectionUtils.isEmpty(notExistAgentIds)) {
            log.error("These agent not exist: {}", notExistAgentIds);
        }

        // 校验agents绑定数量
        final List<MappingEntity> agentSubAgentList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.AGENT_TYPE);
        if (!CollectionUtils.isEmpty(agentSubAgentList) && versionId == null) {
            List<String> boundAgentIds = agentSubAgentList.stream().map(MappingEntity::getResourceId).toList();
            agents.removeIf(item -> boundAgentIds.contains(item.getAgentId()));

            // 传入的agent都是已绑定的，直接返回
            if (CollectionUtils.isEmpty(agents)) {
                return;
            }
            if (agents.size() + boundAgentIds.size() > controllerSubAgentLimit) {
                throw new AgentStudioException(StudioError.MULTI_AGENT_NUMBER_EXCEED_LIMIT);
            }
        }

        // 关联controller和子agent
        List<MappingEntity> agentSubAgent = new ArrayList<>();
        for (Agent item : agents) {
            MappingEntity originMapping = versionMap.get(item.getAgentId());
            MappingEntity agentMapping = new MappingEntity();
            agentMapping.setMappingId(UUID.randomUUID().toString());
            agentMapping.setAppId(agentId);
            agentMapping.setAppType(CommonConstant.AGENT_TYPE);
            agentMapping.setAppName(agent.getName());
            agentMapping.setAppVersion(versionId);
            agentMapping.setResourceId(item.getAgentId());
            agentMapping.setResourceType(CommonConstant.CONTROLLER);
            agentMapping.setResourceVersion(originMapping.getResourceVersion());
            agentMapping.setResourceName(StringUtils.isEmpty(originMapping.getResourceName())
                ? item.getName()
                : originMapping.getResourceName());
            agentMapping.setReferenceType(originMapping.getReferenceType());
            agentMapping.setAppWorkspaceId(originMapping.getAppWorkspaceId());
            agentMapping.setResourceWorkspaceId(originMapping.getResourceWorkspaceId());
            agentSubAgent.add(agentMapping);
        }
        if (!CollectionUtils.isEmpty(agentSubAgent)) {
            mappingMapper.insertBatch(agentSubAgent);
        }
    }

    /**
     * 发布版本时，将 controller 引用的单智能体（resource_type=agent）草稿 mapping 复制为版本 mapping。
     *
     * 背景：controller 保存时（ControllerManagementService.recordRefAgent）把引用的单智能体写入 t_mapping，
     * app_version=null（草稿态），resource_type=agent。发布时需为这些引用创建 app_version=versionId 的版本记录，
     * 否则版本导出（依赖 t_mapping）查不到单智能体，导致导出包丢失、导入后单智能体缺失。
     * 对齐子多智能体的 createAgentSubController，区别仅在校验的 AgentType 与写入的 resource_type。
     *
     * @param projectId      项目ID
     * @param workspaceId    工作空间ID
     * @param agentId        controller（多智能体）ID
     * @param versionId      发布版本ID；null 表示草稿态（仅校验，不写版本记录）
     * @param agentReferences 草稿态单智能体引用 mapping 列表
     */
    public void createAgentSubAgent(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> agentReferences) {
        if (CollectionUtils.isEmpty(agentReferences)) {
            return;
        }
        // 校验 controller 是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.MULTI_AGENT_VERSION_NOT_EXIST, agentId, versionId);
        }

        Map<String, MappingEntity> versionMap = new HashMap<>();
        agentReferences.forEach(agentRef -> versionMap.put(agentRef.getResourceId(), agentRef));

        // 校验引用的单智能体是否存在（仅查 type=agent）
        List<String> agentIds = agentReferences.stream().map(MappingEntity::getResourceId).distinct().toList();
        final List<Agent> agents = agentMapper.selectByAgentIds(projectId, AgentType.AGENT.getValue(), agentIds);
        final List<String> existAgentIds = agents.stream().map(Agent::getAgentId).toList();
        List<String> notExistAgentIds = agentIds.stream().filter(id -> !existAgentIds.contains(id)).toList();
        if (!CollectionUtils.isEmpty(notExistAgentIds)) {
            log.error("These single agent not exist: {}", notExistAgentIds);
        }

        // 草稿态（versionId==null）才做重复绑定与数量校验；版本态直接复制版本记录
        if (versionId == null) {
            final List<MappingEntity> agentSubAgentList = mappingMapper.selectByAppIdAndResourceType(agentId,
                CommonConstant.AGENT_TYPE);
            if (!CollectionUtils.isEmpty(agentSubAgentList)) {
                List<String> boundAgentIds = agentSubAgentList.stream().map(MappingEntity::getResourceId).toList();
                agents.removeIf(item -> boundAgentIds.contains(item.getAgentId()));
                if (CollectionUtils.isEmpty(agents)) {
                    return;
                }
                if (agents.size() + boundAgentIds.size() > controllerSubAgentLimit) {
                    throw new AgentStudioException(StudioError.MULTI_AGENT_NUMBER_EXCEED_LIMIT);
                }
            }
        }

        // 复制版本 mapping：resource_type=agent，app_version=versionId
        List<MappingEntity> agentSubAgent = new ArrayList<>();
        for (Agent item : agents) {
            MappingEntity originMapping = versionMap.get(item.getAgentId());
            MappingEntity agentMapping = new MappingEntity();
            agentMapping.setMappingId(UUID.randomUUID().toString());
            agentMapping.setAppId(agentId);
            agentMapping.setAppType(CommonConstant.AGENT_TYPE);
            agentMapping.setAppName(agent.getName());
            agentMapping.setAppVersion(versionId);
            agentMapping.setResourceId(item.getAgentId());
            agentMapping.setResourceType(CommonConstant.AGENT_TYPE);
            agentMapping.setResourceVersion(originMapping.getResourceVersion());
            agentMapping.setResourceName(StringUtils.isEmpty(originMapping.getResourceName())
                ? item.getName()
                : originMapping.getResourceName());
            agentMapping.setReferenceType(originMapping.getReferenceType());
            agentMapping.setAppWorkspaceId(originMapping.getAppWorkspaceId());
            agentMapping.setResourceWorkspaceId(originMapping.getResourceWorkspaceId());
            agentSubAgent.add(agentMapping);
        }
        if (!CollectionUtils.isEmpty(agentSubAgent)) {
            mappingMapper.insertBatch(agentSubAgent);
        }
    }

    /**
     * 根据传入的Mcp server绑定信息关联agent
     *
     * @param projectId projectId
     * @param agentId agentId
     * @param mcpReferences mcpReferences
     * @return List
     */
    @Transactional
    public List<MappingEntity> createAgentMcp(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> mcpReferences) {
        if (CollectionUtils.isEmpty(mcpReferences)) {
            return new ArrayList<>();
        }
        if (mcpReferences.size() > mcpBoundLimit) {
            throw new AgentStudioException(StudioError.MCP_NUMBER_EXCEED_LIMIT);
        }

        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }

        // 校验Mcp server是否存在
        List<String> mcpIds = mcpReferences.stream().map(MappingEntity::getResourceId).distinct().toList();
        List<McpServiceEntity> mcpServerInfo = serviceDao.listMcpServiceByIdAndTenant(mcpIds, CommonUtil.getTenantId(),
            CommonUtil.getDeptCode(), workspaceId);
        Set<String> ownerMcpIds = mcpServerInfo.stream().map(McpServiceEntity::getId).collect(Collectors.toSet());
        // 查共享给该空间的mcp
        mcpServerInfo.addAll(shareInnerService.getShareMcp(mcpIds, workspaceId));

        final List<String> existMcpIds = mcpServerInfo.stream().map(McpServiceEntity::getId).toList();
        List<String> notExistMcpIds = mcpIds.stream().filter(id -> !existMcpIds.contains(id)).toList();
        if (!CollectionUtils.isEmpty(notExistMcpIds)) {
            log.error("These Mcp servers not exist: {}", notExistMcpIds);
        }

        final List<MappingEntity> agentMcpList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.MCP_TYPE);
        if (!CollectionUtils.isEmpty(agentMcpList) && versionId == null) {
            List<String> boundMcpIds = agentMcpList.stream().map(MappingEntity::getResourceId).toList();
            log.info("These MCP servers have been bound: {}", boundMcpIds);
            mcpServerInfo.removeIf(mcp -> boundMcpIds.contains(mcp.getServerId()));
            if (mcpServerInfo.size() + boundMcpIds.size() > mcpBoundLimit) {
                throw new AgentStudioException(StudioError.MCP_NUMBER_EXCEED_LIMIT);
            }
        }

        // 关联Agent和Mcp servers
        Map<String, MappingEntity> mcpReferencesDict = mcpReferences.stream()
                .collect(Collectors.toMap(
                        MappingEntity::getResourceId,
                        entity -> entity,
                        (oldValue, newValue) -> newValue));
        List<MappingEntity> agentMcpServers = new ArrayList<>();
        for (McpServiceEntity mcpServer : mcpServerInfo) {
            MappingEntity mcpMappings = new MappingEntity();
            mcpMappings.setMappingId(UUID.randomUUID().toString());
            mcpMappings.setAppId(agentId);
            mcpMappings.setAppType(CommonConstant.AGENT_TYPE);
            mcpMappings.setAppName(agent.getName());
            mcpMappings.setAppVersion(versionId);
            mcpMappings.setResourceId(mcpServer.getId());
            mcpMappings.setResourceType(CommonConstant.MCP_TYPE);
            mcpMappings.setResourceName(mcpServer.getName());
            mcpMappings.setResourceDesc(mcpServer.getDescription());
            mcpMappings.setReferenceType(ownerMcpIds.contains(mcpServer.getId())
                    ? ReferenceTypeEnum.DIRECT.getValue() : ReferenceTypeEnum.SHARE.getValue());
            mcpMappings.setResourceChooseTools(mcpReferencesDict.get(mcpServer.getId()).getResourceChooseTools());
            mcpMappings.setExtendInfo(mcpBase.parseMcpInput2ResourceParameter(mcpServer));
            agentMcpServers.add(mcpMappings);
        }

        if (!CollectionUtils.isEmpty(agentMcpServers)) {
            mappingMapper.insertBatch(agentMcpServers);
        }
        return mcpReferences;
    }

    /**
     * 根据传入的Mcp server绑定信息更新关联agent
     *
     * @param projectId projectId
     * @param agentId agentId
     * @param mcpReferences mcpReferences
     * @return List
     */
    @Transactional
    public List<MappingEntity> updateAgentMcp(String projectId, String workspaceId, String agentId, String versionId,
                                              List<MappingEntity> mcpReferences) {
        if (CollectionUtils.isEmpty(mcpReferences)) {
            return new ArrayList<>();
        }

        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }

        final List<MappingEntity> agentMcpList = mappingMapper.selectByAppIdAndResourceType(agentId,
                CommonConstant.MCP_TYPE);
        List<String> boundMcpIds = agentMcpList.stream().map(MappingEntity::getResourceId).toList();

        // 关联Agent和Mcp servers
        List<MappingEntity> agentMcpServers = new ArrayList<>();
        for (MappingEntity mcpReference : mcpReferences) {
            if (!boundMcpIds.contains(mcpReference.getResourceId())) {
                log.warn("This Mcp server not bound on agent, resourceId:{}, agentId:{}",
                        mcpReference.getResourceId(), agentId);
                continue;
            }
            MappingEntity mcpMappings = new MappingEntity();
            mcpMappings.setAppId(agentId);
            mcpMappings.setAppVersion(versionId);
            mcpMappings.setResourceId(mcpReference.getResourceId());
            mcpMappings.setResourceType(CommonConstant.MCP_TYPE);
            mcpMappings.setResourceChooseTools(mcpReference.getResourceChooseTools());
            agentMcpServers.add(mcpMappings);
        }

        // 更新mcp选择的工具
        if (!CollectionUtils.isEmpty(agentMcpServers)) {
            mappingMapper.updateMcpServerBatch(agentMcpServers);
        }
        return mcpReferences;
    }

    /**
     * 删除agent和资源绑定关系
     *
     * @param agentId agentId
     * @param resourceIds resourceIds
     */
    @Transactional
    public void deleteAgentResourceMapping(String agentId, List<String> resourceIds) {
        if (CollectionUtils.isEmpty(resourceIds)) {
            return;
        }

        // 解绑资源
        mappingMapper.deleteBatch(agentId, resourceIds);
    }

    /**
     * agent和tool绑定关系批量处理，根据入参判断绑定或解绑
     *
     * @param projectId 项目id
     * @param agentId agent id
     * @param tools 需要处理的tool列表
     */
    @Transactional
    public void handleAgentTool(String projectId, String workspaceId, String agentId, List<MappingEntity> tools) {
        List<MappingEntity> hasBoundToolList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.TOOL_TYPE);
        List<String> hasBoundToolIdList = hasBoundToolList.stream().map(MappingEntity::getResourceId).toList();

        // 入参tools为null时，默认不处理，直接返回
        if (tools == null) {
            return;
        }

        // 已绑定tool为空时，直接绑定入参tools
        if (hasBoundToolList.isEmpty()) {
            log.info("The create bound tool mappings: {}", tools);
            createAgentTool(projectId, workspaceId, agentId, null, tools);
            return;
        }

        // 入参tools为空时，直接解绑
        if (tools.isEmpty()) {
            log.info("The delete bound tool mappings: {}", hasBoundToolList);
            deleteAgentResourceMapping(agentId, hasBoundToolIdList);
            return;
        }

        // 排查已绑定的toolIds和入参toolIds中的差集，即为需要解绑列表
        List<String> toolIds = tools.stream().map(MappingEntity::getResourceId).toList();
        List<String> deleteMappingList = new ArrayList<>();
        // 检查是否存在版本更新
        // 传入的tool id与version
        Map<String, String> toolVersionMap = tools.stream()
            .filter(tool -> tool.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion,
                (existingValue, newValue) -> existingValue));
        // 已绑定tool id和version
        Map<String, String> hasBoundToolIdVersionMap = hasBoundToolList.stream()
            .filter(tool -> tool.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion,
                (existingValue, newValue) -> existingValue));
        for (String toolId : hasBoundToolIdList) {
            String toolVersion = toolVersionMap.get(toolId);
            String boundVersion = hasBoundToolIdVersionMap.get(toolId);
            if (!toolIds.contains(toolId) ||
                (toolVersion != null && boundVersion != null
                    && !toolVersion.equals(boundVersion))) {
                deleteMappingList.add(toolId);
            }
        }
        log.info("The delete bound tool mappings: {}", deleteMappingList);
        deleteAgentResourceMapping(agentId, deleteMappingList);
        // 更新 hasBoundToolIdList，移除已删除的工具
        hasBoundToolIdList = hasBoundToolIdList.stream()
            .filter(toolId -> !deleteMappingList.contains(toolId))
            .collect(Collectors.toList());
        // 入参tools排查已绑定的tool，即为需要绑定列表
        List<MappingEntity> createMappingList = new ArrayList<>();
        List<MappingEntity> modifyMappingList = new ArrayList<>();
        for (MappingEntity toolReference : tools) {
            if (!hasBoundToolIdList.contains(toolReference.getResourceId())) {
                createMappingList.add(toolReference);
            } else {
                toolReference.setAppWorkspaceId(workspaceId);
                modifyMappingList.add(toolReference);
            }
        }
        log.info("The create bound tool mappings: {}", createMappingList);
        createAgentTool(projectId, workspaceId, agentId, null, createMappingList);
        log.info("The modify bound tool mappings: {}", modifyMappingList);
        // 修改Tool入参
        if (!modifyMappingList.isEmpty()) {
            for (MappingEntity mappingEntity : modifyMappingList) {
                mappingMapper.updateResourceParameterByAppIDAndResourceId(mappingEntity);
                log.info("update resource parameter, {}", mappingEntity);
            }
        }
    }

    @Transactional
    public void handleAgentMemoryRepo(String projectId, String workspaceId, String agentId, String memoryRepoId, String agentType) {
        // 如果memoryRepoId为空，直接解绑
        if (StringUtils.isEmpty(memoryRepoId)) {
            deleteAgentResourceMapping(agentId, List.of(memoryRepoId));
            return;
        }
        List<MappingEntity> mappings = mappingMapper.selectByAppIdAndResourceType(agentId, ResourceTypeEnum.MEMORY.toString());
        if (!mappings.isEmpty()) {
            deleteAgentResourceMapping(agentId, List.of(mappings.get(0).getResourceId()));
        }
        createAgentMemory(projectId, workspaceId, agentId, null, memoryRepoId, agentType);
    }

    private void createAgentMemory(String projectId, String workspaceId, String agentId, String versionId, String memoryRepoId, String agentType) {
        // 校验agent是否存在
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }

        MemoryRepoEntity memoryRepoEntity = memoryRepoMapper.selectById(memoryRepoId);
        if (Objects.isNull(memoryRepoEntity)) {
            throw new AgentStudioException(StudioError.MEMORY_REPO_NOT_EXIST);
        }

        // 关联agent和knowledgeRepos
        MappingEntity agentMemoryMapping = new MappingEntity();
        agentMemoryMapping.setMappingId(UUID.randomUUID().toString());
        agentMemoryMapping.setAppId(agentId);
        agentMemoryMapping.setAppType(agentType);
        agentMemoryMapping.setAppName(agent.getName());
        agentMemoryMapping.setAppVersion(versionId);
        agentMemoryMapping.setResourceId(memoryRepoId);
        agentMemoryMapping.setResourceType(CommonConstant.MEMORY);
        agentMemoryMapping.setResourceName(memoryRepoEntity.getName());
        mappingMapper.insertBatch(List.of(agentMemoryMapping));
    }

    /**
     * agent和knowledgeRepo绑定关系批量处理，根据入参判断绑定或解绑
     *
     * @param agentId agent id
     * @param knowledgeRepos 待处理的知识库列表
     */
    @Transactional
    public void handleAgentKnowledgeRepo(String projectId, String workspaceId, String agentId,
        List<MappingEntity> knowledgeRepos) {
        // 入参knowledge为null时，默认不处理，直接返回
        if (knowledgeRepos == null) {
            return;
        }

        // 查询所有已经绑定的知识库
        List<MappingEntity> boundKnowledgeMappings = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.REPO_TYPE);
        List<String> boundKnowledgeRepoIds = boundKnowledgeMappings.stream().map(MappingEntity::getResourceId).toList();

        // 已绑定knowledge为空时，直接绑定入参knowledge
        if (boundKnowledgeMappings.isEmpty()) {
            log.info("The create bound repo mappings: {}", knowledgeRepos);
            createAgentKnowledge(projectId, workspaceId, agentId, null, knowledgeRepos);
            return;
        }

        // 入参knowledge为空时，直接解绑
        if (knowledgeRepos.isEmpty()) {
            log.info("The delete bound repo mappings: {}", boundKnowledgeMappings);
            deleteAgentResourceMapping(agentId, boundKnowledgeRepoIds);
            return;
        }

        // 排查已绑定的knowledge和入参knowledge中的差集，即为需要解绑列表
        List<String> knowledgeRepoIds = knowledgeRepos.stream().map(MappingEntity::getResourceId).toList();
        List<String> deleteMappingList = new ArrayList<>();
        for (String toolId : boundKnowledgeRepoIds) {
            if (!knowledgeRepoIds.contains(toolId)) {
                deleteMappingList.add(toolId);
            }
        }
        log.info("The delete bound repo mappings: {}", deleteMappingList);
        deleteAgentResourceMapping(agentId, deleteMappingList);

        // 入参knowledge排除已绑定列表，即为需要绑定的列表
        List<MappingEntity> createMappingList = new ArrayList<>();
        for (MappingEntity knowledgeReference : knowledgeRepos) {
            if (!boundKnowledgeRepoIds.contains(knowledgeReference.getResourceId())) {
                createMappingList.add(knowledgeReference);
            }
        }
        log.info("The create bound repo mappings: {}", createMappingList);
        createAgentKnowledge(projectId, workspaceId, agentId, null, createMappingList);
    }

    /**
     * 判断映射记录引用的工作流版本是否悬空：版本号非空且该版本已不存在（被删除）。
     * 版本号为空表示跟随最新版本，不视为悬空。
     *
     * @param mapping 映射记录
     * @return true表示引用的版本已被删除
     */
    private boolean isDanglingWorkflowVersion(MappingEntity mapping) {
        String resourceVersion = mapping.getResourceVersion();
        return StringUtils.isNotEmpty(resourceVersion)
            && releaseVersionMapper.selectByAppIdAndVersionId(mapping.getResourceId(), resourceVersion) == null;
    }

    /**
     * 自愈agent绑定工作流的悬空版本引用（引用的版本已被删除，历史删除操作未同步回退引用）。
     * 回退目标优先取该工作流的最新现存版本（last_version_id），无任何版本时才置null（跟随最新）：
     * 回退到具体版本号可保持"锁定具体版本"语义（与正常绑定的行为一致），工作流后续发布新版本时
     * 前端可正常提示升级（前端铃铛条件已兼容resource_version为null的跟随最新状态）。
     * 1）已绑定记录：CAS回退resource_version，随保存操作渐进式修复存量脏数据；
     * 2）入参记录：内存同步规整。modify路径的updateResourceParameterByAppIDAndResourceId会无条件回写
     *    resource_version，若沿用前端传入的悬空版本号，会把刚愈合的数据重新写回脏值。
     * 仅处理当前agent绑定的工作流（非全表批量扫描）。CAS回退按resource_id+原版本号匹配，
     * 会一并修复其他agent引用同一悬空版本的草稿行（它们指向同样已删除的版本，回退目标一致，
     * 属同一修复动作，加速脏数据收敛）；app_version非null的版本快照行不受影响（不可变历史）。
     * 版本存在时跳过，正常路径零行为变化，可重复执行。
     *
     * @param projectId 项目ID
     * @param workspaceId 工作空间ID
     * @param agentId agent id
     * @param boundWorkflowMappings 当前agent已绑定的工作流映射（app_version为null的草稿引用）
     * @param workflows 本次请求传入的工作流映射
     */
    private void healDanglingWorkflowVersionReferences(String projectId, String workspaceId, String agentId,
        List<MappingEntity> boundWorkflowMappings, List<MappingEntity> workflows) {
        // 收集悬空引用：已绑定记录与入参记录统一处理，共享一次工作流最新版本查询
        List<MappingEntity> danglingBoundMappings = boundWorkflowMappings.stream()
            .filter(this::isDanglingWorkflowVersion).toList();
        List<MappingEntity> danglingIncomingMappings = workflows.stream()
            .filter(this::isDanglingWorkflowVersion).toList();
        if (danglingBoundMappings.isEmpty() && danglingIncomingMappings.isEmpty()) {
            return;
        }
        // 查询悬空引用对应工作流的最新现存版本号，作为回退目标（版本全删时为null，跟随最新）。
        // 悬空引用可能指向跨空间共享的工作流，workspaceId传null跳过空间过滤（与共享资源查询的
        // 既有模式一致，见createAgentWorkflow/ShareResourceManagerService），避免共享工作流查不到而误退化为null
        Set<String> danglingResourceIds = new HashSet<>();
        danglingBoundMappings.forEach(mapping -> danglingResourceIds.add(mapping.getResourceId()));
        danglingIncomingMappings.forEach(mapping -> danglingResourceIds.add(mapping.getResourceId()));
        Map<String, String> lastVersionMap = workflowMapper
            .selectByWorkflowIds(projectId, null, new ArrayList<>(danglingResourceIds)).stream()
            .filter(workflow -> workflow.getLastVersionId() != null)
            .collect(Collectors.toMap(WorkflowEntity::getId, WorkflowEntity::getLastVersionId, (a, b) -> a));
        for (MappingEntity mapping : danglingBoundMappings) {
            String fallbackVersion = lastVersionMap.get(mapping.getResourceId());
            log.warn("heal dangling workflow version reference: resource {} version {} does not exist, "
                + "fallback to {}, agentId={}", mapping.getResourceId(), mapping.getResourceVersion(),
                fallbackVersion == null ? "latest" : fallbackVersion, agentId);
            mappingMapper.updateResourceVersionIfMatch(mapping.getResourceId(), mapping.getResourceVersion(),
                fallbackVersion);
            // 同步修正内存对象，保证后续版本比较逻辑基于愈合后的数据
            mapping.setResourceVersion(fallbackVersion);
        }
        for (MappingEntity mapping : danglingIncomingMappings) {
            String fallbackVersion = lastVersionMap.get(mapping.getResourceId());
            log.warn("normalize dangling workflow version in request: resource {} version {} does not exist, "
                + "fallback to {}, agentId={}", mapping.getResourceId(), mapping.getResourceVersion(),
                fallbackVersion == null ? "latest" : fallbackVersion, agentId);
            mapping.setResourceVersion(fallbackVersion);
        }
    }

    /**
     * agent和workflow绑定关系批量处理，根据入参判断绑定或解绑
     *
     * @param agentId agent id
     * @param workflows 知识库列表
     */
    @Transactional
    public void handleAgentWorkflow(String projectId, String workspaceId, String agentId,
        List<MappingEntity> workflows) {
        // 入参workflows为null时，默认不处理，直接返回
        if (workflows == null) {
            return;
        }

        // 查询所有已经绑定的工作流
        List<MappingEntity> boundWorkflowMappings = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.WORKFLOW_TYPE);
        // 自愈存量悬空版本引用，并同步规整入参，避免modify路径把悬空版本号重新写回
        healDanglingWorkflowVersionReferences(projectId, workspaceId, agentId, boundWorkflowMappings, workflows);
        List<String> boundWorkflowIds = boundWorkflowMappings.stream().map(MappingEntity::getResourceId).toList();

        // 已绑定工作流为空时，直接绑定入参workflows
        if (boundWorkflowMappings.isEmpty()) {
            log.info("The create bound workflow mappings: {}", workflows);
            createAgentWorkflow(projectId, workspaceId, agentId, null, workflows);
            return;
        }

        // 入参workflows为空时，直接解绑
        if (workflows.isEmpty()) {
            log.info("The delete bound workflow mappings: {}", boundWorkflowMappings);
            deleteAgentResourceMapping(agentId, boundWorkflowIds);
            return;
        }

        // 排查已绑定的工作流和入参工作流中的差集，即为需要解绑列表
        List<String> workflowIds = workflows.stream().map(MappingEntity::getResourceId).toList();
        List<String> deleteMappingList = new ArrayList<>();
        // 判断是否更新版本，如更新，则删去老版本，绑定新版本
        // 传入的workflow id和version
        Map<String, String> workflowVersionMap = workflows.stream()
            .filter(tool -> tool.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion));
        // 已绑定workflow id和version
        Map<String, String> hasBoundWorkflowIdVersionMap = boundWorkflowMappings.stream()
            .filter(workflow -> workflow.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion));
        for (String workflowId : boundWorkflowIds) {
            String workflowVersion = workflowVersionMap.get(workflowId);
            String boundVersion = hasBoundWorkflowIdVersionMap.get(workflowId);
            if (!workflowIds.contains(workflowId) ||
                (workflowVersion != null && boundVersion != null
                    && !workflowVersion.equals(boundVersion))) {
                deleteMappingList.add(workflowId);
            }
        }
        log.info("The delete bound workflow mappings: {}", deleteMappingList);
        deleteAgentResourceMapping(agentId, deleteMappingList);
        // 更新 hasBoundToolIdList，移除已删除的工具
        boundWorkflowIds = boundWorkflowIds.stream()
            .filter(workflowId -> !deleteMappingList.contains(workflowId))
            .collect(Collectors.toList());
        // 入参工作流排除已绑定列表，即为需要绑定的列表
        List<MappingEntity> createMappingList = new ArrayList<>();
        List<MappingEntity> modifyMappingList = new ArrayList<>();
        for (MappingEntity mappingEntity : workflows) {
            if (!boundWorkflowIds.contains(mappingEntity.getResourceId())) {
                createMappingList.add(mappingEntity);
            } else {
                modifyMappingList.add(mappingEntity);
            }
        }
        log.info("The create bound workflow mappings: {}", createMappingList);
        createAgentWorkflow(projectId, workspaceId, agentId, null, createMappingList);
        log.info("The modify bound workflow mappings: {}", modifyMappingList);
        // 修改Workflow入参
        if (!modifyMappingList.isEmpty()) {
            for (MappingEntity mappingEntity : modifyMappingList) {
                mappingMapper.updateResourceParameterByAppIDAndResourceId(mappingEntity);
                log.info("update resource parameter, {}", mappingEntity);
            }
        }
    }

    /**
     * agent和Mcp server绑定关系批量处理，根据入参判断绑定或解绑
     *
     * @param agentId agent id
     * @param mcpServers mcpServer列表
     */
    @Transactional
    public void handleAgentMcp(String projectId, String workspaceId, String agentId, List<MappingEntity> mcpServers) {
        // 入参mcpServers为null时，默认不处理，直接返回
        if (mcpServers == null) {
            return;
        }

        // 查询所有已经绑定的Mcp server
        List<MappingEntity> boundMcpMappings = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.MCP_TYPE);
        List<String> boundMcpIds = boundMcpMappings.stream().map(MappingEntity::getResourceId).toList();

        // 已绑定Mcp server为空时，直接绑定入参mcpServers
        if (boundMcpMappings.isEmpty()) {
            log.info("The create bound Mcp server mappings: {}", mcpServers);
            createAgentMcp(projectId, workspaceId, agentId, null, mcpServers);
            return;
        }

        // 入参mcpServers为空时，直接解绑
        if (mcpServers.isEmpty()) {
            log.info("The delete bound Mcp server mappings: {}", boundMcpMappings);
            deleteAgentResourceMapping(agentId, boundMcpIds);
            return;
        }

        // 排查已绑定的Mcp server和入参mcpServers中的差集，即为需要解绑列表
        List<String> mcpServerIds = mcpServers.stream().map(MappingEntity::getResourceId).toList();
        List<String> deleteMappingList = new ArrayList<>();
        for (String boundMcpId : boundMcpIds) {
            if (!mcpServerIds.contains(boundMcpId)) {
                deleteMappingList.add(boundMcpId);
            }
        }
        log.info("The delete bound Mcp server mappings: {}", deleteMappingList);
        deleteAgentResourceMapping(agentId, deleteMappingList);

        // boundMcpIds排除已删除的mcp，再对剩下的mcp分类
        boundMcpIds = boundMcpIds.stream()
                .filter(mcpId -> !deleteMappingList.contains(mcpId))
                .collect(Collectors.toList());

        // 入参mcpServers排除已绑定列表，即为需要绑定的列表
        List<MappingEntity> createMappingList = new ArrayList<>();
        List<MappingEntity> modifyMappingList = new ArrayList<>();

        for (MappingEntity mappingEntity : mcpServers) {
            if (!boundMcpIds.contains(mappingEntity.getResourceId())) {
                createMappingList.add(mappingEntity);
            } else {
                modifyMappingList.add(mappingEntity);
            }
        }
        log.info("The create bound Mcp server mappings: {}", createMappingList);
        createAgentMcp(projectId, workspaceId, agentId, null, createMappingList);
        log.info("The update bound Mcp server mappings: {}", modifyMappingList);
        updateAgentMcp(projectId, workspaceId, agentId, null, modifyMappingList);

        // 修改mcp入参
        if (!modifyMappingList.isEmpty()) {
            for (MappingEntity mappingEntity : modifyMappingList) {
                mappingMapper.updateResourceParameterByAppIDAndResourceId(mappingEntity);
                log.info("update mcp resource parameter, {}", mappingEntity);
            }
        }
    }

    /**
     * 查询agent绑定的插件列表
     *
     * @param projectId projectId
     * @param agentId agentId
     * @return List
     */
    public List<ToolReference> listAgentTools(String projectId, String workspaceId, String agentId, Integer offset,
        Integer limit) {
        PageHelper.offsetPage(offset, limit);
        List<MappingEntity> agentTools = mappingMapper.selectByAppIdAndResourceType(agentId, CommonConstant.TOOL_TYPE);
        PageInfo<MappingEntity> pageInfo = new PageInfo<>(agentTools);
        if (pageInfo.getTotal() == 0) {
            return new ArrayList<>();
        }
        // 获取插件的输入详情
        Map<String, String> resourceParameters = new HashMap<>();
        for (MappingEntity agentTool : agentTools) {
            String pluginId = agentTool.getResourceId();
            String resourceParameter = agentTool.getExtendInfo();
            resourceParameters.put(pluginId, resourceParameter);
        }
        List<String> pluginIds = agentTools.stream().map(MappingEntity::getResourceId).toList();
        List<ToolReference> toolReferences = pluginService.getToolReferences(projectId, workspaceId, pluginIds);
        for (ToolReference toolReference : toolReferences) {
            String pluginId = toolReference.getToolId();
            if (resourceParameters.containsKey(pluginId)) {
                // FEAT-093：缺动态鉴权头条目的存量快照展示层补齐（绑定保存后落库）
                toolReference.setToolParameter(
                        mergeDynamicAuthParamsForDisplay(pluginId, resourceParameters.get(pluginId)));
            }
        }
        return toolReferences;
    }

    /**
     * FEAT-093：详情回显合并——智能体插件参数快照（tool_parameter）缺动态
     * 鉴权头条目时展示层补齐（存量映射在快照生成时无追加；绑定保存后落库，
     * 纯展示合并不写回 DB）。解析失败原样返回。
     */
    private String mergeDynamicAuthParamsForDisplay(String resourceId, String toolParameter) {
        if (StringUtils.isBlank(toolParameter)) {
            return toolParameter;
        }
        AuthInfo authInfo = resolveDynamicAuthByResource(resourceId);
        if (Objects.isNull(authInfo) || Objects.isNull(authInfo.getScope())
                || !AuthInfo.ScopeEnum.DYNAMIC.equals(authInfo.getScope())
                || CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            return toolParameter;
        }
        try {
            List<ResourceParam> params = JSON.parseArray(toolParameter, ResourceParam.class);
            if (Objects.isNull(params)) {
                return toolParameter;
            }
            Set<String> existingNames = new HashSet<>();
            for (ResourceParam param : params) {
                if (Objects.nonNull(param) && StringUtils.isNotBlank(param.getName())) {
                    existingNames.add(param.getName());
                }
            }
            IrAdapterService.appendDynamicAuthParamsToResourceParam(authInfo, params, existingNames);
            return JSON.toJSONString(params);
        } catch (Exception e) {
            log.warn("Failed to merge dynamic auth params for display, resourceId {}: {}",
                    resourceId, e.getMessage());
            return toolParameter;
        }
    }

    /**
     * 查询agent绑定的知识库列表
     *
     * @param projectId projectId
     * @param agentId agentId
     * @return List
     */
    public KnowledgeRepoListRsp listAgentKnowledge(String projectId, String workspaceId, String agentId, Integer offset,
        Integer limit) {
        PageHelper.offsetPage(offset, limit);
        final List<MappingEntity> agentKnowledgeList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.REPO_TYPE);
        PageInfo<MappingEntity> pageInfo = new PageInfo<>(agentKnowledgeList);

        KnowledgeRepoListRsp knowledgeRepoListRsp = new KnowledgeRepoListRsp();
        knowledgeRepoListRsp.setTotalCount(pageInfo.getTotal());
        knowledgeRepoListRsp.setKnowledgeRepoEntityList(knowledgeRepoListRsp.getTotalCount() == 0
            ? new ArrayList<>()
            : getExistKnowledgeRepos(projectId, workspaceId,
                agentKnowledgeList.stream().map(MappingEntity::getResourceId).toList()));
        return knowledgeRepoListRsp;
    }

    /**
     * 查询agent绑定的工作流列表
     *
     * @param projectId projectId
     * @param agentId agentId
     * @return List
     */
    public List<WorkflowEntity> listAgentWorkflows(String projectId, String workspaceId, String agentId) {
        List<MappingEntity> agentWorkflowList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.WORKFLOW_TYPE);
        List<String> workflowIds = agentWorkflowList.stream().map(MappingEntity::getResourceId).distinct().toList();

        List<WorkflowEntity> workflowEntityListInCurrentWorkspace = workflowMapper.selectByWorkflowIds(projectId,
            workspaceId, workflowIds);

        // 获取ID列表，对于未查询到的工作流，需要二次查询删除的历史资源表
        Set<String> existIds = workflowEntityListInCurrentWorkspace.stream()
            .map(WorkflowEntity::getId)
            .collect(Collectors.toSet());

        // 对于已删除的工作流，需要查询历史资源表
        List<String> deleteWorkflowIds = agentWorkflowList.stream()
            .filter(mapping -> !mapping.isValid() && !existIds.contains(mapping.getResourceId()))
            .map(MappingEntity::getResourceId)
            .distinct()
            .toList();
        if (ObjectUtils.isNotEmpty(deleteWorkflowIds)) {
            List<WorkflowEntity> historyWorkflows = historyWorkflowMapper.selectByWorkflowIds(projectId, workspaceId,
                deleteWorkflowIds);
            workflowEntityListInCurrentWorkspace.addAll(historyWorkflows);
        }

        ArrayList<WorkflowEntity> agenetWorkflowEntityList = new ArrayList<>(workflowEntityListInCurrentWorkspace);

        List<String> shareResourceIdList = agentWorkflowList.stream()
            .filter(mapping -> ReferenceTypeEnum.SHARE.getValue().equals(mapping.getReferenceType()))
            .map(MappingEntity::getResourceId)
            .distinct()
            .toList();

        if (CollectionUtils.isEmpty(shareResourceIdList)) {
            return agenetWorkflowEntityList;
        }

        List<WorkflowEntity> shareWorkflowEntityList = workflowMapper.selectByWorkflowIds(projectId, null,
            shareResourceIdList);

        agenetWorkflowEntityList.addAll(shareWorkflowEntityList);

        return agenetWorkflowEntityList;
    }

    /**
     * 查询agent绑定的指定版本的工作流列表
     *
     * @param projectId 项目id
     * @param workspaceId 工作空间id
     * @return 查询工作流列表
     */
    public List<WorkflowEntity> listAgentWorkflowVersions(String projectId, String workspaceId, Map<String, MappingEntity> agentWorkflowMap) {

        List<String> workflowIds = agentWorkflowMap.keySet().stream().toList();
        List<WorkflowEntity> workflowEntities = workflowMapper.selectByWorkflowIds(projectId, workspaceId, workflowIds);
        workflowEntities.forEach(workflowEntity -> {
            if (ObjectUtils.isNotEmpty(agentWorkflowMap.get(workflowEntity.getId()))) {
                // 替换指定版本IrPath
                ReleaseVersion workflowReleaseVersion = releaseVersionMapper.selectByAppIdAndVersionId(
                    workflowEntity.getId(), agentWorkflowMap.get(workflowEntity.getId()).getResourceVersion());
                if (workflowReleaseVersion != null) {
                    workflowEntity.setIrPath(workflowReleaseVersion.getIrPath());
                }

            }
        });
        return workflowEntities;
    }

    /**
     * 查询agent绑定的Mcp server列表
     *
     * @param agentId agentId
     * @return List
     */
    public List<McpServerReference> listAgentMcpServers(String agentId) {
        final List<MappingEntity> agentMcpList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.MCP_TYPE);
        List<McpServerReference> mcpReferences = new ArrayList<>();
        for (MappingEntity agentMcp : agentMcpList) {
            McpServerReference mcpServerReference = new McpServerReference();
            mcpServerReference.setMcpServerId(agentMcp.getResourceId());
            mcpServerReference.setMcpServerName(agentMcp.getResourceName());
            String icon = defaultMcpIcon;
            int toolNum = 0;
            if (agentMcp.isValid()) {
                McpServiceEntity mcpService = this.serviceDao.selectById(agentMcp.getResourceId(),
                    CommonUtil.getTenantId(), CommonUtil.getDeptCode(), RequestContextUtils.getRequestWorkspaceId());
                icon = null == mcpService ? icon : mcpService.getIcon();
                if (mcpService != null && mcpService.getTools() != null) {
                    List<McpServiceToolEntity> tools =
                            McpJsonUtils.parseToolFromString(mcpService.getTools(), mcpService.getName());
                    toolNum = tools.size();
                }
            }
            mcpServerReference.setToolsNum(toolNum);
            mcpServerReference.setMcpServerIcon(icon);
            mcpServerReference.setDesc(agentMcp.getResourceDesc());
            mcpServerReference.setValid(agentMcp.isValid());
            // 填充旧版mcp的请求头到关系映射表中
            mcpBase.fillExtendInfoOfMcpWhenRetrieveAgent(agentMcp);
            mcpServerReference.setMcpParameter(agentMcp.getExtendInfo());
            List<String> mcpChooseTools = JsonUtils.json2Obj(agentMcp.getResourceChooseTools(),
                    new com.fasterxml.jackson.core.type.TypeReference<List<String>>() {});
            mcpServerReference.setMcpChooseTools(mcpChooseTools);
            mcpReferences.add(mcpServerReference);
        }
        return mcpReferences;
    }

    /**
     * 从待绑定的知识库id中，查询真实存在的知识库列表
     *
     * @param projectId projectId
     * @param needBoundRepoIds 待绑定的知识库id列表
     * @return 真实存在的知识库列表
     */
    public List<KnowledgeRepoEntity> getExistKnowledgeRepos(String projectId, String workspaceId,
        List<String> needBoundRepoIds) {
        // 非CUSTOM类型的知识库，从数据库中查询判断
        ListKnowledgeBasesQo knowledgeBaseQo = new ListKnowledgeBasesQo();
        knowledgeBaseQo.setKnowledgeBaseIds(needBoundRepoIds);
        knowledgeBaseQo.setWorkspaceId(workspaceId);
        List<KnowledgeBaseListItem> items = knowledgeBaseService.listKnowledgeBaseByShareScope(projectId,
            knowledgeBaseQo).getItems();
        List<KnowledgeRepoEntity> knowledgeRepoEntities = new ArrayList<>();
        if (!CollectionUtils.isEmpty(items)) {
            items.forEach(item -> {
                KnowledgeRepoEntity knowledgeRepoEntity = new KnowledgeRepoEntity();
                knowledgeRepoEntity.setKnowledgeRepoId(item.getKnowledgeBaseId());
                knowledgeRepoEntity.setIcon(item.getIcon());
                knowledgeRepoEntity.setDesc(item.getDescription());
                knowledgeRepoEntity.setCreator(item.getCreatedUserName());
                knowledgeRepoEntity.setCreatorId(item.getCreatedUserId());
                knowledgeRepoEntity.setStatus(item.getStatus().toString());
                knowledgeRepoEntity.setDisplayName(item.getName());
                knowledgeRepoEntity.setProjectId(projectId);
                knowledgeRepoEntity.setConnectionId(item.getKnowledgeBaseConnectionId());
                knowledgeRepoEntities.add(knowledgeRepoEntity);
            });
        }
        return knowledgeRepoEntities;
    }

    @Override
    public ResourceMappingList listResourcesRelations(String projectId,
        ListResourcesRelationsQo listResourcesRelationsQo) {
        // 校验资源是否存在，防止横向越权
        resourceService.validResourceExist(listResourcesRelationsQo.getResourceIds(),
            listResourcesRelationsQo.getResourceType(), projectId, listResourcesRelationsQo.getWorkspaceId());

        PageHelper.offsetPage(listResourcesRelationsQo.getOffset(), listResourcesRelationsQo.getLimit());
        List<ResourceMapping> mappings = mappingMapper.getByIds(listResourcesRelationsQo.getResourceIds());
        PageInfo<ResourceMapping> pageInfo = new PageInfo<>(mappings);

        return new ResourceMappingList().setResourceList(mappings).setCount(pageInfo.getTotal());
    }

    @Override
    public ResourceDependencyResponseBody listDependency(String projectId, String resourceId,
        ListDependencyQo listDependencyQo) {
        if (StringUtils.isEmpty(listDependencyQo.getVersionId())) {
            listDependencyQo.setVersionId(Constants.LATEST_PUBLISH_VERSION);
        }
        List<MappingEntity> mappingEntities = mappingMapper.selectByAppIdAndAppVersion(
            resourceId, listDependencyQo.getVersionId(), null, null);
        if (CollectionUtils.isEmpty(mappingEntities)) {
            log.info("mapping is null, resourceId:{}, version:{}", resourceId, listDependencyQo.getVersionId());
            return new ResourceDependencyResponseBody().setDependencies(new ArrayList<>());
        }
        List<ResourceDependency> dependencies = mappingEntities.stream()
            .filter(MappingEntity::isValid)
            .map(entity -> new ResourceDependency()
                .setResourceId(entity.getResourceId())
                .setResourceName(entity.getResourceName())
                .setResourceVersion(entity.getResourceVersion())
                .setResourceType(entity.getResourceType())
                .setParentId(entity.getAppId()))
            .collect(Collectors.toList());
        return new ResourceDependencyResponseBody().setDependencies(dependencies);
    }

    @Override
    public ResourceVersionResponseBody listVersions(String projectId, String resourceId,
        ListVersionsQo listVersionsQo) {
        List<VersionInfo> versionInfoList = new ArrayList<>();
        boolean isSameSpace = false;
        if (ResourceTypeEnum.WORKFLOW.toString().equals(listVersionsQo.getResourceType())) {
            WorkflowEntity workflowEntity = workflowMapper.getWorkflowById(resourceId);
            isSameSpace = workflowEntity != null
                && Strings.CS.equals(workflowEntity.getWorkspaceId(), listVersionsQo.getWorkspaceId());
        } else {
            Agent agent = agentMapper.selectById(resourceId);
            isSameSpace = agent != null
                && Strings.CS.equals(agent.getWorkspaceId(), listVersionsQo.getWorkspaceId());
        }
        if (isSameSpace) {
            List<ReleaseVersion> releaseVersions = releaseVersionMapper.selectByAppId(resourceId);
            versionInfoList = releaseVersions.stream().map(ReleaseVersion::convertToInfo).collect(Collectors.toList());
            return new ResourceVersionResponseBody().setVersions(versionInfoList);
        }
        ShareResourceEntity shareResourceEntity = shareResourceMapper.selectShareResourceEntityByResourceId(resourceId);
        if (Objects.isNull(shareResourceEntity)) {
            log.info("share info is null, resourceId:{}, type:{}", resourceId, listVersionsQo.getResourceType());
            return new ResourceVersionResponseBody().setVersions(versionInfoList);
        }
        List<ShareScopeEntity> shareScopeEntities = shareScopeMapper.selectShareScopesByResourceId(resourceId);
        boolean isShareScope = shareScopeEntities.stream()
            .anyMatch(p -> Strings.CS.equals(p.getWorkspaceId(), listVersionsQo.getWorkspaceId())
                || Strings.CS.equals(p.getWorkspaceId(), CommonConstant.ALL));
        if (!isShareScope) {
            log.info("workspace not shared, resourceId:{}, type:{}", resourceId, listVersionsQo.getResourceType());
            return new ResourceVersionResponseBody().setVersions(versionInfoList);
        }
        List<VersionInfo> shareResourceVersions = JSONObject.parseObject(shareResourceEntity.getVersionList(),
            new TypeReference<>() {});
        return new ResourceVersionResponseBody().setVersions(shareResourceVersions);
    }

    @Override
    public VersionReferenceListRsp listVersionReferences(String projectId, String resourceId, String workspaceId,
        String versionId) {
        log.info("Start listVersionReferences method. Parameters: projectId={}, resourceId={}, workspaceId={}, "
            + "versionId={}", projectId, resourceId, workspaceId, versionId);

        // 查询该资源的所有发布版本
        List<ReleaseVersion> versionList = releaseVersionMapper.selectByAppId(resourceId);
        if (CollectionUtils.isEmpty(versionList)) {
            return new VersionReferenceListRsp().setVersionReferences(new ArrayList<>());
        }

        // 按版本分组统计有效引用数量（一条SQL完成，无需逐版本查询）
        List<VersionReferenceCount> referenceCountList = mappingMapper.countReferenceByResourceId(resourceId,
            workspaceId, versionId);
        Map<String, Long> referenceCountMap = referenceCountList.stream()
            .collect(Collectors.toMap(VersionReferenceCount::getResourceVersion,
                VersionReferenceCount::getReferenceCount, Long::sum));

        // 查询共享信息，用于标记已共享版本（删除前需先取消共享）
        ShareResourceEntity shareResourceEntity = shareResourceMapper.selectShareResourceEntityByResourceId(resourceId);

        // 最新版本取版本列表中version_id最大者
        String latestVersionId = versionList.stream()
            .map(ReleaseVersion::getVersionId)
            .max(String::compareTo)
            .orElse(null);

        List<VersionReference> versionReferences = new ArrayList<>();
        for (ReleaseVersion releaseVersion : versionList) {
            String currentVersionId = releaseVersion.getVersionId();
            // 指定版本时只返回该版本
            if (StringUtils.isNotEmpty(versionId) && !StringUtils.equals(versionId, currentVersionId)) {
                continue;
            }
            versionReferences.add(new VersionReference()
                .setVersionId(currentVersionId)
                .setVersionName(releaseVersion.getVersionName())
                .setReferenceCount(referenceCountMap.getOrDefault(currentVersionId, 0L))
                .setIsShared(isVersionShared(shareResourceEntity, currentVersionId))
                .setIsLatest(StringUtils.equals(currentVersionId, latestVersionId)));
        }
        return new VersionReferenceListRsp().setVersionReferences(versionReferences);
    }

    /**
     * 判断版本是否已共享到资产广场（与删除版本时的共享校验语义保持一致）
     *
     * @param shareResourceEntity 共享资源信息
     * @param versionId 版本ID
     * @return 是否已共享
     */
    private boolean isVersionShared(ShareResourceEntity shareResourceEntity, String versionId) {
        return ObjectUtils.isNotEmpty(shareResourceEntity) && shareResourceEntity.containsVersion(versionId);
    }

    @Override
    public RelationList listAppRelations(String projectId, String appId, ListAppRelationsQo listAppRelationsQo) {
        this.validateAppId(projectId, appId, listAppRelationsQo.getWorkspaceId());
        if (StringUtils.isBlank(listAppRelationsQo.getResourceType())) {
            return this.listAppRelationsAllResources(appId, listAppRelationsQo);
        }
        return this.listAppRelationsWorkFlowResources(appId, listAppRelationsQo);
    }

    private void validateAppId(String projectId, String appId, String workspaceId) {
        List<MappingEntity> mappingEntities = mappingMapper.selectByAppIdAndAppVersion(appId, null, null, null);
        if (CollectionUtils.isEmpty(mappingEntities)) {
            return;
        }
        MappingEntity mappingEntity = mappingEntities.get(0);
        if (ResourceTypeEnum.WORKFLOW.toString().equalsIgnoreCase(mappingEntity.getAppType())) {
            resourceService.validResourceExist(Collections.singletonList(appId),
                ResourceTypeEnum.WORKFLOW.toString(), projectId, workspaceId);
        } else if (CommonConstant.AGENT.equalsIgnoreCase(mappingEntity.getAppType())) {
            resourceService.validResourceExist(Collections.singletonList(appId),
                ResourceTypeEnum.AGENT.toString(), projectId, workspaceId);
        }
    }

    private RelationList listAppRelationsWorkFlowResources(String appId, ListAppRelationsQo listAppRelationsQo) {
        int recursionCount = listAppRelationsQo.isNestedCheck() ? NESTED_DEEP : 0;
        List<Relation> relations = recursionHandleResources(appId, new ArrayList<>(), recursionCount,
            listAppRelationsQo.getVersion(), listAppRelationsQo);
        RelationList relationList = new RelationList();
        relationList.setRelations(relations);
        relationList.setCount((long) relations.size());
        return relationList;
    }

    /**
     * 递归解析工作流中的模型
     */
    private List<Relation> recursionHandleResources(String appId, List<Relation> mappings, int recursionCount,
        String version, ListAppRelationsQo listAppRelationsQo) {
        if (recursionCount < 0) {
            return mappings;
        }
        List<MappingEntity> mappingEntities = mappingMapper.selectByAppIdAndAppVersion(appId, version, null, null);
        List<MappingEntity> resourceMappingInWorkflow = mappingEntities.stream()
            .filter(entity -> Strings.CS.equals(entity.getResourceType(), listAppRelationsQo.getResourceType())
                || Strings.CS.equals(entity.getResourceType(), ResourceTypeEnum.WORKFLOW.toString()))
            .toList();
        for (MappingEntity mappingEntity : resourceMappingInWorkflow) {
            if (mappingEntity == null) {
                continue;
            }
            Relation relation = buildRelationFromMapping(mappingEntity);
            if (Boolean.TRUE.equals(listAppRelationsQo.isShowlatest()) && CollectionUtils.isNotEmpty(mappingEntities)) {
                // 查询所有关联资源的最新版本
                Set<String> resourceIds = Set.of(mappingEntity.getResourceId());
                List<ReleaseVersion> releaseVersions = releaseVersionMapper.queryLastVersionByAppIds(resourceIds);

                // 更新List<Relation>
                Map<String, ReleaseVersion> latestVersionMap = releaseVersions.stream()
                    .collect(Collectors.toMap(ReleaseVersion::getAppId, releaseVersion -> releaseVersion));
                ReleaseVersion releaseVersion = latestVersionMap.get(relation.getResourceId());
                if (releaseVersion != null) {
                    relation.setResourceLatestVersion(releaseVersion.getVersionId());
                    relation.setResourceLatestVersionName(releaseVersion.getVersionName());
                }
            }
            if (Strings.CS.equals(mappingEntity.getResourceType(), listAppRelationsQo.getResourceType())) {
                mappings.add(relation);
                continue;
            }
            if (Strings.CS.equals(mappingEntity.getResourceType(), ResourceTypeEnum.WORKFLOW.toString())
                && mappingEntity.isValid()) {
                this.recursionHandleResources(mappingEntity.getResourceId(), mappings, recursionCount - 1,
                    mappingEntity.getResourceVersion(), listAppRelationsQo);
            }
        }
        return mappings;
    }

    private RelationList listAppRelationsAllResources(String appId, ListAppRelationsQo listAppRelationsQo) {
        // 查询关联关系
        List<MappingEntity> mappingEntities = mappingMapper.selectByAppIdAndAppVersion(appId,
            listAppRelationsQo.getVersion(), null, null);

        if (ObjectUtils.isEmpty(mappingEntities)) {
            return new RelationList().setCount(0L).setRelations(new ArrayList<>());
        }

        // 预处理
        List<MappingEntity> subControllerMappingList = new ArrayList<>();
        List<MappingEntity> queryList = new ArrayList<>();
        for (MappingEntity mappingEntity : mappingEntities) {
            // 处理插件ID
            if ("tool".equals(mappingEntity.getResourceType()) && mappingEntity.getResourceId().contains("#")) {
                mappingEntity.setResourceId(mappingEntity.getResourceId().split("#")[0]);
            }
            // 针对二层子控制器进一步查询子工作流状态，方便前端展示
            if ("controller".equals(mappingEntity.getResourceType())) {
                MappingEntity queryEntity = new MappingEntity();
                queryEntity.setAppId(mappingEntity.getResourceId());
                queryEntity.setAppVersion(mappingEntity.getResourceVersion());
                queryEntity.setResourceType(ResourceTypeEnum.WORKFLOW.toString());
                queryList.add(queryEntity);
            }
        }
        if (ObjectUtils.isNotEmpty(queryList)) {
            subControllerMappingList = mappingMapper.selectByMappingList(queryList);
        }
        mappingEntities.addAll(subControllerMappingList);

        List<String> workspaceIdList = mappingEntities.stream().map(MappingEntity::getAppWorkspaceId).toList();
        List<WorkspaceEntity> workspaceEntityList = workspaceMapper.selectWorkspaceByWorkspaceIdList(workspaceIdList);
        Map<String, String> workspaceInfoMap = workspaceEntityList.stream()
            .collect(Collectors.toMap(WorkspaceEntity::getId, WorkspaceEntity::getName));

        List<Relation> relations = buildRelationsFromMapping(mappingEntities, workspaceInfoMap);
        if (Boolean.TRUE.equals(listAppRelationsQo.isShowlatest()) && CollectionUtils.isNotEmpty(mappingEntities)) {
            // 查询所有关联资源的最新版本
            Set<String> resourceIds = mappingEntities.stream()
                .map(MappingEntity::getResourceId)
                .collect(Collectors.toSet());
            List<ReleaseVersion> releaseVersions = releaseVersionMapper.queryLastVersionByAppIds(resourceIds);

            // 查询共享资源元素
            List<ShareResourceEntity> shareResources
                = shareResourceManagerService.queryShareResourceEntityByResourceIdList((new ArrayList<>(resourceIds)));

            // 更新List<Relation>
            Map<String, ReleaseVersion> latestVersionMap = releaseVersions.stream()
                .collect(Collectors.toMap(ReleaseVersion::getAppId, Function.identity(), (existing, replacement) -> existing));

            // 如果存在共享元素，需要获取共享元素共享的最新版本
            Map<String, ShareResourceEntity> shareResourceMap = new HashMap<>();
            if (ObjectUtils.isNotEmpty(shareResources)) {
                shareResourceMap = shareResources.stream()
                    .collect(Collectors.toMap(ShareResourceEntity::getResourceId,
                        shareResourceEntity -> shareResourceEntity));
            }

            Map<String, ShareResourceEntity> finalShareResourceMap = shareResourceMap;
            // 校验共享版本清单，过滤掉版本表中已不存在（或已软删）的版本，取真实存在的最大版本
            Map<String, ResourceVersionInfo> validShareLatestMap = buildValidShareLatestVersionMap(shareResources);
            // 资产广场锚定版本（FRS-091）：直接引用已上架插件时，升级提示的目标版本
            // 应为广场锚定版本（plaza_version_id），而非插件最新发布版本，
            // 否则消费方会被引导升级到广场上不可见/未锚定的版本，与版本锚定契约冲突。
            Map<String, PluginEntity> plazaPluginMap = buildPlazaPluginMap(mappingEntities);
            Map<String, ReleaseVersion> plazaAnchorVersionMap = new HashMap<>();
            plazaPluginMap.values().forEach(plugin -> {
                ReleaseVersion anchor = releaseVersionMapper.selectByAppIdAndVersionId(plugin.getPluginId(),
                    plugin.getPlazaVersionId());
                if (anchor != null) {
                    plazaAnchorVersionMap.put(plugin.getPluginId(), anchor);
                }
            });
            // 补充当前引用版本名称（skill 类型已从 extendInfo 设置），供前端升级弹窗按版本名展示，
            // 避免直接展示版本系统号（长数字 ID 不直观）
            List<ReleaseVersion> currentVersionParams = mappingEntities.stream()
                .filter(mappingEntity -> StringUtils.isNotEmpty(mappingEntity.getResourceVersion()))
                .map(mappingEntity -> {
                    ReleaseVersion queryParam = new ReleaseVersion();
                    queryParam.setAppId(mappingEntity.getResourceId());
                    queryParam.setVersionId(mappingEntity.getResourceVersion());
                    return queryParam;
                })
                .toList();
            Map<String, String> currentVersionNameMap = currentVersionParams.isEmpty()
                ? Collections.emptyMap()
                : releaseVersionMapper.queryByWfVersions(currentVersionParams).stream()
                    .collect(Collectors.toMap(
                        version -> version.getAppId() + "#" + version.getVersionId(),
                        ReleaseVersion::getVersionName,
                        (existing, replacement) -> existing));
            relations.forEach(relation -> {
                if (relation.getResourceVersionName() == null && StringUtils.isNotEmpty(relation.getResourceVersion())) {
                    relation.setResourceVersionName(
                        currentVersionNameMap.get(relation.getResourceId() + "#" + relation.getResourceVersion()));
                }
                ReleaseVersion releaseVersion = latestVersionMap.get(relation.getResourceId());
                if (releaseVersion != null) {
                    relation.setResourceLatestVersion(releaseVersion.getVersionId());
                    relation.setResourceLatestVersionName(releaseVersion.getVersionName());
                    if (releaseVersion.getAppType().equals(ResourceTypeEnum.AGENT.toString())) {
                        relation.setLatestVersionAppSubType(releaseVersion.getSubType());
                    }
                }
                // 针对引用资源做特殊处理，需要获取共享元素共享的最新版本。
                // 共享version_list是共享时的快照，不随发版更新，其中的版本可能已被删除或从未导入，
                // 因此仅在共享清单内存在真实有效的版本、且该版本不早于当前版本时才覆盖，
                // 避免铃铛提示升级到已不存在的旧版本（点击更新会报版本不存在）
                if (ReferenceTypeEnum.SHARE.getValue().equals(relation.getReferenceType()) && finalShareResourceMap.containsKey(
                    relation.getResourceId())) {
                    ResourceVersionInfo shareLatestVersion = validShareLatestMap.get(relation.getResourceId());
                    if (shareLatestVersion != null && (StringUtils.isEmpty(relation.getResourceVersion())
                        || shareLatestVersion.getVersionId().compareTo(relation.getResourceVersion()) >= 0)) {
                        relation.setResourceLatestVersion(shareLatestVersion.getVersionId());
                        relation.setResourceLatestVersionName(shareLatestVersion.getVersionName());
                    }
                }
                // 广场已上架插件：最新版本覆盖为广场锚定版本（含共享引用）。
                // 锚定版本是消费方在广场上唯一可见可用的版本，属主空间同样按锚定提示，
                // 避免提示升级到广场上不可见/未锚定的版本。
                // 共享+上架并存时不豁免：保存/导入路径（AgentPluginAdapter.getToolVersion）
                // 对共享引用同样强制落库为广场锚定版本，升级提示必须与保存口径一致，
                // 否则弹窗展示共享快照版本、实际保存却被改写为锚定版本，口径不一致。
                PluginEntity plazaPlugin = plazaPluginMap.get(relation.getResourceId());
                if (plazaPlugin != null) {
                    ReleaseVersion anchorVersion = plazaAnchorVersionMap.get(relation.getResourceId());
                    if (anchorVersion != null) {
                        relation.setResourceLatestVersion(anchorVersion.getVersionId());
                        relation.setResourceLatestVersionName(anchorVersion.getVersionName());
                    }
                }
            });
            // 2. 更新skill类型资源的最新版本
            searchSkillResourceLatestVersion(relations, mappingEntities);
        }

        RelationList relationList = new RelationList();
        relationList.setRelations(relations);
        relationList.setCount((long) relations.size());
        return relationList;
    }

    /**
     * 校验共享版本清单中的版本在版本表中真实存在（未软删），并取每个资源共享清单内的最大有效版本。
     *
     * @param shareResources 共享资源列表
     * @return resourceId -> 共享清单内真实存在的最大版本
     */
    private Map<String, ResourceVersionInfo> buildValidShareLatestVersionMap(List<ShareResourceEntity> shareResources) {
        Map<String, List<ResourceVersionInfo>> shareVersionListMap = new HashMap<>();
        List<ReleaseVersion> existQueryParams = new ArrayList<>();
        if (ObjectUtils.isNotEmpty(shareResources)) {
            for (ShareResourceEntity shareResource : shareResources) {
                if (StringUtils.isEmpty(shareResource.getVersionList())) {
                    continue;
                }
                List<ResourceVersionInfo> versionInfos = JSONObject.parseObject(shareResource.getVersionList(),
                    new TypeReference<>() { });
                if (CollectionUtils.isEmpty(versionInfos)) {
                    continue;
                }
                shareVersionListMap.put(shareResource.getResourceId(), versionInfos);
                versionInfos.forEach(versionInfo -> {
                    ReleaseVersion queryParam = new ReleaseVersion();
                    queryParam.setAppId(shareResource.getResourceId());
                    queryParam.setVersionId(versionInfo.getVersionId());
                    existQueryParams.add(queryParam);
                });
            }
        }
        if (existQueryParams.isEmpty()) {
            return Collections.emptyMap();
        }
        Set<String> existingVersionKeys = releaseVersionMapper.queryByWfVersions(existQueryParams).stream()
            .map(version -> version.getAppId() + "#" + version.getVersionId())
            .collect(Collectors.toSet());

        Map<String, ResourceVersionInfo> result = new HashMap<>();
        shareVersionListMap.forEach((resourceId, versionInfos) -> versionInfos.stream()
            .filter(versionInfo -> versionInfo.getVersionId() != null
                && existingVersionKeys.contains(resourceId + "#" + versionInfo.getVersionId()))
            .max(Comparator.comparing(ResourceVersionInfo::getVersionId))
            .ifPresent(versionInfo -> result.put(resourceId, versionInfo)));
        return result;
    }

    /**
     * 从映射关系中提取已上架资产广场的插件（tool 类型）集合，key 为 pluginId。
     * 仅返回 platform_published=1 且 published=1（与运行时锚定口径一致，避免异常状态
     * 覆盖升级提示）且 plaza_version_id 非空的插件。
     *
     * @param mappingEntities 映射关系列表（resourceId 已去除 #toolId 后缀）
     * @return pluginId -> 广场已上架插件
     */
    private Map<String, PluginEntity> buildPlazaPluginMap(List<MappingEntity> mappingEntities) {
        List<String> toolResourceIds = mappingEntities.stream()
            .filter(mappingEntity -> "tool".equals(mappingEntity.getResourceType()))
            .map(MappingEntity::getResourceId)
            .distinct()
            .toList();
        if (toolResourceIds.isEmpty()) {
            return Collections.emptyMap();
        }
        return pluginMapper.selectByIds(toolResourceIds).stream()
            .filter(plugin -> Integer.valueOf(1).equals(plugin.getPlatformPublished())
                && Integer.valueOf(1).equals(plugin.getPublished())
                && StringUtils.isNotEmpty(plugin.getPlazaVersionId()))
            .collect(Collectors.toMap(PluginEntity::getPluginId, plugin -> plugin,
                (existing, replacement) -> existing));
    }

    private void searchSkillResourceLatestVersion(List<Relation> relations, List<MappingEntity> mappingEntities) {
        List<String> resourceIdsSKill = mappingEntities.stream()
            .filter(mappingEntity ->
                ResourceTypeEnum.SKILL.toString().equals(mappingEntity.getResourceType()))
            .map(MappingEntity::getResourceId)
            .toList();
        List<SkillDetails> skillDetailsList = skillMapper.searchBySkillIds(resourceIdsSKill, RequestContextUtils.getRequestUserDomainId());
        Map<String, SkillDetails> latestSkillVersionMap = skillDetailsList.stream()
            .collect(Collectors.toMap(SkillDetails::getSkillId, skillDetails -> skillDetails));
        relations.forEach(relation -> {
            SkillDetails skillDetails = latestSkillVersionMap.get(relation.getResourceId());
            if (skillDetails != null) {
                relation.setResourceLatestVersion(skillDetails.getUsedVersion());
            }
        });
    }

    @Override
    public RelationList listResourceRelations(String projectId, String resourceId,
                                              ListResourceRelationsQo listResourceRelationsQo) {
        log.info("Start listResourceRelations method. Parameters: projectId={}, resourceId={}, listResourceRelationsQo={}",
                projectId, resourceId, listResourceRelationsQo);

        try {
            // 校验资源是否存在，防止横向越权
            log.info("Validating resource existence. resourceId={}, resourceType={}, projectId={}, workspaceId={}",
                    resourceId, listResourceRelationsQo.getResourceType(), projectId, listResourceRelationsQo.getWorkspaceId());
            resourceService.validResourceExist(Arrays.asList(resourceId),
                    listResourceRelationsQo.getResourceType(), projectId, listResourceRelationsQo.getWorkspaceId());
            log.info("Resource validation passed.");

            // 查询全部关联关系（不分页，先去重再分页，避免去重后 total 不准确和部分记录丢失）
            log.info("Calling mappingMapper.selectByResourceIdAndVersionId with parameters: resourceId={}, version={}, workspaceId={}, appType={}, referenceType={}",
                    resourceId,
                    listResourceRelationsQo.getVersion(),
                    listResourceRelationsQo.getWorkspaceId(),
                    listResourceRelationsQo.getAppType(),
                    listResourceRelationsQo.getReferenceType());

            List<MappingEntity> mappingEntities = mappingMapper.selectByResourceIdAndVersionId(resourceId,
                    listResourceRelationsQo.getVersion(), listResourceRelationsQo.getWorkspaceId(),
                    listResourceRelationsQo.getAppType(), listResourceRelationsQo.getReferenceType());

            log.info("Selected {} mapping entities from database.", mappingEntities.size());

            // 下架平台精选资产前的受影响引用口径（#1733 测试反馈）：统计"下架后会失去访问途径"的
            // 跨空间引用——消费方空间既非资源属主空间、也不在当前共享范围（t_share_scope）内的引用。
            // 不能用 reference_type 区分广场/共享引用：共享与上架并存时，消费方无论从广场还是共享入口
            // 添加，落库均为 'share'（t_mapping 无广场渠道字段），按共享范围判定才是准确口径；
            // 共享范围内的引用下架后仍可经共享链路解析，不受下架影响，不计入。
            // 注意：mapping 落库时 resource_workspace_id 记的是保存方空间而非资源真实属主空间，
            // 因此跨空间判定必须以资源表中的真实 workspace 为准，不能用 mapping 行内的 resource_workspace_id。
            // 属主空间为 null 时（资源已删除或不支持的类型）不过滤，宁可多报不可漏报；
            // 属主空间查询异常由 resolveRealResourceWorkspaceId 直接上抛，接口报错而非全量放行。
            // app_workspace_id 为 null 的存量历史行无法判定消费方归属，同样按"宁可多报"保留，
            // 避免下架确认漏掉潜在跨空间引用；该口径已写入 cross_space_only 字段说明。
            if (Boolean.TRUE.equals(listResourceRelationsQo.getCrossSpaceOnly())) {
                String realResourceWorkspaceId = resolveRealResourceWorkspaceId(resourceId,
                        listResourceRelationsQo.getResourceType(), projectId);
                Set<String> shareScopeWorkspaces = resolveShareScopeWorkspaces(resourceId);
                mappingEntities = mappingEntities.stream()
                        .filter(entity -> entity.getAppWorkspaceId() == null
                                || realResourceWorkspaceId == null
                                || (!entity.getAppWorkspaceId().equals(realResourceWorkspaceId)
                                        && !isCoveredByShareScope(shareScopeWorkspaces, entity.getAppWorkspaceId())))
                        .collect(Collectors.toList());
                log.info("Filtered to {} plaza-dependent cross-space references (cross_space_only=true, "
                                + "realResourceWorkspaceId={}, shareScope={}).",
                        mappingEntities.size(), realResourceWorkspaceId, shareScopeWorkspaces);
            }

            // 团队共享"被引用"统计口径（#1733 测试反馈）：仅保留当前共享范围覆盖的跨空间消费方引用。
            // 广场消费方不在共享范围内，其引用（共享+上架并存时落库同样为 'share'）不计入共享统计；
            // 属主空间自身引用与共享无关，不计入。
            // 属主空间为 null 时（非 tool/skill 类型或资源已删除）回退到 mapping 行内
            // resource_workspace_id（保存方空间）比较，避免 helper 返回 null 时把属主空间
            // 自身引用误计入共享统计；属主空间查询异常直接上抛，接口报错而非按错误口径统计。
            if ("share".equals(listResourceRelationsQo.getReferenceType())) {
                String realResourceWorkspaceId = resolveRealResourceWorkspaceId(resourceId,
                        listResourceRelationsQo.getResourceType(), projectId);
                Set<String> shareScopeWorkspaces = resolveShareScopeWorkspaces(resourceId);
                mappingEntities = mappingEntities.stream()
                        .filter(entity -> entity.getAppWorkspaceId() != null
                                && !entity.getAppWorkspaceId().equals(realResourceWorkspaceId != null
                                        ? realResourceWorkspaceId : entity.getResourceWorkspaceId())
                                && isCoveredByShareScope(shareScopeWorkspaces, entity.getAppWorkspaceId()))
                        .collect(Collectors.toList());
                log.info("Filtered to {} in-share-scope references (reference_type=share, "
                                + "realResourceWorkspaceId={}, shareScope={}).",
                        mappingEntities.size(), realResourceWorkspaceId, shareScopeWorkspaces);
            }

            // 根据 app_id、app_version、resource_id、resource_version 进行去重
            // app_version 和 resource_version 可能为空，需要使用空字符串处理
            log.info("Deduplicating mapping entities by appId, appVersion, resourceId, resourceVersion.");
            mappingEntities = mappingEntities.stream()
                    .collect(Collectors.toMap(
                            this::getDeduplicationKey,
                            entity -> entity,
                            (v1, v2) -> v1
                    ))
                    .values()
                    .stream()
                    .toList();
            log.info("Mapping entities after deduplication: {}.", mappingEntities.size());

            // 内存分页（去重后再分页，保证 total 准确且记录不丢失）
            int offset = listResourceRelationsQo.getOffset();
            int limit = listResourceRelationsQo.getLimit();
            int total = mappingEntities.size();
            int fromIndex = Math.min(offset, total);
            int toIndex = Math.min(offset + limit, total);
            mappingEntities = mappingEntities.subList(fromIndex, toIndex);
            log.info("Paginated mapping entities: offset={}, limit={}, returned={}, total={}",
                    offset, limit, mappingEntities.size(), total);

            // 提取 workspaceId 列表
            List<String> workspaceIdList = mappingEntities.stream()
                    .map(MappingEntity::getAppWorkspaceId)
                    .filter(Objects::nonNull)
                    .distinct()
                    .toList();

            log.info("Extracted {} unique workspace IDs from mapping entities.", workspaceIdList.size());

            // 查询 workspace 信息
            List<WorkspaceEntity> workspaceEntityList = workspaceMapper.selectWorkspaceByWorkspaceIdList(workspaceIdList);

            // 构建返回结果
            RelationList relationList = new RelationList();
            relationList.setCount((long) total);

            // 构建 workspace 信息 map
            Map<String, String> workspaceInfoMap = workspaceEntityList.stream()
                    .collect(Collectors.toMap(WorkspaceEntity::getId, WorkspaceEntity::getName));

            log.info("Built workspace info map with {} entries.", workspaceInfoMap.size());

            // 构建 relation 列表
            List<Relation> relations = buildRelationsFromMapping(mappingEntities, workspaceInfoMap);
            log.info("Built {} relations from mapping entities.", relations.size());

            relationList.setRelations(relations);
            log.info("Method completed successfully. Returning result: {}", relationList);

            return relationList;

        } catch (AgentStudioException e) {
            throw e;
        } catch (Exception e) {
            log.error("Error occurred in listResourceRelations method. Parameters: projectId={}, resourceId={}, listResourceRelationsQo={}",
                    projectId, resourceId, listResourceRelationsQo, e);
            throw new AgentStudioException("Failed to list resource relations");
        }
    }

    /**
     * agent和模型绑定关系，根据入参判断绑定或解绑
     */
    @Transactional
    public void handleAgentModel(String projectId, String workspaceId, String agentId,
        List<MappingEntity> modelReferences) {
        if (CollectionUtils.isEmpty(modelReferences)) {
            return;
        }
        List<MappingEntity> boundModelMappings = mappingMapper.selectByAppIdAndResourceType(agentId,
            ResourceTypeEnum.MODEL.toString());
        List<String> boundModelIds = boundModelMappings.stream().map(MappingEntity::getResourceId).toList();
        List<String> newBoundModelIds = modelReferences.stream().map(MappingEntity::getResourceId).toList();
        List<String> addModelIds = new ArrayList<>(newBoundModelIds);
        List<String> deleteModelIds = new ArrayList<>(boundModelIds);
        addModelIds.removeAll(boundModelIds);
        deleteModelIds.removeAll(newBoundModelIds);
        if (!CollectionUtils.isEmpty(deleteModelIds)) {
            deleteAgentResourceMapping(agentId, deleteModelIds);
        }
        List<MappingEntity> addModelMapping = modelReferences.stream()
            .filter(modelReference -> addModelIds.contains(modelReference.getResourceId()))
            .toList();
        if (!CollectionUtils.isEmpty(addModelMapping)) {
            createAgentModel(projectId, workspaceId, agentId, null, addModelMapping);
        }
    }

    /**
     * 绑定模型信息关联agent
     */
    @Transactional
    public void createAgentModel(String projectId, String workspaceId, String agentId, String versionId,
        List<MappingEntity> modelReferences) {
        if (CollectionUtils.isEmpty(modelReferences)) {
            return;
        }
        Set<String> modelIds = modelReferences.stream().map(MappingEntity::getResourceId).collect(Collectors.toSet());
        if (CollectionUtils.isEmpty(modelIds)) {
            return;
        }
        List<ModelServiceBase> modelServiceBases = this.modelServiceManager.queryAllModelByIds(projectId, workspaceId,
            modelIds);
        Map<String, ModelServiceBase> models = modelServiceBases.stream()
            .collect(Collectors.toMap(ModelServiceBase::getId, model -> model));
        List<MappingEntity> mappingModel = modelReferences.stream()
            .filter(model -> models.containsKey(model.getResourceId()))
            .peek(model -> {
                ModelServiceBase modelServiceBase = models.get(model.getResourceId());
                if (StringUtils.isNotBlank(versionId)) {
                    model.setAppVersion(versionId);
                    model.setResourceDesc(modelServiceBase.getModelDescription());
                }
                model.setAppId(agentId);
                model.setResourceName(modelServiceBase.getModelName());
                if (StringUtils.isBlank(model.getMappingId())) {
                    model.setMappingId(UUID.randomUUID().toString());
                }
            })
            .toList();
        if (!CollectionUtils.isEmpty(mappingModel)) {
            mappingMapper.insertBatch(mappingModel);
        }
    }

    @Transactional
    public void handleAgentSkill(String projectId, String workspaceId, String agentId, List<MappingEntity> skillReferences) {
        List<MappingEntity> hasBoundSkillList = mappingMapper.selectByAppIdAndResourceType(agentId, CommonConstant.SKILL_TYPE);
        List<String> hasBoundSkillIdList = hasBoundSkillList.stream().map(MappingEntity::getResourceId).toList();
        // 入参skills为null时，默认不处理，直接返回
        if (skillReferences == null) {
            return;
        }
        // 已绑定skill为空时，直接绑定入参skills
        if (hasBoundSkillList.isEmpty()) {
            log.info("The create bound skill mappings: {}", skillReferences);
            createAgentSkill(projectId, workspaceId, agentId, null, skillReferences);
            return;
        }
        // 入参skills为空时，直接解绑
        if (skillReferences.isEmpty()) {
            log.info("The delete bound skill mappings: {}", hasBoundSkillList);
            deleteAgentResourceMapping(agentId, hasBoundSkillIdList);
            return;
        }
        // 排查已绑定的skillIds和入参skillIds中的差集，即为需要解绑列表
        List<String> skillIds = skillReferences.stream().map(MappingEntity::getResourceId).toList();
        List<String> deleteMappingList = new ArrayList<>();
        // 检查是否存在版本更新
        // 传入的skill id与version
        Map<String, String> skillVersionMap = skillReferences.stream()
            .filter(skill -> skill.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion, (v1, v2) -> v1));
        // 已绑定skill id和version
        Map<String, String> hasBoundSkillIdVersionMap = hasBoundSkillList.stream()
            .filter(skill -> skill.getResourceVersion() != null)
            .collect(Collectors.toMap(MappingEntity::getResourceId, MappingEntity::getResourceVersion, (v1, v2) -> v1));
        for (String skillId : hasBoundSkillIdList) {
            String skillVersion = skillVersionMap.get(skillId);
            String boundVersion = hasBoundSkillIdVersionMap.get(skillId);
            if (!skillIds.contains(skillId) ||
                (skillVersion != null && boundVersion != null
                    && !skillVersion.equals(boundVersion))) {
                deleteMappingList.add(skillId);
            }
        }
        log.info("The delete bound skill mappings: {}", deleteMappingList);
        deleteAgentResourceMapping(agentId, deleteMappingList);
        // 更新 hasBoundSkillIdList，移除已删除的技能
        hasBoundSkillIdList = hasBoundSkillIdList.stream()
            .filter(skillId -> !deleteMappingList.contains(skillId))
            .collect(Collectors.toList());
        // 入参skills排查已绑定的skill，即为需要绑定列表
        List<String> finalHasBoundSkillIdList = hasBoundSkillIdList;
        List<MappingEntity> createMappingList = skillReferences.stream()
            .filter(skill -> !finalHasBoundSkillIdList.contains(skill.getResourceId()))
            .collect(Collectors.toList());
        log.info("The create bound skill mappings: {}", createMappingList);
        createAgentSkill(projectId, workspaceId, agentId, null, createMappingList);
    }

    /**
     * 创建agent和skill的绑定关系
     *
     * @param agentId agent id
     * @param versionId version id
     * @param skillReferences 需要绑定的技能列表
     */
    @Transactional
    public void createAgentSkill(String projectId, String workspaceId, String agentId, String versionId, List<MappingEntity> skillReferences) {
        if (CollectionUtils.isEmpty(skillReferences)) {
            return;
        }
        final Agent agent = agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId);
        if (Objects.isNull(agent)) {
            throw new AgentStudioException(StudioError.AGENT_NOT_EXIST);
        }
        List<MappingEntity> skillMappingList = new ArrayList<>();
        for (MappingEntity mappingEntity : skillReferences) {
            // 设置基本属性
            mappingEntity.setMappingId(UUID.randomUUID().toString());
            mappingEntity.setAppName(agent.getName());
            mappingEntity.setAppVersion(versionId);
            mappingEntity.setAppId(agentId);
            mappingEntity.setAppType(CommonConstant.AGENT_TYPE);
            skillMappingList.add(mappingEntity);
        }
        if (!CollectionUtils.isEmpty(skillMappingList)) {
            mappingMapper.insertBatch(skillMappingList);
        }
    }

    public List<SkillReference> listAgentSkills(String agentId) {
        final List<MappingEntity> agentSkillList = mappingMapper.selectByAppIdAndResourceType(agentId,
            CommonConstant.SKILL_TYPE);
        final List<String> skillIds = agentSkillList.stream()
            .map(MappingEntity::getResourceId)
            .collect(Collectors.toList());
        List<SkillDetails> skillDetailsList = skillMapper.searchBySkillIds(skillIds,
            RequestContextUtils.getRequestUserDomainId());
        if (CollectionUtils.isEmpty(skillDetailsList)) {
            return Collections.emptyList();
        }

        // 按照agentSkillList的顺序遍历，保证结果有序
        Map<String, SkillDetails> skillMapTemp = skillDetailsList.stream()
            .filter(Objects::nonNull)
            .collect(Collectors.toMap(SkillDetails::getSkillId, skill -> skill,
                (existing, replacement) -> existing, HashMap::new));

        return agentSkillList.stream()
            .map(agentSkill -> {
                SkillDetails skillDetails = skillMapTemp.get(agentSkill.getResourceId());
                SkillReference skillReference = new SkillReference();
                skillReference.setSkillId(agentSkill.getResourceId());
                skillReference.setSkillName(agentSkill.getResourceName());
                skillReference.setDescription(agentSkill.getResourceDesc());
                if (skillDetails != null) {
                    skillReference.setIcon(skillDetails.getIcon());
                }
                return skillReference;
            })
            .collect(Collectors.toList());
    }

}

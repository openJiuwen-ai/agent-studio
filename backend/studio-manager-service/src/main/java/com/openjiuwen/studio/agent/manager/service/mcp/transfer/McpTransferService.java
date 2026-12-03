/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.transfer;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.dto.McpTransferExportReq;
import com.openjiuwen.studio.agent.manager.dto.McpTransferLine;
import com.openjiuwen.studio.agent.manager.dto.McpTransferOperationResp;
import com.openjiuwen.studio.agent.manager.dto.McpTransferServiceDefinition;
import com.openjiuwen.studio.agent.manager.entity.McpOperationEntity;
import com.openjiuwen.studio.agent.manager.entity.McpOperationItemEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;
import com.openjiuwen.studio.agent.manager.enums.EnumMcpStatus;
import com.openjiuwen.studio.agent.manager.mapper.McpServiceMapper;
import com.openjiuwen.studio.agent.common.utils.UrlCheckUtils;
import com.openjiuwen.studio.agent.manager.service.mcp.McpServiceManager;
import com.openjiuwen.studio.agent.manager.service.mcp.auth.IMcpBase;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServiceDao;
import com.openjiuwen.studio.agent.manager.utils.CommonUtil;
import com.openjiuwen.studio.agent.manager.utils.McpJsonUtils;

import org.apache.commons.lang3.StringUtils;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.sql.Timestamp;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import com.openjiuwen.studio.common.service.service.EncryptionAdapter;
import io.modelcontextprotocol.spec.McpSchema;

/**
 * FEAT-134 MCP 导出投影与导入创建。
 *
 * 导出无凭据、导入一律新建（L1 三原则）。导入事务=短事务创建任务+全部实例+逐项，
 * 事务后投递 mcpTaskExecutor 执行部署/连接与工具拉取。
 */
@Service
public class McpTransferService {

    private static final Logger log = LoggerFactory.getLogger(McpTransferService.class);
    private static final int NAME_MAX = 64;

    /** 与 McpServiceManager 正常创建同口径的租户配额。 */
    @org.springframework.beans.factory.annotation.Value("${mcp.mcp-quota:30}")
    private String mcpQuota;

    @Value("${mcp.enable-url-check}")
    private Boolean enableUrlCheck;

    @Value("${workflow.connector_config_host_blacklist}")
    private String connectorConfigHostBlacklist;

    @Autowired
    private UrlCheckUtils urlCheckUtils;

    /** 复用创建侧的黑名单/网段校验（manager 实例方法；@Lazy 断环与既有模式一致）。 */
    @org.springframework.context.annotation.Lazy
    @Autowired
    private McpServiceManager mcpServiceManager;

    @Autowired
    private McpServiceDao serviceDao;

    @Autowired
    private McpServiceMapper serviceMapper;

    @Autowired
    private EncryptionAdapter encryptionAdapter;

    @Autowired
    private McpTransferSanitizer sanitizer;

    /** #1785 「有效鉴权」统一判定（空对象 {} 不算鉴权），与创建/修改链路共用口径。 */
    @Autowired
    private IMcpBase mcpBase;

    @Autowired
    private McpOperationDao operationDao;

    @Autowired
    private McpOperationService operationService;

    @Autowired
    private McpDeploymentAdapter deploymentAdapter;

    /**
     * 导出：校验管理权限 → 读取定义与快照 → 解密 → 安全投影 → 二次扫描 → JSONL（一个服务一行）。
     */
    public String exportServices(String projectId, String workspaceId, McpTransferExportReq req) {
        List<McpServiceEntity> entities = loadExportEntities(projectId, workspaceId, req);
        List<String> knownSecrets = new ArrayList<>();

        StringBuilder jsonl = new StringBuilder();
        for (McpServiceEntity entity : entities) {
            McpTransferLine line = new McpTransferLine();
            line.setImportType(McpTransferLine.IMPORT_TYPE_VALUE);
            line.setVersion(McpTransferLine.CURRENT_VERSION);
            line.setPayload(projectForExport(entity, knownSecrets));
            jsonl.append(McpJsonUtils.toJson(line)).append('\n');
        }

        String content = jsonl.toString();
        if (content.getBytes(StandardCharsets.UTF_8).length > McpTransferLine.MAX_FILE_BYTES) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FORMAT_INVALID,
                "export file exceeds 10 MiB limit; reduce selection");
        }
        // 已知凭据值二次扫描：命中即拒绝（L2 §2.3.1）
        sanitizer.scanForKnownSecrets(content, knownSecrets);
        return content;
    }

    /**
     * 导入：全文件校验 → 短事务创建任务与全部新实例 → 事务后投递异步刷新。
     */
    @Transactional(rollbackFor = Exception.class)
    public McpTransferOperationResp importServices(String projectId, String workspaceId, String fileContent) {
        List<McpTransferServiceDefinition> definitions = parseAndValidateFile(fileContent);
        String tenantId = RequestContextUtils.getRequestUserDomainId();

        // 与正常创建一致的 SSRF/内网防护：普通 URL 在创建前校验
        // （占位符 URL 由 getMcpServiceToolList 在解析后、出站前校验，此处跳过）；
        // 否则导入可绕过创建侧黑名单/网段校验触发服务端内网访问。
        // 注意两条出站路径都要覆盖：
        // - manager 侧拉工具拨 fcInstanceUrl（+server_config query）
        // - 工作流运行时拨 server_config 节点 URL（IrAdapterService.parseMcpConfigForWorkflow）
        // 两条来自文件的不同字段，只校验其一可被「合法 fcInstanceUrl + 内网节点 URL」绕过
        if (Boolean.TRUE.equals(enableUrlCheck)) {
            for (McpTransferServiceDefinition def : definitions) {
                checkImportUrlSsrf(def.getUrl());
                checkImportUrlSsrf(extractNodeUrl(def.getServerConfig()));
            }
        }

        // 配额检查（与正常创建同口径 mcp.mcp-quota：当前数量 + 本批数量不得超配额，
        // 否则导入可绕过配额无限建实例）
        long mcpServiceCount = serviceDao.getMcpServiceCountByTenantId(tenantId);
        long quota = Long.parseLong(mcpQuota);
        if (mcpServiceCount + definitions.size() > quota) {
            log.warn("import would exceed mcp quota. current: {}, incoming: {}, quota: {}",
                mcpServiceCount, definitions.size(), quota);
            throw new AgentStudioException(StudioError.SERVICE_EXCEEDING_LIMIT,
                "import would exceed mcp service quota: current " + mcpServiceCount + " + incoming "
                    + definitions.size() + " > quota " + quota);
        }

        McpOperationEntity operation = new McpOperationEntity();
        operation.setId(UUID.randomUUID().toString().replace("-", ""));
        operation.setOperationType(McpTransferOperationResp.TYPE_IMPORT);
        operation.setTenantId(tenantId);
        operation.setProjectId(projectId);
        operation.setWorkspaceId(workspaceId);
        operation.setCreatorId(String.valueOf(RequestContextUtils.getRequestUserId()));
        operation.setStatus(McpTransferOperationResp.STATUS_RUNNING);
        operation.setTotal(definitions.size());
        operation.setCreatedCount(0);
        operation.setSuccessCount(0);
        operation.setFailedCount(0);
        operation.setCreatedDate(new Timestamp(System.currentTimeMillis()));
        operation.setDeadlineDate(new Timestamp(System.currentTimeMillis()
            + McpOperationService.OPERATION_DEADLINE_MILLIS));
        operationDao.insertOperation(operation);

        // 名称避让：当前空间大小写不敏感集合 + 本批次已分配名称
        Set<String> usedNames = loadWorkspaceNames(tenantId, workspaceId);
        List<McpServiceEntity> createdEntities = new ArrayList<>();

        for (int i = 0; i < definitions.size(); i++) {
            McpTransferServiceDefinition definition = definitions.get(i);
            McpServiceEntity entity = createEntityFromDefinition(definition, tenantId, projectId, workspaceId,
                usedNames);
            entity.setSnapshotRevision(0L);
            entity.setImportConfigPending(definition.getRequiresAuthConfiguration() != null
                && definition.getRequiresAuthConfiguration());
            // #1785：待补配路径只取 pending_fields（目标环境需重填的连接参数），
            // 不得复用 redacted_fields（安全审计清单，含工具 schema 样例清理）；
            // 重复路径按首次出现去重。
            // PR 2827 评审 E：旧格式文件（无 pending_fields）的真实待补配路径
            // 记在 redacted_fields 中，回退时剔除 /tools/* 审计路径后生效
            entity.setImportConfigPaths(joinDistinct(effectivePendingFields(definition)));
            serviceMapper.insert(entity);
            createdEntities.add(entity);

            McpOperationItemEntity item = new McpOperationItemEntity();
            item.setOperationId(operation.getId());
            item.setItemIndex(i);
            item.setServiceId(entity.getId());
            item.setOriginalName(definition.getName());
            item.setActualName(entity.getName());
            item.setStatus("PENDING");
            item.setSourceSnapshot(definition.getToolsSnapshot() != null
                ? McpJsonUtils.toJson(definition.getToolsSnapshot()) : null);
            item.setStartedDate(new Timestamp(System.currentTimeMillis()));
            operationDao.insertOperationItem(item);
        }
        operation.setCreatedCount(createdEntities.size());
        // 回写 DB：轮询从库读操作行，仅更新内存对象时 created_count 恒为初始 0
        operationDao.updateCreatedCount(operation.getId(), createdEntities.size());

        // 事务提交后投递（由调用方在事务外执行投递）
        McpTransferOperationResp resp = buildOperationResp(operation, null);

        return resp;
    }

    /**
     * 事务后投递导入项的异步刷新（每项独立执行目标部署/连接及工具拉取）。
     */
    public void submitImportRefresh(String operationId) {
        operationService.submitImportRefresh(operationId);
    }

    // ---------------------------------------------------------------- helpers

    /**
     * #1785 待补配路径去重拼接（保序）：null/空列表返回 null（无待补配路径）；
     * PR 2827 评审 F：剔除 null 与空白元素（否则会拼接出字面 "null" 坏路径）。
     */
    static String joinDistinct(List<String> paths) {
        if (paths == null || paths.isEmpty()) {
            return null;
        }
        LinkedHashSet<String> distinct = new LinkedHashSet<>();
        for (String path : paths) {
            if (StringUtils.isNotBlank(path)) {
                distinct.add(path);
            }
        }
        return distinct.isEmpty() ? null : String.join(",", distinct);
    }

    /**
     * PR 2827 评审 E：旧格式导出文件没有 pending_fields，真实待补配路径
     * （env/headers/args 等）记在 redacted_fields 中——回退取用并剔除
     * 工具 schema 审计路径（/tools/*），避免旧文件导入后丢失补配提示。
     * 二轮评审：旧 redacted 还混有不可回填的审计路径（/url/userinfo、
     * /url/fragment、节点未知键等），按可补配白名单过滤后再回退。
     * 三轮评审：仅 pending_fields 缺失（null＝旧格式）才回退；空列表 []
     * 是新格式导出的「明确无待补配」语义，不得回退 redacted 审计清单。
     */
    static List<String> effectivePendingFields(McpTransferServiceDefinition definition) {
        List<String> pendingFields = definition.getPendingFields();
        if (pendingFields != null) {
            return pendingFields;
        }
        List<String> redactedFields = definition.getRedactedFields();
        if (redactedFields == null || redactedFields.isEmpty()) {
            return null;
        }
        List<String> fallback = new ArrayList<>();
        for (String path : redactedFields) {
            if (StringUtils.isNotBlank(path) && isRequirablePendingPath(path)) {
                fallback.add(path);
            }
        }
        return fallback;
    }

    /**
     * 旧文件回退的可补配路径白名单：仅 env / headers / args / URL query 值
     * 这类目标环境可重新填写的项。排除 /tools/*（样例清理）、/url/userinfo 与
     * /url/fragment（整体剔除不可回填）、节点未知键（不可投影）等安全审计路径。
     */
    private static boolean isRequirablePendingPath(String path) {
        if (path.startsWith("/url/query/")) {
            return true;
        }
        return path.contains("/env/") || path.contains("/headers/")
            || path.contains("/args/") || path.endsWith("/args");
    }

    /**
     * 导入 URL 的 SSRF/黑名单校验（与正常创建同口径）；整串占位符跳过。
     */
    private void checkImportUrlSsrf(String url) {
        if (StringUtils.isNotBlank(url) && !McpTransferSanitizer.isWholeFormEnvPlaceholder(url)) {
            urlCheckUtils.checkUrl(null, url);
            mcpServiceManager.checkSwaggerUrlValid(url, connectorConfigHostBlacklist);
        }
    }

    /**
     * 提取 server_config.mcpServers 唯一节点的 url 字段（工作流运行时实际拨打的地址）。
     * 结构不合法时返回 null（结构级校验由 sanitizer.validateImportSafety 负责，此处只取值）。
     */
    private String extractNodeUrl(Map<String, Object> serverConfig) {
        if (serverConfig == null) {
            return null;
        }
        Object servers = serverConfig.get("mcpServers");
        if (!(servers instanceof Map<?, ?> serverMap) || serverMap.isEmpty()) {
            return null;
        }
        Object firstNode = serverMap.values().iterator().next();
        if (!(firstNode instanceof Map<?, ?> node)) {
            return null;
        }
        Object url = node.get("url");
        return url instanceof String s ? s : null;
    }

    private List<McpServiceEntity> loadExportEntities(String projectId, String workspaceId,
        McpTransferExportReq req) {
        String tenantId = RequestContextUtils.getRequestUserDomainId();
        boolean all = McpTransferExportReq.SELECTION_ALL.equalsIgnoreCase(req.getSelection());
        if (all) {
            if (req.getServiceIds() != null && !req.getServiceIds().isEmpty()) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                    "service_ids must be empty when selection is ALL");
            }
            // 导出专用查询：强制 tenant/project/workspace + 未删 + 普通 Mcp 节点
            // （共享查询缺租户/项目过滤，IDS 导出可跨租户，不复用）
            List<McpServiceEntity> list = serviceDao.listMcpServiceForExport(null, tenantId, projectId, workspaceId);
            if (list.size() > McpTransferLine.MAX_SERVICES) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                    "workspace has more than 100 manageable services; select in batches");
            }
            return list;
        }
        List<String> ids = req.getServiceIds();
        if (ids == null || ids.isEmpty() || ids.size() > McpTransferLine.MAX_SERVICES) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                "service_ids must contain 1 to 100 items for IDS selection");
        }
        Set<String> unique = new HashSet<>(ids);
        if (unique.size() != ids.size()) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                "service_ids contains duplicates");
        }
        List<McpServiceEntity> list = serviceDao.listMcpServiceForExport(new ArrayList<>(unique), tenantId,
            projectId, workspaceId);
        if (list.size() != unique.size()) {
            throw new AgentStudioException(StudioError.MCP_SERVICE_NOT_EXIST,
                "one or more services not found or not manageable in current workspace");
        }
        return list;
    }

    private McpTransferServiceDefinition projectForExport(McpServiceEntity entity, List<String> knownSecrets) {
        McpTransferServiceDefinition def = new McpTransferServiceDefinition();
        def.setName(entity.getName());
        def.setNameEn(entity.getNameEn());
        def.setDescription(entity.getDescription());
        def.setDescriptionEn(entity.getDescriptionEn());
        def.setOrgType(normalizeOrgType(entity.getOrgType()));
        def.setDeployType(entity.getDeployType());

        // #1785 有效鉴权判定：空对象 {} 不算鉴权（旧 `!= null` 会把无鉴权服务
        // 误标 requires_auth_configuration=true）；DB 中的 authInfo 为加密后形态
        boolean hasAuth = mcpBase.hasEffectiveAuthInfo(entity.getAuthInfo())
            || mcpBase.hasEffectiveAuthInfo(entity.getAuth())
            || StringUtils.isNotBlank(entity.getTempToken())
            || StringUtils.isNotBlank(entity.getAuthType());

        String decryptedConfig;
        try {
            decryptedConfig = encryptionAdapter.decrypt(entity.getServerConfig());
        } catch (Exception e) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                "server config decryption failed; cannot safely export service " + entity.getId());
        }
        Map<String, Object> configMap = McpJsonUtils.toMap(decryptedConfig, String.class, Object.class);

        List<Map<String, Object>> toolsSnapshot = parseToolsSnapshot(entity.getTools());

        McpTransferSanitizer.SanitizeResult sanitized = sanitizer.sanitizeForExport(entity.getFcInstanceUrl(),
            configMap, toolsSnapshot, hasAuth);

        // 已知凭据值收集（导出端二次扫描用，不落日志）
        collectSecrets(configMap, knownSecrets);

        def.setUrl(sanitized.url);
        def.setServerConfig(sanitized.serverConfig);
        def.setToolsSnapshot(sanitized.toolsSnapshot);
        def.setRequiresAuthConfiguration(sanitized.requiresAuth);
        // #1785：审计清单与待补配清单分别落文件（redacted=安全审计，pending=目标环境补配）
        def.setRedactedFields(new ArrayList<>(sanitized.redactedPaths));
        def.setPendingFields(new ArrayList<>(sanitized.pendingPaths));
        return def;
    }

    private void collectSecrets(Map<String, Object> config, List<String> secrets) {
        if (config == null) {
            return;
        }
        for (Map.Entry<String, Object> entry : config.entrySet()) {
            String lower = StringUtils.lowerCase(entry.getKey());
            if ((lower.contains("auth") || lower.contains("token") || lower.contains("secret")
                || lower.contains("password") || lower.contains("appkey") || lower.contains("apikey"))
                && entry.getValue() instanceof String s && s.length() >= 6) {
                secrets.add(s);
            }
            if (entry.getValue() instanceof Map<?, ?> child) {
                collectSecrets((Map<String, Object>) child, secrets);
            }
        }
    }

    List<McpTransferServiceDefinition> parseAndValidateFile(String fileContent) {
        if (fileContent == null || fileContent.isBlank()) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FORMAT_INVALID, "file is empty");
        }
        // UTF-8 BOM 剥离：Jackson 字符串解析不跳 BOM，Excel/旧编辑器另存的合法文件
        // 会在 line 1 误报「not valid JSON」
        if (fileContent.startsWith("﻿")) {
            fileContent = fileContent.substring(1);
        }
        if (fileContent.getBytes(StandardCharsets.UTF_8).length > McpTransferLine.MAX_FILE_BYTES) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FORMAT_INVALID, "file exceeds 10 MiB limit");
        }
        // JSONL：一个服务一行；跳过空行（与插件/工作流导入同口径）；
        // 兼容 CRLF/LF/孤立 CR（旧式换行）三种行尾
        String[] rawLines = fileContent.split("\\r\\n|\\n|\\r", -1);
        List<McpTransferServiceDefinition> definitions = new ArrayList<>();
        for (int i = 0; i < rawLines.length; i++) {
            String raw = rawLines[i].trim();
            if (raw.isEmpty()) {
                continue;
            }
            int lineNo = i + 1;
            McpTransferLine line;
            try {
                line = McpJsonUtils.fromJson(raw, McpTransferLine.class);
            } catch (Exception e) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_FORMAT_INVALID,
                    "line " + lineNo + " is not valid JSON");
            }
            if (line == null || !McpTransferLine.IMPORT_TYPE_VALUE.equals(line.getImportType())) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_FORMAT_INVALID,
                    "line " + lineNo + ": import_type must be " + McpTransferLine.IMPORT_TYPE_VALUE);
            }
            if (line.getVersion() == null || !line.getVersion().equals(McpTransferLine.CURRENT_VERSION)) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_VERSION_UNSUPPORTED,
                    "line " + lineNo + ": version " + line.getVersion() + " is not supported");
            }
            McpTransferServiceDefinition def = line.getPayload();
            if (def == null) {
                throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                    "line " + lineNo + ": payload is missing");
            }
            validateDefinition(def, lineNo);
            sanitizer.validateImportSafety(def);
            definitions.add(def);
        }
        if (definitions.isEmpty()) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                "no service lines in file");
        }
        if (definitions.size() > McpTransferLine.MAX_SERVICES) {
            throw new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID,
                "file exceeds " + McpTransferLine.MAX_SERVICES + " service lines");
        }
        return definitions;
    }

    private void validateDefinition(McpTransferServiceDefinition def, int lineNo) {
        String at = "line " + lineNo;
        if (StringUtils.isBlank(def.getName()) || def.getName().length() < 2 || def.getName().length() > NAME_MAX) {
            throw fieldInvalid(at + ".name must be 2-64 characters");
        }
        if (StringUtils.isBlank(def.getOrgType())) {
            throw fieldInvalid(at + ".org_type is required");
        }
        String orgType = normalizeOrgType(def.getOrgType());
        if (!Set.of("SSE", "STREAMABLE_HTTP", "NPX", "UVX").contains(orgType)) {
            throw fieldInvalid(at + ".org_type must be SSE/STREAMABLE_HTTP/NPX/UVX");
        }
        if (StringUtils.isBlank(def.getDeployType())) {
            throw fieldInvalid(at + ".deploy_type is required");
        }
        String expected = "STREAMABLE_HTTP".equals(orgType) ? "streamable_http"
            : ("SSE".equals(orgType) ? "sse" : "stdio");
        if (!expected.equals(def.getDeployType())) {
            throw fieldInvalid(at + ".deploy_type " + def.getDeployType() + " does not match org_type " + orgType);
        }
        // HTTP 类必填非空 url（占位符形态的 url 也非空，天然放行；原含 contains 的子句在 blank 时恒 false）
        if (Set.of("SSE", "STREAMABLE_HTTP").contains(orgType) && StringUtils.isBlank(def.getUrl())) {
            throw fieldInvalid(at + ".url is required for HTTP-type services");
        }
        if (def.getServerConfig() == null || def.getServerConfig().isEmpty()) {
            throw fieldInvalid(at + ".server_config is required");
        }
    }

    private McpServiceEntity createEntityFromDefinition(McpTransferServiceDefinition def, String tenantId,
        String projectId, String workspaceId, Set<String> usedNames) {
        McpServiceEntity entity = new McpServiceEntity();
        entity.setId(CommonUtil.getUUID());
        entity.setName(allocateName(def.getName(), usedNames));
        entity.setNameEn(StringUtils.isBlank(def.getNameEn()) ? null
            : allocateName(def.getNameEn(), usedNames));
        entity.setDescription(def.getDescription());
        entity.setDescriptionEn(def.getDescriptionEn());
        entity.setOrgType(normalizeOrgType(def.getOrgType()));
        entity.setNodeType("Mcp"); // NOT NULL 列：普通 MCP 服务统一为 Mcp
        entity.setDeployType(def.getDeployType());
        entity.setFcInstanceUrl(def.getUrl());
        entity.setTenantId(tenantId);
        entity.setProjectId(projectId);
        entity.setWorkspaceId(workspaceId);
        entity.setDeptCode(CommonUtil.getDeptCode());
        entity.setCreatedDate(new Timestamp(System.currentTimeMillis()));
        entity.setLastUpdatedDate(new Timestamp(System.currentTimeMillis()));
        entity.setDeleted(false);

        // 正式 tools 初始化空：源快照留在任务项作为只读参考（L2 §3.3）
        entity.setTools("[]");
        entity.setFcInstanceStatus(EnumMcpStatus.CREATING_STACK.getValue());
        entity.setUniqueCode(CommonUtil.getUUID());
        entity.setVisibility("workspace");
        entity.setIsShare(0);
        entity.setOrigin(0);
        entity.setServerId("1");

        // server_config 重新加密（目标租户）；鉴权不持久化源值
        String configJson = McpJsonUtils.toJson(def.getServerConfig());
        entity.setServerConfig(encryptionAdapter.encrypt(configJson, tenantId));
        return entity;
    }

    /**
     * 名称避让（2026-11-21 用户裁定：纯数字后缀，不带"导入"字样）：
     * 原名未被占用时直接沿用；冲突时追加 -1、-2 递增直到唯一。
     * 先截断基础名称保留完整数字后缀（name 列 64 上限）；大小写不敏感。
     */
    static String allocateName(String base, Set<String> used) {
        String candidate = base;
        int n = 0;
        while (used.contains(candidate.toLowerCase())) {
            n++;
            String nSuffix = "-" + n;
            String truncated = base.length() > NAME_MAX - nSuffix.length()
                ? base.substring(0, NAME_MAX - nSuffix.length()) : base;
            candidate = truncated + nSuffix;
        }
        used.add(candidate.toLowerCase());
        return candidate;
    }

    private Set<String> loadWorkspaceNames(String tenantId, String workspaceId) {
        Set<String> names = new HashSet<>();
        // 软删实例不占名（列表页同样不展示）：删除 Foo 后导入 Foo 应沿用原名而非 Foo-1
        List<McpServiceEntity> all = serviceDao.listMcpServiceByTenant(tenantId, workspaceId)
            .stream().filter(entity -> !Boolean.TRUE.equals(entity.getDeleted())).toList();
        for (McpServiceEntity entity : all) {
            if (entity.getName() != null) {
                names.add(entity.getName().toLowerCase());
            }
            if (entity.getNameEn() != null) {
                names.add(entity.getNameEn().toLowerCase());
            }
        }
        return names;
    }

    private List<Map<String, Object>> parseToolsSnapshot(String tools) {
        if (StringUtils.isBlank(tools)) {
            return List.of();
        }
        try {
            List<Map<String, Object>> parsed = McpJsonUtils.fromJson(tools, new com.fasterxml.jackson.core.type.TypeReference<List<Map<String, Object>>>() {});
            return parsed != null ? parsed : List.of();
        } catch (Exception e) {
            return List.of();
        }
    }

    private String normalizeOrgType(String orgType) {
        if (orgType == null) {
            return null;
        }
        if ("streamable_http".equalsIgnoreCase(orgType)) {
            return "STREAMABLE_HTTP";
        }
        return orgType.toUpperCase();
    }

    private AgentStudioException fieldInvalid(String reason) {
        return new AgentStudioException(StudioError.MCP_TRANSFER_FIELD_INVALID, reason);
    }

    private McpTransferOperationResp buildOperationResp(McpOperationEntity operation,
        List<McpOperationItemEntity> items) {
        McpTransferOperationResp resp = new McpTransferOperationResp();
        resp.setOperationId(operation.getId());
        resp.setOperationType(operation.getOperationType());
        resp.setStatus(operation.getStatus());
        resp.setTotal(operation.getTotal());
        resp.setCreatedCount(operation.getCreatedCount());
        resp.setSuccessCount(operation.getSuccessCount());
        resp.setFailedCount(operation.getFailedCount());
        return resp;
    }
}

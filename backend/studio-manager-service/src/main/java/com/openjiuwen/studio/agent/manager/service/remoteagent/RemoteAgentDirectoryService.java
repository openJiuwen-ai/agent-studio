/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.service.remoteagent;

import com.alibaba.fastjson.JSON;
import com.alibaba.fastjson.TypeReference;
import com.openjiuwen.studio.agent.agentbase.utils.SSRFValidator;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.foundation.base.exception.AgentBaseException;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryItemDto;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryResp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionReq;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionResp;
import com.openjiuwen.studio.agent.manager.service.IRemoteAgentDirectoryService;

import lombok.extern.slf4j.Slf4j;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;

import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;

import java.io.IOException;
import java.net.URI;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * 远程Agent目录服务实现
 * <p>
 * 内部转查RDC D3/D1（本期携带统一租户头——实现事实引用，不构成对外契约）。
 * 对外契约：返回平台内全部可调用Agent，全量可见，不含物理地址，不含租户字段。
 */
@Slf4j
@Service
public class RemoteAgentDirectoryService implements IRemoteAgentDirectoryService {

    @Value("${studio.remote-agent.rdc.enabled:false}")
    private boolean rdcEnabled;

    @Value("${studio.remote-agent.rdc.endpoint:}")
    private String rdcEndpoint;

    @Value("${studio.remote-agent.rdc.tenant-id:default}")
    private String rdcTenantId;

    @Value("${studio.remote-agent.rdc.timeout-ms:5000}")
    private int rdcTimeoutMs;

    /** 目录健康实例数检查的总等待预算；超时未完成的智能体健康状态按"未知"返回（healthyInstances=null） */
    @Value("${studio.remote-agent.rdc.health-check-timeout-ms:5000}")
    private int healthCheckTimeoutMs;

    @Value("${studio.remote-agent.rdc.credential-ref:}")
    private String rdcCredentialRef;

    /** 访问 RDC 的客户端：RDC 地址由运维配置，保留默认的自动重定向 */
    private OkHttpClient httpClient;

    /** 直连模式测试连接专用客户端：关闭自动重定向，避免 30x 把已通过内网校验的请求带到其他目标 */
    private OkHttpClient directHttpClient;

    /** 目录健康实例数并行探测线程池（避免逐个智能体串行探测） */
    private ExecutorService healthCheckExecutor;

    @PostConstruct
    public void init() {
        if (rdcEndpoint != null) {
            // 去除配置末尾的 "/"，避免拼接路径出现双斜杠
            rdcEndpoint = rdcEndpoint.replaceAll("/+$", "");
        }
        // RDC 地址由运维配置，可能位于会做 301/302 跳转的网关之后，保留默认的自动重定向。
        // 直连模式请求的是用户填写的地址：从同一客户端派生一个关闭重定向的实例（共享连接池），
        // 避免 30x 把已通过内网校验的请求带到其他目标
        httpClient = new OkHttpClient.Builder()
            .connectTimeout(rdcTimeoutMs, TimeUnit.MILLISECONDS)
            .readTimeout(rdcTimeoutMs, TimeUnit.MILLISECONDS)
            .build();
        directHttpClient = httpClient.newBuilder()
            .followRedirects(false)
            .followSslRedirects(false)
            .build();
        healthCheckExecutor = Executors.newFixedThreadPool(8, r -> {
            Thread t = new Thread(r, "remote-agent-health-check");
            t.setDaemon(true);
            return t;
        });
    }

    @PreDestroy
    public void destroy() {
        if (healthCheckExecutor != null) {
            healthCheckExecutor.shutdown();
        }
    }

    @Override
    public RemoteAgentDirectoryResp listDirectory(String projectId, String workspaceId) {
        RemoteAgentDirectoryResp resp = new RemoteAgentDirectoryResp();
        resp.setRdcAvailable(rdcEnabled);

        if (!rdcEnabled) {
            resp.setAgents(Collections.emptyList());
            resp.setTotal(0L);
            return resp;
        }

        try {
            // 1. 调RDC D3: GET /v2/agents (携带X-Tenant-ID)
            List<Map<String, Object>> agents = queryRdcAgents();

            // 2. 并行调D1: GET /v2/agents/{agentId}/instances 取健康实例数
            //    （逐个串行探测会随智能体数量线性变慢，每个请求最长耗时 rdcTimeoutMs）
            Map<String, CompletableFuture<Integer>> healthFutures = new HashMap<>();
            for (Map<String, Object> agent : agents) {
                String agentId = (String) agent.get("agentId");
                healthFutures.put(agentId,
                    CompletableFuture.supplyAsync(() -> queryHealthyInstances(agentId), healthCheckExecutor));
            }

            // 健康实例数只是目录的辅助信息：限定总等待时间，避免 RDC 实例接口挂起时拖住整个目录查询
            awaitHealthChecks(healthFutures);

            List<RemoteAgentDirectoryItemDto> items = new ArrayList<>();

            for (Map<String, Object> agent : agents) {
                RemoteAgentDirectoryItemDto item = new RemoteAgentDirectoryItemDto();
                String agentId = (String) agent.get("agentId");
                item.setAgentId(agentId);

                // 从card中提取元数据
                Map<String, Object> card = (Map<String, Object>) agent.get("card");
                if (card != null) {
                    item.setName((String) card.getOrDefault("name", agentId));
                    item.setDescription((String) card.get("description"));
                    item.setCardVersion((String) card.get("version"));
                    item.setSkills(extractSkillNames(card));
                }

                // 调D1: GET /v2/agents/{agentId}/instances 取健康实例数（未在预算内完成的按"未知"处理，不与真实的 0 个实例混淆）
                Integer healthyCount = healthyCountOrUnknown(healthFutures.get(agentId));
                item.setHealthyInstances(healthyCount);

                // 状态标识
                if (healthyCount == null) {
                    item.setStatus("health_check_unknown");
                } else if (healthyCount > 0) {
                    item.setStatus("online");
                } else {
                    item.setStatus("no_instances");
                }

                // 版本标签（从card或instances中提取）
                item.setVersionLabels(extractVersionLabels(agent));

                items.add(item);
            }

            resp.setAgents(items);
            resp.setTotal((long) items.size());
        } catch (Exception e) {
            // RDC 查询失败时标记为不可用，避免前端把"服务异常"误展示为"暂无智能体"
            log.error("listDirectory failed", e);
            resp.setRdcAvailable(false);
            resp.setAgents(Collections.emptyList());
            resp.setTotal(0L);
        }

        return resp;
    }

    @Override
    public RemoteAgentTestConnectionResp testConnection(String projectId, String workspaceId,
        RemoteAgentTestConnectionReq request) {
        String mode = request.getAddressingMode();

        if ("direct".equals(mode)) {
            return testDirectConnection(request.getDirect());
        } else if ("rdc_card".equals(mode)) {
            return testRdcCardConnection(request.getRdcCard());
        } else {
            RemoteAgentTestConnectionResp resp = new RemoteAgentTestConnectionResp();
            resp.setSuccess(false);
            resp.setReason("invalid_addressing_mode");
            return resp;
        }
    }

    /**
     * 直连模式测试连接：拉取对端agent-card验证可达+鉴权
     */
    private RemoteAgentTestConnectionResp testDirectConnection(Map<String, Object> directConfig) {
        RemoteAgentTestConnectionResp resp = new RemoteAgentTestConnectionResp();
        if (directConfig == null) {
            resp.setSuccess(false);
            resp.setReason("missing_direct_config");
            return resp;
        }

        String endpoint = (String) directConfig.get("endpoint");
        if (endpoint == null || endpoint.isEmpty()) {
            resp.setSuccess(false);
            resp.setReason("missing_endpoint");
            return resp;
        }

        // 构建agent-card URL
        String cardUrl = endpoint.replaceAll("/+$", "") + "/.well-known/agent-card.json";

        Request.Builder reqBuilder;
        try {
            // 服务端发起请求前必须做SSRF校验，禁止借测试连接探测内网
            SSRFValidator.checkSSRF(cardUrl);
            reqBuilder = new Request.Builder().url(cardUrl).get();
        } catch (AgentBaseException | IllegalArgumentException e) {
            // 不打印 endpoint，避免 URL 中可能携带的凭证泄漏到日志
            log.warn("testDirectConnection rejected endpoint: {}", e.getClass().getSimpleName());
            resp.setSuccess(false);
            resp.setReason("invalid_endpoint");
            return resp;
        }

        // 直连模式的 credential_ref 是运行时全局变量名，服务端无法解析，
        // 因此 api_key / bearer 只验证可达性、不发送凭证；401/403 视为可达且需要鉴权，由前端提示凭证在运行时解析
        boolean authByRuntime = false;
        Map<String, Object> auth = (Map<String, Object>) directConfig.get("auth");
        if (auth != null) {
            String authType = (String) auth.get("type");
            authByRuntime = "bearer".equals(authType) || "api_key".equals(authType);
        }

        long startTime = System.currentTimeMillis();
        try (Response response = directHttpClient.newCall(reqBuilder.build()).execute()) {
            long latency = System.currentTimeMillis() - startTime;

            if (!response.isSuccessful()) {
                if (authByRuntime && (response.code() == 401 || response.code() == 403)) {
                    resp.setSuccess(true);
                    resp.setAuthVerified(false);
                    resp.setLatencyMs(latency);
                    return resp;
                }
                resp.setSuccess(false);
                if (response.code() == 401) {
                    resp.setReason("auth_failed");
                } else if (response.code() == 404) {
                    resp.setReason("not_a2a_endpoint");
                } else if (response.code() >= 300 && response.code() < 400) {
                    // 客户端已禁用重定向，3xx 不跟随，按非 A2A 端点处理
                    resp.setReason("not_a2a_endpoint");
                } else {
                    resp.setReason("unreachable");
                }
                return resp;
            }

            // 解析agent-card：空响应、非 JSON（如反向代理默认页）或字段类型不符都说明目标不是 A2A 端点，
            // 按业务失败返回，不让解析异常穿透到全局异常处理器变成 400/500
            resp.setLatencyMs(latency);
            Map<String, Object> card = null;
            String agentName = null;
            List<String> skills = null;
            try {
                String body = response.body() != null ? response.body().string() : null;
                card = body == null ? null : JSON.parseObject(body, new TypeReference<Map<String, Object>>() {});
                if (card != null) {
                    agentName = (String) card.getOrDefault("name", "Unknown");
                    skills = extractSkillNames(card);
                }
            } catch (RuntimeException e) {
                log.warn("testDirectConnection got invalid agent card, host={}, error={}",
                    endpointHost(endpoint), e.getClass().getSimpleName());
                card = null;
            }
            if (card == null) {
                resp.setSuccess(false);
                resp.setReason("not_a2a_endpoint");
                return resp;
            }

            resp.setSuccess(true);
            if (authByRuntime) {
                resp.setAuthVerified(false);
            }
            resp.setAgentName(agentName);
            resp.setSkills(skills);

            return resp;
        } catch (IOException e) {
            // endpoint 可能携带 userinfo/token/query 等凭证，日志只记录脱敏后的 host 与异常类型
            log.error("testDirectConnection failed, host={}, error={}",
                endpointHost(endpoint), e.getClass().getSimpleName());
            resp.setSuccess(false);
            resp.setReason("unreachable");
            return resp;
        }
    }

    /**
     * 提取 endpoint 的 host 用于日志，避免凭证泄漏
     */
    private static String endpointHost(String endpoint) {
        try {
            String host = URI.create(endpoint).getHost();
            return host != null ? host : "unknown";
        } catch (IllegalArgumentException e) {
            return "invalid";
        }
    }

    /**
     * 选卡模式测试连接：验证card存在且有健康实例
     */
    private RemoteAgentTestConnectionResp testRdcCardConnection(Map<String, Object> rdcCardConfig) {
        RemoteAgentTestConnectionResp resp = new RemoteAgentTestConnectionResp();
        if (!rdcEnabled) {
            resp.setSuccess(false);
            resp.setReason("rdc_not_configured");
            return resp;
        }

        if (rdcCardConfig == null) {
            resp.setSuccess(false);
            resp.setReason("missing_rdc_card_config");
            return resp;
        }

        String agentId = (String) rdcCardConfig.get("agent_id");
        if (agentId == null || agentId.isEmpty()) {
            resp.setSuccess(false);
            resp.setReason("missing_agent_id");
            return resp;
        }

        try {
            // 调D2: GET /v2/agents/{agentId}/card 验证card存在
            Map<String, Object> card = queryRdcAgentCard(agentId);
            if (card == null) {
                resp.setSuccess(false);
                resp.setReason("card_not_found");
                return resp;
            }

            // 调D1: GET /v2/agents/{agentId}/instances 验证有健康实例
            int healthyCount = queryHealthyInstances(agentId);
            if (healthyCount <= 0) {
                resp.setSuccess(false);
                resp.setReason("no_healthy_instance");
                return resp;
            }

            resp.setSuccess(true);
            resp.setAgentName((String) card.getOrDefault("name", agentId));
            resp.setHealthyInstances(healthyCount);
            resp.setSkills(extractSkillNames(card));

            return resp;
        } catch (Exception e) {
            log.error("testRdcCardConnection failed, agentId={}", agentId, e);
            resp.setSuccess(false);
            resp.setReason("rdc_unavailable");
            return resp;
        }
    }

    // ===== RDC HTTP 调用（实现事实引用，不构成对外契约）=====

    /**
     * RDC D3: GET /v2/agents — 查询全部Agent列表
     */
    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> queryRdcAgents() throws IOException {
        String url = rdcEndpoint + "/v2/agents?limit=100";
        Request request = buildRdcGetRequest(url);
        try (Response response = httpClient.newCall(request).execute()) {
            if (!response.isSuccessful()) {
                // 不打印 url，避免 RDC 地址中可能携带的凭证泄漏
                throw new IOException("RDC D3 query failed, status=" + response.code());
            }
            String body = response.body() != null ? response.body().string() : "{}";
            Map<String, Object> result = JSON.parseObject(body, new TypeReference<Map<String, Object>>() {});
            return (List<Map<String, Object>>) result.getOrDefault("agents", Collections.emptyList());
        }
    }

    /**
     * RDC D2: GET /v2/agents/{agentId}/card — 查询Agent Card
     */
    private Map<String, Object> queryRdcAgentCard(String agentId) throws IOException {
        String url = rdcEndpoint + "/v2/agents/" + agentId + "/card";
        Request request = buildRdcGetRequest(url);
        try (Response response = httpClient.newCall(request).execute()) {
            if (!response.isSuccessful()) {
                return null;
            }
            String body = response.body() != null ? response.body().string() : "{}";
            return JSON.parseObject(body, new TypeReference<Map<String, Object>>() {});
        }
    }

    /**
     * RDC D1: GET /v2/agents/{agentId}/instances — 查询健康实例数
     */
    @SuppressWarnings("unchecked")
    private int queryHealthyInstances(String agentId) {
        try {
            String url = rdcEndpoint + "/v2/agents/" + agentId + "/instances";
            Request request = buildRdcGetRequest(url);
            try (Response response = httpClient.newCall(request).execute()) {
                if (!response.isSuccessful()) {
                    return 0;
                }
                String body = response.body() != null ? response.body().string() : "{}";
                Map<String, Object> result = JSON.parseObject(body, new TypeReference<Map<String, Object>>() {});
                List<Map<String, Object>> instances =
                    (List<Map<String, Object>>) result.getOrDefault("instances", Collections.emptyList());
                // 统计健康实例
                int healthy = 0;
                for (Map<String, Object> instance : instances) {
                    String health = (String) instance.getOrDefault("health", "");
                    if ("ONLINE".equalsIgnoreCase(health) || "HEALTHY".equalsIgnoreCase(health)) {
                        healthy++;
                    }
                }
                return healthy;
            }
        } catch (Exception e) {
            log.error("queryHealthyInstances failed, agentId={}", agentId, e);
            return 0;
        }
    }

    private Request buildRdcGetRequest(String url) {
        Request.Builder builder = new Request.Builder().url(url).get()
            .header("X-Tenant-ID", rdcTenantId);
        // 网关统一鉴权凭证
        String credential = resolveCredential(rdcCredentialRef);
        if (credential != null && !credential.isEmpty()) {
            builder.header("Authorization", "Bearer " + credential);
        }
        return builder.build();
    }

    /**
     * 解析 RDC 网关鉴权凭证。rdcCredentialRef 为服务端配置项，一期简化为直接作为凭证值；
     * 直连模式的 credential_ref 是运行时全局变量名，不在此解析（见 testDirectConnection）
     */
    private String resolveCredential(String credentialRef) {
        if (credentialRef == null || credentialRef.isEmpty()) {
            return null;
        }
        // TODO: 接入凭证中心，根据credentialRef解析实际凭证值
        return credentialRef;
    }

    /**
     * 从Agent信息中提取版本标签
     */
    @SuppressWarnings("unchecked")
    private List<String> extractVersionLabels(Map<String, Object> agent) {
        List<String> labels = new ArrayList<>();
        Map<String, Object> card = (Map<String, Object>) agent.get("card");
        if (card != null) {
            // 从card中提取版本标签信息
            Object versionLabels = card.get("versionLabels");
            if (versionLabels instanceof List) {
                for (Object label : (List<?>) versionLabels) {
                    labels.add(String.valueOf(label));
                }
            }
        }
        return labels;
    }

    /**
     * 等待全部健康检查完成，总等待时间不超过 healthCheckTimeoutMs。
     * 超时后不再等待（线程池中的请求会在自身超时后结束），未完成的智能体健康状态按"未知"返回。
     */
    private void awaitHealthChecks(Map<String, CompletableFuture<Integer>> healthFutures) {
        if (healthFutures.isEmpty()) {
            return;
        }
        CompletableFuture<?>[] futures = healthFutures.values().toArray(new CompletableFuture<?>[0]);
        try {
            CompletableFuture.allOf(futures).get(healthCheckTimeoutMs, TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            long pending = healthFutures.values().stream().filter(f -> !f.isDone()).count();
            log.warn("listDirectory health check timed out after {}ms, pending={}", healthCheckTimeoutMs, pending);
            healthFutures.values().forEach(f -> f.cancel(true));
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            healthFutures.values().forEach(f -> f.cancel(true));
        } catch (ExecutionException e) {
            // queryHealthyInstances 内部已吞并所有异常，此处仅作防御
            log.warn("listDirectory health check failed", e.getCause());
        }
    }

    /** 读取健康检查结果；未完成、已取消或异常结束的返回 null，表示健康状态未知 */
    private static Integer healthyCountOrUnknown(CompletableFuture<Integer> future) {
        if (future == null || !future.isDone() || future.isCompletedExceptionally()) {
            return null;
        }
        return future.getNow(null);
    }

    /** 提取 agent card 中的技能名列表；无 skills 字段时返回 null */
    private static List<String> extractSkillNames(Map<String, Object> card) {
        Object skills = card.get("skills");
        if (!(skills instanceof List)) {
            return null;
        }
        List<String> skillNames = new ArrayList<>();
        for (Object skill : (List<?>) skills) {
            if (skill instanceof Map) {
                skillNames.add((String) ((Map<?, ?>) skill).get("name"));
            } else {
                skillNames.add(String.valueOf(skill));
            }
        }
        return skillNames;
    }
}

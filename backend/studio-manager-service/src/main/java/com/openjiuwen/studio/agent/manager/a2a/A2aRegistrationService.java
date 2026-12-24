/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.a2a;

import com.alibaba.fastjson2.JSON;
import com.alibaba.fastjson2.JSONObject;
import com.openjiuwen.studio.agent.common.a2a.dto.AgentCardDto;
import com.openjiuwen.studio.agent.common.a2a.enums.RegistrationStatus;
import com.openjiuwen.studio.agent.common.config.RdcProperties;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.entity.Agent;
import com.openjiuwen.studio.agent.manager.entity.AgentRdcRegistrationEntity;
import com.openjiuwen.studio.agent.manager.entity.WorkflowEntity;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.mapper.AgentRdcRegistrationMapper;
import com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper;
import com.openjiuwen.studio.agent.manager.rdc.RdcRegistrationClient;
import com.openjiuwen.studio.agent.manager.rdc.RdcRegistrationClient.HeartbeatStatus;

import jakarta.annotation.PreDestroy;
import lombok.extern.slf4j.Slf4j;

import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/**
 * A2A 注册编排服务
 *
 * <p>FEAT-131: 编排 Card 生成 → RDC 注册/注销 → 状态持久化</p>
 * <p>注册失败不阻断发布，挂"注册异常"角标 + 重试入口</p>
 */
@Slf4j
@Service
public class A2aRegistrationService {

    private static final String AGENT_CARD_REDIS_PREFIX = "a2a:agent-card:";
    private static final int AGENT_CARD_TTL_DAYS = 10;
    private static final long HEARTBEAT_TIMEOUT_SECONDS = 5;
    private static final int HEARTBEAT_POOL_SIZE = Math.max(2, Runtime.getRuntime().availableProcessors() / 2);
    private static final int HEARTBEAT_QUEUE_CAPACITY = 1000;
    // runtime 探活失败告警的最小间隔：宕机期间每 10s 一轮心跳，限频避免刷屏
    private static final long HEALTH_WARN_INTERVAL_MS = 60_000L;

    private final RdcProperties rdcProperties;
    private final RdcRegistrationClient rdcClient;
    private final AgentCardGenerator cardGenerator;
    private final AgentRdcRegistrationMapper registrationMapper;
    private final RedisClient redisClient;
    private final AgentMapper agentMapper;
    private final WorkflowMapper workflowMapper;
    // runtime 探活用 HTTP 客户端（进程级复用，连接超时与 healthTimeoutMs 对齐）
    private final HttpClient healthHttpClient;
    private volatile long lastHealthWarnMillis = 0L;
    private volatile long lastHealthConfigWarnMillis = 0L;

    // 有界队列 + 队列满时丢弃：RDC 不可达时每个心跳会阻塞到 HTTP 超时，若使用无界队列，
    // 每 10s 提交的新批次会持续积压，心跳延迟超过 RDC TTL 后引发批量过期重注册；
    // 丢弃一次心跳不影响正确性，下个调度周期会重新提交
    private final ExecutorService heartbeatExecutor = new ThreadPoolExecutor(
        HEARTBEAT_POOL_SIZE, HEARTBEAT_POOL_SIZE,
        0L, TimeUnit.MILLISECONDS,
        new ArrayBlockingQueue<>(HEARTBEAT_QUEUE_CAPACITY),
        r -> { Thread t = new Thread(r, "a2a-heartbeat"); t.setDaemon(true); return t; },
        new ThreadPoolExecutor.DiscardPolicy()
    );

    // 发布/下线后的注册钩子专用线程池：RDC 不可达时单次调用最长阻塞到 HTTP 超时，
    // 不与公共 ForkJoinPool（commonPool）混用，避免拖慢其他异步任务。
    // 钩子在 afterCommit 回调中提交，队列满时只记录告警、不抛异常，避免已提交的事务对用户表现为失败
    private static final int HOOK_POOL_SIZE = 2;
    private static final int HOOK_QUEUE_CAPACITY = 1000;
    private final ExecutorService hookExecutor = new ThreadPoolExecutor(
        HOOK_POOL_SIZE, HOOK_POOL_SIZE,
        0L, TimeUnit.MILLISECONDS,
        new ArrayBlockingQueue<>(HOOK_QUEUE_CAPACITY),
        r -> { Thread t = new Thread(r, "a2a-hook"); t.setDaemon(true); return t; },
        (r, executor) -> log.warn("A2A hook queue full ({}), hook dropped", HOOK_QUEUE_CAPACITY)
    );

    private final ConcurrentHashMap<String, Integer> heartbeatFailureCount = new ConcurrentHashMap<>();

    public A2aRegistrationService(RdcProperties rdcProperties,
                                  RdcRegistrationClient rdcClient,
                                  AgentCardGenerator cardGenerator,
                                  AgentRdcRegistrationMapper registrationMapper,
                                  RedisClient redisClient,
                                  AgentMapper agentMapper,
                                  WorkflowMapper workflowMapper) {
        this.rdcProperties = rdcProperties;
        this.rdcClient = rdcClient;
        this.cardGenerator = cardGenerator;
        this.registrationMapper = registrationMapper;
        this.redisClient = redisClient;
        this.agentMapper = agentMapper;
        this.workflowMapper = workflowMapper;
        this.healthHttpClient = HttpClient.newBuilder()
            .connectTimeout(Duration.ofMillis(Math.max(1, rdcProperties.getHealthTimeoutMs())))
            .build();
    }

    /**
     * 在专用线程池中异步执行 A2A 注册/注销钩子
     *
     * <p>供发布/下线等业务入口在事务提交后调用，替代 CompletableFuture.runAsync 的公共池。</p>
     *
     * @param task 钩子任务
     * @return 钩子对应的 Future；队列满时任务被丢弃并记录告警，此时 Future 不会完成，调用方不应阻塞等待
     */
    public CompletableFuture<Void> runHookAsync(Runnable task) {
        return CompletableFuture.runAsync(task, hookExecutor);
    }

    /**
     * 发布后注册到 RDC（A1）
     *
     * <p>注册失败不阻断发布。失败时标记 REGISTRATION_FAILED，可重试。</p>
     *
     * @param agentId 应用 ID
     * @param description 应用描述
     * @param version 发布版本号
     * @param appType 应用类型
     */
    public void registerOnPublish(String agentId, String description, String version, String appType) {
        if (!rdcProperties.isEnabled()) {
            log.info("A2A registration disabled, skip for agent: {}", agentId);
            return;
        }

        // 检查应用类型是否支持 A2A
        if (!cardGenerator.isSupportedAppType(appType)) {
            log.info("App type {} not supported for A2A, agentId={}, marking NOT_SUPPORTED", appType, agentId);
            upsertRegistration(agentId, null, RegistrationStatus.NOT_SUPPORTED, null, "A1");
            return;
        }

        // 生成 Agent Card
        AgentCardDto card = cardGenerator.generate(agentId, description, version, appType);
        if (card == null) {
            upsertRegistration(agentId, null, RegistrationStatus.NOT_SUPPORTED, null, "A1");
            return;
        }
        String cardJson = cardGenerator.toJson(card);

        // 调用 RDC A1 注册
        String instanceId = rdcClient.register(agentId, cardJson);

        if (instanceId != null) {
            // 注册成功
            upsertRegistration(agentId, instanceId, RegistrationStatus.REGISTERED, cardJson, "A1");
            // 写入 Redis 供 runtime 读取 Card
            redisClient.setRaw(AGENT_CARD_REDIS_PREFIX + agentId, cardJson, Duration.ofDays(AGENT_CARD_TTL_DAYS));
            log.info("A2A registration success, agentId={}, instanceId={}", agentId, instanceId);
        } else {
            // 注册失败，不阻断发布
            upsertRegistration(agentId, null, RegistrationStatus.REGISTRATION_FAILED, cardJson, "A1");
            log.warn("A2A registration failed (non-blocking), agentId={}, publish continues", agentId);
        }
    }

    /**
     * A2 心跳保活：每 10 秒为所有已注册实例并发发送心跳
     *
     * <p>RDC PostgreSQL 后端不支持 STATIC 免心跳，必须定期续命 TTL。</p>
     * <p>使用专用线程池并发发送，单个实例超时（5s）不阻塞其他实例；
     * 提交后立即返回，不阻塞调度器。</p>
     */
    @Scheduled(fixedDelay = 10000)
    public void heartbeatAll() {
        if (!rdcProperties.isEnabled()) {
            return;
        }
        // 探活是同步 HTTP 调用（最长 health-timeout-ms），与心跳派发一起放到 heartbeatExecutor，
        // 不占用 Spring 默认单线程调度器，避免 runtime 不可达时拖延其他 @Scheduled 任务
        CompletableFuture.runAsync(this::heartbeatIfRuntimeHealthy, heartbeatExecutor)
            .exceptionally(ex -> {
                log.warn("A2A heartbeat round failed: {}", ex.toString());
                return null;
            });
    }

    /**
     * 探活通过后向 heartbeatExecutor 派发各实例心跳
     *
     * <p>同步执行，供 {@link #heartbeatAll()} 异步调用，单测也可直接调用验证。</p>
     */
    void heartbeatIfRuntimeHealthy() {
        if (!isRuntimeHealthy()) {
            return;
        }
        List<AgentRdcRegistrationEntity> registered = registrationMapper.selectByStatus(RegistrationStatus.REGISTERED);
        if (registered == null || registered.isEmpty()) {
            return;
        }
        registered.stream()
            .filter(entity -> entity.getInstanceId() != null && !entity.getInstanceId().isBlank())
            .forEach(entity -> CompletableFuture.runAsync(() -> heartbeatSingle(entity), heartbeatExecutor)
                .orTimeout(HEARTBEAT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .exceptionally(ex -> {
                    log.warn("Heartbeat timed out or errored for agentId={}, instanceId={}: {}",
                        entity.getAgentId(), entity.getInstanceId(), ex.getMessage());
                    return null;
                }));
    }

    /**
     * 心跳前探测 runtime 是否存活
     *
     * <p>runtime 宕机后 manager 仍在续期，RDC 侧实例一直显示健康，调用方持续拿到不可达的地址。
     * 探活失败（连接失败 / 超时 / 非 2xx 且非 404）时跳过本轮心跳，实例 TTL 到期后由 RDC 自动下线；
     * runtime 恢复后心跳续跑，若实例已过期则返回 404 走重注册分支自愈。
     * 404 说明主机可达但路径不存在，视为探活地址配置错误（如误配到只放行 /a2a 路径的 adapter 端口）：
     * 告警但不阻断心跳，避免配置错误导致全部实例在 RDC 侧 TTL 过期下线。
     * 未配置 {@code rdc.runtime-health-url} 时不探活，保持原有行为。</p>
     *
     * @return runtime 存活（或未配置探活 / 探活地址配置错误）返回 true
     */
    private boolean isRuntimeHealthy() {
        String healthUrl = rdcProperties.getRuntimeHealthUrl();
        if (healthUrl == null || healthUrl.isBlank()) {
            return true;
        }
        int timeoutMs = rdcProperties.getHealthTimeoutMs();
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(healthUrl))
                .timeout(Duration.ofMillis(timeoutMs))
                .GET()
                .build();
            HttpResponse<Void> response = healthHttpClient.send(request, HttpResponse.BodyHandlers.discarding());
            if (response.statusCode() >= 200 && response.statusCode() < 300) {
                return true;
            }
            if (response.statusCode() == 404) {
                warnRuntimeHealthMisconfigured();
                return true;
            }
            warnRuntimeUnhealthy("HTTP " + response.statusCode());
            return false;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            warnRuntimeUnhealthy(e.toString());
            return false;
        } catch (Exception e) {
            warnRuntimeUnhealthy(e.toString());
            return false;
        }
    }

    /**
     * 探活地址配置错误（404）告警限频输出
     */
    private void warnRuntimeHealthMisconfigured() {
        long now = System.currentTimeMillis();
        if (now - lastHealthConfigWarnMillis >= HEALTH_WARN_INTERVAL_MS) {
            lastHealthConfigWarnMillis = now;
            log.error("A2A runtime health url returned 404, treated as misconfiguration and keep heartbeat; "
                + "rdc.runtime-health-url should point to the runtime main port, e.g. "
                + "http://studio-runtime:31014/v1/health (31016 is the A2A adapter port, /v1/health is not served there)");
        }
    }

    /**
     * 探活失败告警限频输出
     */
    private void warnRuntimeUnhealthy(String reason) {
        long now = System.currentTimeMillis();
        if (now - lastHealthWarnMillis >= HEALTH_WARN_INTERVAL_MS) {
            lastHealthWarnMillis = now;
            log.warn("A2A runtime health check failed ({}), skip this heartbeat round", reason);
        }
    }

    /**
     * 单实例心跳：区分 404（实例不存在）和瞬时错误
     *
     * <p>NOT_FOUND（404）：RDC 可达但实例已被清除（TTL 过期），立即标记 REGISTRATION_FAILED 并触发自动重新注册。</p>
     * <p>ERROR（瞬时错误，RDC 不可达/超时）：只累计失败次数并记录日志，不降级状态、不触发重注册。
     * 此刻重注册必然失败，且失败后记录会卡在 REGISTRATION_FAILED（心跳只扫描 REGISTERED，无法自愈）。
     * 保持 REGISTERED 让心跳续跑：RDC 恢复后 TTL 未过期则心跳直接成功，已过期则返回 404 走重注册分支，形成自愈闭环。</p>
     */
    private void heartbeatSingle(AgentRdcRegistrationEntity entity) {
        String agentId = entity.getAgentId();
        String instanceId = entity.getInstanceId();
        HeartbeatStatus status = rdcClient.heartbeat(agentId, instanceId);

        switch (status) {
            case SUCCESS:
                heartbeatFailureCount.remove(agentId);
                refreshAgentCardTtl(entity);
                break;
            case NOT_FOUND:
                heartbeatFailureCount.remove(agentId);
                entity.setStatus(RegistrationStatus.REGISTRATION_FAILED);
                entity.setUpdatedOn(new java.util.Date());
                registrationMapper.updateStatusByAgentId(entity);
                log.warn("Heartbeat NOT_FOUND for agentId={}, instanceId={}, triggering auto re-registration",
                    agentId, instanceId);
                reRegister(agentId, entity.getAgentCardJson());
                break;
            case ERROR:
                // 瞬时错误只累计计数，不降级状态、不重注册（RDC 不可达时重注册必败，且会卡死在 REGISTRATION_FAILED）；
                // 保持 REGISTERED 让心跳续跑，RDC 恢复后由 TTL 过期触发的 404 分支完成重注册
                int count = heartbeatFailureCount.merge(agentId, 1, Integer::sum);
                log.warn("Heartbeat transient error for agentId={}, instanceId={}, consecutive failures={}",
                    agentId, instanceId, count);
                break;
            default:
                break;
        }
    }

    /**
     * 心跳成功时续期 Redis 中的 Agent Card。
     *
     * <p>Agent Card 仅在注册时写入并带 10 天 TTL；实例在 RDC 侧靠心跳长期存活，
     * 若不随心跳续期，长期在线的应用会在 RDC 仍为 REGISTERED 时 card 接口返回 404。</p>
     */
    private void refreshAgentCardTtl(AgentRdcRegistrationEntity entity) {
        String cardKey = AGENT_CARD_REDIS_PREFIX + entity.getAgentId();
        if (!redisClient.expire(cardKey, Duration.ofDays(AGENT_CARD_TTL_DAYS))
            && entity.getAgentCardJson() != null) {
            // 卡已过期（如心跳中断超过 TTL），用库中快照重建
            redisClient.setRaw(cardKey, entity.getAgentCardJson(), Duration.ofDays(AGENT_CARD_TTL_DAYS));
        }
    }

    /**
     * 下线/删除时注销（A3）
     *
     * <p>注销失败如实标记可重试，不静默掩盖。</p>
     *
     * @param agentId 应用 ID
     */
    public void deregisterOnOffline(String agentId) {
        if (!rdcProperties.isEnabled()) {
            log.info("A2A registration disabled, skip deregistration for agent: {}", agentId);
            return;
        }

        AgentRdcRegistrationEntity existing = registrationMapper.selectByAgentId(agentId);
        if (existing == null) {
            log.info("No registration record for agent: {}, skip deregistration", agentId);
            return;
        }

        // 清理心跳失败计数，避免 agent 重新发布后残留旧计数
        heartbeatFailureCount.remove(agentId);

        // 不支持的类型直接清理记录
        if (existing.getStatus() == RegistrationStatus.NOT_SUPPORTED) {
            registrationMapper.deleteByAgentId(agentId);
            redisClient.delete(AGENT_CARD_REDIS_PREFIX + agentId);
            return;
        }

        String instanceId = existing.getInstanceId();
        boolean success = rdcClient.deregister(agentId, instanceId);

        if (success) {
            registrationMapper.deleteByAgentId(agentId);
            redisClient.delete(AGENT_CARD_REDIS_PREFIX + agentId);
            log.info("A2A deregistration success, agentId={}", agentId);
        } else {
            // 注销失败，标记可重试
            existing.setStatus(RegistrationStatus.DEREGISTRATION_FAILED);
            existing.setUpdatedOn(new java.util.Date());
            registrationMapper.updateStatusByAgentId(existing);
            log.warn("A2A deregistration failed (marked for retry), agentId={}", agentId);
        }
    }

    /**
     * 重试注册
     *
     * @param projectId 项目 ID
     * @param agentId 应用 ID
     * @return true=重试成功
     */
    public boolean retryRegistration(String projectId, String agentId) {
        validateOwnership(projectId, agentId);
        AgentRdcRegistrationEntity existing = registrationMapper.selectByAgentId(agentId);
        if (existing == null) {
            log.warn("No registration record for retry, agentId={}", agentId);
            return false;
        }

        if (existing.getStatus() != RegistrationStatus.REGISTRATION_FAILED) {
            log.warn("Registration status is not REGISTRATION_FAILED, skip retry, agentId={}, status={}",
                agentId, existing.getStatus());
            return false;
        }

        String storedCardJson = existing.getAgentCardJson();
        if (storedCardJson == null || storedCardJson.isBlank()) {
            log.warn("No agent card json for retry, agentId={}", agentId);
            return false;
        }

        // 重新生成 Card，使用最新的 agent/workflow 元数据，避免使用过期 cardJson
        String cardJson = regenerateCard(agentId, storedCardJson);

        String instanceId = rdcClient.register(agentId, cardJson);
        if (instanceId != null) {
            existing.setInstanceId(instanceId);
            existing.setStatus(RegistrationStatus.REGISTERED);
            existing.setAgentCardJson(cardJson);
            existing.setUpdatedOn(new java.util.Date());
            registrationMapper.updateStatusByAgentId(existing);
            redisClient.setRaw(AGENT_CARD_REDIS_PREFIX + agentId, cardJson, Duration.ofDays(AGENT_CARD_TTL_DAYS));
            log.info("A2A retry registration success, agentId={}, instanceId={}", agentId, instanceId);
            return true;
        } else {
            log.warn("A2A retry registration failed, agentId={}", agentId);
            return false;
        }
    }

    /**
     * 重试注销
     *
     * @param projectId 项目 ID
     * @param agentId 应用 ID
     * @return true=重试成功
     */
    public boolean retryDeregistration(String projectId, String agentId) {
        validateOwnership(projectId, agentId);
        AgentRdcRegistrationEntity existing = registrationMapper.selectByAgentId(agentId);
        if (existing == null) {
            return true;
        }

        if (existing.getStatus() != RegistrationStatus.DEREGISTRATION_FAILED) {
            return false;
        }

        boolean success = rdcClient.deregister(agentId, existing.getInstanceId());
        if (success) {
            registrationMapper.deleteByAgentId(agentId);
            redisClient.delete(AGENT_CARD_REDIS_PREFIX + agentId);
            log.info("A2A retry deregistration success, agentId={}", agentId);
            return true;
        } else {
            log.warn("A2A retry deregistration failed, agentId={}", agentId);
            return false;
        }
    }

    /**
     * 查询注册状态
     *
     * <p>RDC 关闭时不维护注册记录，直接返回 null，避免列表页逐卡片查库。</p>
     *
     * @param projectId 项目 ID
     * @param agentId 应用 ID
     */
    public AgentRdcRegistrationEntity getRegistration(String projectId, String agentId) {
        if (!rdcProperties.isEnabled()) {
            return null;
        }
        validateOwnership(projectId, agentId);
        return registrationMapper.selectByAgentId(agentId);
    }

    /**
     * 校验 agent/workflow 是否属于指定 project，防止跨项目查询/操作
     *
     * <p>先查 t_agent 表，再查 t_workflow 表（工作流也走 A2A 注册流程）。</p>
     * <p>workspaceId 从请求上下文获取，对 agent 与工作流均进行工作区级隔离校验，
     * 防止同项目下其他工作空间的用户凭 agentId 读取注册状态或触发重试。</p>
     */
    private void validateOwnership(String projectId, String agentId) {
        String workspaceId = RequestContextUtils.getRequestWorkspaceId();
        // 先查 Agent 表（带工作区维度）
        if (agentMapper.selectByProjectIdAndWorkspaceId(projectId, workspaceId, agentId) != null) {
            return;
        }
        // 再查 Workflow 表
        WorkflowEntity wf = workflowMapper.selectByWorkflowId(projectId, workspaceId, agentId);
        if (wf != null) {
            return;
        }
        throw new AgentStudioException(StudioError.AGENT_NOT_EXIST_OR_NO_PERMISSION);
    }

    /**
     * 插入或更新注册记录
     */
    private void upsertRegistration(String agentId, String instanceId,
                                    RegistrationStatus status, String cardJson, String mode) {
        AgentRdcRegistrationEntity existing = registrationMapper.selectByAgentId(agentId);
        java.util.Date now = new java.util.Date();

        if (existing == null) {
            AgentRdcRegistrationEntity entity = new AgentRdcRegistrationEntity();
            entity.setId(UUID.randomUUID().toString());
            entity.setAgentId(agentId);
            entity.setInstanceId(instanceId);
            entity.setStatus(status);
            entity.setAgentCardJson(cardJson);
            entity.setRegistrationMode(mode);
            entity.setCreatedOn(now);
            entity.setUpdatedOn(now);
            registrationMapper.insert(entity);
        } else {
            existing.setInstanceId(instanceId);
            existing.setStatus(status);
            if (cardJson != null) {
                existing.setAgentCardJson(cardJson);
            }
            existing.setRegistrationMode(mode);
            existing.setUpdatedOn(now);
            registrationMapper.updateStatusByAgentId(existing);
        }
    }

    /**
     * 自动重新注册（心跳 404 或瞬时错误连续失败达到阈值时触发）：获取最新 agent/workflow 元数据后调用 registerOnPublish
     *
     * @param agentId 应用 ID
     * @param storedCardJson 存储的 Card JSON（用于提取 version 作为兜底）
     */
    private void reRegister(String agentId, String storedCardJson) {
        try {
            // 先查 Agent
            Agent agent = agentMapper.selectById(agentId);
            if (agent != null) {
                String version = extractVersionFromCardJson(storedCardJson);
                registerOnPublish(agentId, agent.getDescription(), version, agent.getType());
                log.info("Auto re-registration triggered for agent: {}", agentId);
                return;
            }
            // 再查 Workflow
            WorkflowEntity wf = workflowMapper.getWorkflowById(agentId);
            if (wf != null) {
                registerOnPublish(agentId, wf.getDescription(), wf.getLastVersionId(), wf.getWorkflowType());
                log.info("Auto re-registration triggered for workflow: {}", agentId);
                return;
            }
            // Agent/Workflow 实体均已不存在（可能已被删除/下线）：禁止用旧 cardJson 兜底注册，
            // 避免把已删除资产重新注册到 RDC；保留 REGISTRATION_FAILED 状态，走人工/后台恢复
            log.warn("Agent/workflow not found for re-registration, skip re-register, agentId={}", agentId);
        } catch (Exception e) {
            log.error("Auto re-registration failed for agentId={}: {}", agentId, e.getMessage());
        }
    }

    /**
     * 重新生成 Agent Card JSON，使用最新的 agent/workflow 元数据
     *
     * <p>优先使用 agent/workflow 实体的最新 description 和 type 生成 Card；
     * 若无法获取实体信息，回退到存储的 cardJson。</p>
     *
     * @param agentId 应用 ID
     * @param fallbackCardJson 兜底 Card JSON
     * @return 新生成的 Card JSON，或兜底 JSON
     */
    private String regenerateCard(String agentId, String fallbackCardJson) {
        try {
            // 先查 Agent
            Agent agent = agentMapper.selectById(agentId);
            if (agent != null) {
                String version = extractVersionFromCardJson(fallbackCardJson);
                AgentCardDto card = cardGenerator.generate(agentId, agent.getDescription(), version, agent.getType());
                if (card != null) {
                    return cardGenerator.toJson(card);
                }
            }
            // 再查 Workflow
            WorkflowEntity wf = workflowMapper.getWorkflowById(agentId);
            if (wf != null) {
                AgentCardDto card = cardGenerator.generate(agentId, wf.getDescription(),
                    wf.getLastVersionId(), wf.getWorkflowType());
                if (card != null) {
                    return cardGenerator.toJson(card);
                }
            }
        } catch (Exception e) {
            log.warn("Failed to regenerate card for agentId={}, using stored cardJson as fallback: {}",
                agentId, e.getMessage());
        }
        log.warn("Using stored cardJson for registration, agentId={}", agentId);
        return fallbackCardJson;
    }

    /**
     * 从存储的 Card JSON 中提取 version 字段
     */
    private String extractVersionFromCardJson(String cardJson) {
        if (cardJson == null || cardJson.isBlank()) {
            return null;
        }
        try {
            JSONObject card = JSON.parseObject(cardJson);
            return card.getString("version");
        } catch (Exception e) {
            log.warn("Failed to extract version from cardJson: {}", e.getMessage());
            return null;
        }
    }

    @PreDestroy
    public void shutdown() {
        shutdownExecutor(heartbeatExecutor);
        shutdownExecutor(hookExecutor);
    }

    private void shutdownExecutor(ExecutorService executor) {
        executor.shutdown();
        try {
            if (!executor.awaitTermination(5, TimeUnit.SECONDS)) {
                executor.shutdownNow();
            }
        } catch (InterruptedException e) {
            executor.shutdownNow();
            Thread.currentThread().interrupt();
        }
    }
}

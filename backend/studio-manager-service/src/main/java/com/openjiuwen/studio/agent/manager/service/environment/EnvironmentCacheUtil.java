/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.environment;

import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.common.redis.RedisLock;
import com.openjiuwen.studio.agent.manager.entity.EnvironmentManagerEntity;
import com.openjiuwen.studio.agent.manager.entity.EnvironmentVariableEntity;
import com.openjiuwen.studio.agent.manager.mapper.EnvironmentManagerMapper;
import com.openjiuwen.studio.agent.manager.mapper.EnvironmentVariableMapper;

import lombok.extern.slf4j.Slf4j;

import org.apache.commons.lang.StringUtils;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.context.event.ApplicationReadyEvent;
import org.springframework.context.event.EventListener;
import org.springframework.core.task.TaskRejectedException;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Component;
import org.springframework.util.CollectionUtils;

import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;

@Slf4j
@Component
public class EnvironmentCacheUtil {

    /**
     * project:{project_id}:environment:{environment_name}
     */
    private static final String PROJECT_ENVIRONMENT = "environment:%s:workspaceId:%s";

    /**
     * project:{project_id}:default_environment
     */
    private static final String PROJECT_DEFAULT_ENVIRONMENT = "project:%s:default_environment";

    private static final String ENVIRONMENT_REFRESH_KEY = "environment:refresh";

    private static final int ENVIRONMENT_EXPIRE_DAYS = 1;

    private static final String LOCK_STR = "_lock";

    /**
     * 定时刷新获取锁的最长等待：与他人刷新并发时排队等待其完成，而非跳过
     */
    private static final Duration REFRESH_LOCK_MAX_WAIT = Duration.ofMinutes(30);

    /**
     * 读时回源节流窗口：窗口内同 (envId, workspace) 只尝试一次回源（成功或失败均计入）。
     * 取 10 分钟——稳态 0 次 DB 访问；Redis 清空/故障后最坏一个窗口内补上回源。
     */
    private static final long DEFAULT_ENSURE_ATTEMPT_INTERVAL_MS = 10 * 60 * 1000L;

    /**
     * 节流表容量上限：key 为 (envId, workspaceId)，基数受环境×工作空间数据量约束；
     * 超限整体清空（仅短暂失去节流，不构成正确性问题）。
     */
    private static final int ENSURE_LAST_ATTEMPT_MAX_ENTRIES = 10000;

    @Autowired
    private EnvironmentManagerMapper environmentManagerMapper;

    @Autowired
    private EnvironmentVariableMapper environmentVariableMapper;

    @Autowired
    private RedisClient redisClient;

    @Autowired
    @Qualifier("backgroundAsyncExecutor")
    private ThreadPoolTaskExecutor backgroundAsyncExecutor;

    /**
     * 启动预热开关：关闭后缓存仅由定时刷新与环境变量写入维护
     */
    @Value("${env-management.variables.warm-on-startup:true}")
    private boolean warmUpOnStartupEnabled;

    /**
     * 最近一次读时回源尝试时间（含失败），key 为 (envId, workspaceId)；
     * 非静态、非 final 供测试覆盖窗口时长
     */
    private long ensureAttemptIntervalMs = DEFAULT_ENSURE_ATTEMPT_INTERVAL_MS;

    private final Map<String, Long> ensureLastAttemptMs = new ConcurrentHashMap<>();

    /**
     * 更新环境变量缓存
     *
     * @param envId 删除环境的id
     * @param workspaceId 工作空间id
     * @param value 环境变量的值 格式为json字符串
     */
    public void updateEnvironmentCache(String envId, String workspaceId, String value) {
        log.info("begin update environment cache, envName: {}", envId);
        value = StringUtils.isBlank(value) ? "{}" : value;
        redisClient.set(String.format(PROJECT_ENVIRONMENT, envId, workspaceId), value,
            Duration.ofDays(ENVIRONMENT_EXPIRE_DAYS));
        log.info("end update environment cache, envName: {}", envId);
    }


    /**
     * 删除环境变量缓存
     * @param envId 删除环境的id
     * @param workspaceId 工作空间id
     */
    public void deleteEnvironmentCache(String envId, String workspaceId) {
        log.info("begin delete environment cache, envId: {}, workspaceId: {}", envId, workspaceId);
        redisClient.delete(String.format(PROJECT_ENVIRONMENT, envId, workspaceId));
        log.info("end delete environment cache, envId: {}, workspaceId: {}", envId, workspaceId);
    }

    /**
     * 从缓存中获取环境变量信息
     *
     */
    public String getEnvironmentCache(String envId, String workspaceId) {
        return redisClient.get(String.format(PROJECT_ENVIRONMENT, envId, workspaceId));
    }

    /**
     * 更新项目默认环境缓存（runtime 直连时按 project_id 读取默认环境 id）
     *
     * @param projectId 项目id
     * @param envId 默认环境id
     */
    public void updateDefaultEnvironmentCache(String projectId, String envId) {
        if (StringUtils.isBlank(projectId) || StringUtils.isBlank(envId)) {
            return;
        }
        redisClient.set(String.format(PROJECT_DEFAULT_ENVIRONMENT, projectId), envId,
            Duration.ofDays(ENVIRONMENT_EXPIRE_DAYS));
        log.info("update default environment cache, projectId: {}, envId: {}", projectId, envId);
    }

    /**
     * 删除项目默认环境缓存（项目环境全部删除时调用）
     *
     * @param projectId 项目id
     */
    public void deleteDefaultEnvironmentCache(String projectId) {
        if (StringUtils.isBlank(projectId)) {
            return;
        }
        redisClient.delete(String.format(PROJECT_DEFAULT_ENVIRONMENT, projectId));
        log.info("delete default environment cache, projectId: {}", projectId);
    }

    /**
     * 定时刷新环境变量
     */
    @Scheduled(cron = "${env-management.variables.cache-refresh-cron: 0 30 1 * * ?}")
    public void refreshCachedEnvironmentVariables() {
        refreshCachedEnvironmentVariables(REFRESH_LOCK_MAX_WAIT);
    }

    /**
     * 启动预热：服务就绪后在后台执行器上刷新一次环境变量缓存，不阻塞启动。
     *
     * <p>缓存 TTL 仅 1 天且依赖每日定时刷新；服务重启或 Redis 清空后到下次定时之前
     * 缓存为空，runtime 按 environment_id 加载变量只会得到空结果，插件/MCP URL 与
     * 模型 api_url 中的 {@code ${_env.plugin_url_params.VAR}} 占位符随即解析失败。
     * 本地开发 manager 通常不在凌晨运行，该窗口会一直持续到下次环境变量写入。</p>
     */
    @EventListener(ApplicationReadyEvent.class)
    public void warmUpOnStartup() {
        if (!warmUpOnStartupEnabled) {
            return;
        }
        try {
            CompletableFuture.runAsync(this::refreshCachedEnvironmentVariablesIfIdle, backgroundAsyncExecutor);
        } catch (TaskRejectedException e) {
            log.warn("backgroundAsyncExecutor rejected environment cache warm-up, skip: {}", e.getMessage());
        }
    }

    /**
     * 启动预热执行体：刷新锁已被其他实例持有（正在刷新）时直接跳过、不等待；任何异常只记日志。
     */
    void refreshCachedEnvironmentVariablesIfIdle() {
        try {
            refreshCachedEnvironmentVariables(Duration.ZERO);
        } catch (Exception e) {
            log.error("Environment variables warm-up on startup failed, skip.", e);
        }
    }

    /**
     * 刷新全部项目的环境变量缓存
     *
     * @param lockMaxWait 获取刷新锁的最长等待时长
     */
    void refreshCachedEnvironmentVariables(Duration lockMaxWait) {
        RedisLock lock = null;
        boolean locked = false;
        try {
            lock = redisClient.getLock(ENVIRONMENT_REFRESH_KEY + LOCK_STR);
            locked = lock.tryLock(lockMaxWait);
            if (!locked) {
                log.info("Environment update is running; skipping.");
                return;
            }
            log.info("Environment variables refresh start.");
            // 按projectId刷新环境变量
            List<String> projectIds = environmentManagerMapper.findAllWithGroupByProjectId();
            if (!CollectionUtils.isEmpty(projectIds)) {
                projectIds.forEach(projectId -> {
                    List<EnvironmentManagerEntity> environmentEntities = environmentManagerMapper.findByProjectId(
                        projectId);
                    if (CollectionUtils.isEmpty(environmentEntities)) {
                        return;
                    }
                    environmentEntities.forEach(entity -> {
                        log.info("Environment variables refresh, projectId: {}, envName: {}.", projectIds,
                            entity.getName());
                        List<EnvironmentVariableEntity> environmentVariableEntities
                            = this.environmentVariableMapper.findByProjectIdAndEnvId(projectId, entity.getId());
                        if (CollectionUtils.isEmpty(environmentVariableEntities)) {
                            return;
                        }
                        environmentVariableEntities.forEach(envVariableEntity -> {
                            redisClient.set(String.format(PROJECT_ENVIRONMENT, envVariableEntity.getEnvId(), envVariableEntity.getWorkspaceId()),
                                StringUtils.isBlank(envVariableEntity.getEnvVariable()) ? "{}" : envVariableEntity.getEnvVariable(),
                                Duration.ofDays(ENVIRONMENT_EXPIRE_DAYS));
                        });
                    });
                    // 补写项目默认环境缓存（兼容历史数据：老项目从未写过该 key，
                    // 定时刷新时按 DB 当前默认环境补齐，runtime 直连才能解析）
                    List<EnvironmentManagerEntity> defaults = environmentManagerMapper
                        .findByProjectIdAndIsDefaultTrue(projectId);
                    if (!CollectionUtils.isEmpty(defaults)) {
                        updateDefaultEnvironmentCache(projectId, defaults.get(0).getId());
                    } else {
                        deleteDefaultEnvironmentCache(projectId);
                    }
                });
            }
            log.info("Environment variables refresh end.");
        } catch (Exception e) {
            log.error("Error refresh environment.", e);
            throw new AgentStudioException(StudioError.ERROR_REFRESH_ENVIRONMENT);
        } finally {
            // 仅释放本实例持有的锁：tryLock 失败时本实例对该锁没有所有权，不调用
            // unlock。RedisLockRedisson 的实现虽有 isHeldByCurrentThread 守卫，但
            // 接口契约不保证，未持锁解锁在按 key 删除的实现下会误删他实例的刷新锁
            if (locked) {
                lock.unlock();
            }
        }
    }

    /**
     * 判断redis中是否存在key
     *
     */
    public boolean isExistEnvironmentVariableCache(String envId, String workspaceId) {
        return redisClient.exists(String.format(PROJECT_ENVIRONMENT, envId, workspaceId));
    }

    /**
     * 读时回源（cache-aside）：确保指定环境在各工作空间下的变量缓存存在，缺失的从 DB 回填。
     *
     * <p>runtime 只按 {@code environment:{envId}:workspaceId:{wsId}} 读 Redis、没有 DB 回退；
     * manager 转发智能体/工作流运行前已解析出本次运行使用的 environment_id 与转发
     * workspace，在此收口回填，保证 runtime 读到的就是这份变量。只补缺失键（TTL 过期 /
     * Redis 清空），不覆盖仍在有效期内的缓存；任何异常只记日志，不影响运行主流程。</p>
     *
     * <p>热路径保护（本方法覆盖普通运行、百宝箱试用、网页短链等转发链路）：稳态下
     * runtime 要读的键已存在，每次运行仅一次本地节流窗口判断即返回、0 次 DB 访问；
     * 窗口内同（环境, workspace）只尝试一次回源，成功或失败均计入窗口——Redis 不可用
     * 时不再逐请求重复打 DB/Redis，错误日志与重试均被窗口约束（失败退避）。</p>
     *
     * <p>显式传入的 environment_id 可能不属于调用方项目（共享智能体、跨项目发布态）：
     * 按调用方项目维度查空时，按 envId 反查环境真实归属项目后回填——缓存键只含
     * envId/workspaceId、与归属项目无关，回填发布方变量 runtime 才能解析（与定时刷新
     * 全量写入所有项目环境的缓存语义一致）。跨项目时 runtime 按请求 workspace 读的
     * 键不在归属项目行的覆盖范围内，按归属项目的行值补写该键，保证发布方占位符解析
     * 到发布方配置（与网页短链转发通道 workspace 的语义一致），不引入调用方变量；
     * 同项目缺行不兜底（变量按 workspace 维度配置是既有语义）。</p>
     *
     * @param projectId 调用方项目 id，为空时 no-op
     * @param workspaceId 转发给 runtime 的 workspace id（runtime 读缓存的维度），可为空
     * @param envId 环境 id，为空时 no-op
     */
    public void ensureEnvironmentCache(String projectId, String workspaceId, String envId) {
        if (StringUtils.isBlank(projectId) || StringUtils.isBlank(envId)) {
            return;
        }
        if (ensureLastAttemptMs.size() > ENSURE_LAST_ATTEMPT_MAX_ENTRIES) {
            ensureLastAttemptMs.clear();
        }
        String throttleKey = envId + "|" + workspaceId;
        try {
            // 节流窗口先占位（含失败）：窗口内不再查 DB/Redis；稳态时每次运行只付
            // 一次本地 map 判断，Redis 故障期错误日志按窗口收敛
            long now = System.currentTimeMillis();
            Long lastAttempt = ensureLastAttemptMs.put(throttleKey, now);
            if (lastAttempt != null && now - lastAttempt < ensureAttemptIntervalMs) {
                return;
            }
            // 稳态短路：runtime 本次要读的键已在缓存内，无需查 DB
            if (StringUtils.isNotBlank(workspaceId) && isExistEnvironmentVariableCache(envId, workspaceId)) {
                return;
            }
            List<EnvironmentVariableEntity> variables = environmentVariableMapper
                .findByProjectIdAndEnvId(projectId, envId);
            boolean crossProject = false;
            if (CollectionUtils.isEmpty(variables)) {
                // 显式 environment_id 可能归属其它项目（共享智能体/跨项目发布态）：
                // 按 envId 反查真实归属项目重查，避免调用方项目维度查空导致缺失缓存
                // 被静默放过
                EnvironmentManagerEntity env = environmentManagerMapper.findById(envId);
                if (env == null || StringUtils.isBlank(env.getProjectId())
                    || projectId.equals(env.getProjectId())) {
                    return;
                }
                crossProject = true;
                variables = environmentVariableMapper.findByProjectIdAndEnvId(env.getProjectId(), envId);
            }
            if (CollectionUtils.isEmpty(variables)) {
                return;
            }
            for (EnvironmentVariableEntity variable : variables) {
                if (StringUtils.isBlank(variable.getWorkspaceId())
                    || isExistEnvironmentVariableCache(envId, variable.getWorkspaceId())) {
                    continue;
                }
                updateEnvironmentCache(envId, variable.getWorkspaceId(), variable.getEnvVariable());
            }
            if (crossProject) {
                backfillRuntimeWorkspaceKey(envId, workspaceId, variables);
            }
        } catch (Exception e) {
            log.error("ensure environment cache failed, projectId: {}, workspaceId: {}, envId: {}",
                projectId, workspaceId, envId, e);
        }
    }

    /**
     * 跨项目链路兜底：runtime 按 (envId, 转发 workspace) 读缓存，而变量行挂在环境
     * 归属项目的 workspace 下。请求 workspace 无对应行（百宝箱试用/共享智能体等）时，
     * runtime 要读的键不在行回填范围内，按归属项目的行值补写该键；请求 workspace
     * 已有行（行回填覆盖）或键已存在时不重复写。
     */
    private void backfillRuntimeWorkspaceKey(String envId, String runtimeWorkspaceId,
        List<EnvironmentVariableEntity> variables) {
        if (StringUtils.isBlank(runtimeWorkspaceId)) {
            return;
        }
        for (EnvironmentVariableEntity variable : variables) {
            if (runtimeWorkspaceId.equals(variable.getWorkspaceId())) {
                return;
            }
        }
        if (isExistEnvironmentVariableCache(envId, runtimeWorkspaceId)) {
            return;
        }
        EnvironmentVariableEntity fallback = null;
        for (EnvironmentVariableEntity variable : variables) {
            if (StringUtils.isNotBlank(variable.getWorkspaceId())) {
                fallback = variable;
                break;
            }
        }
        if (fallback == null) {
            return;
        }
        log.warn("environment {} has no variable row for runtime workspace {}, backfill with owner-project "
            + "row of workspace {}", envId, runtimeWorkspaceId, fallback.getWorkspaceId());
        updateEnvironmentCache(envId, runtimeWorkspaceId, fallback.getEnvVariable());
    }

}

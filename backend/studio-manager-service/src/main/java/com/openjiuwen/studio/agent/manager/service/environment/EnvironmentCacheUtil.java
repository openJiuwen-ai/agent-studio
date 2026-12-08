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
import java.util.concurrent.CompletableFuture;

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
        try {
            lock = redisClient.getLock(ENVIRONMENT_REFRESH_KEY + LOCK_STR);
            if (!lock.tryLock(lockMaxWait)) {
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
            if (lock != null) {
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
     * manager 转发智能体/工作流运行前已解析出本次运行使用的 environment_id，在此收口回填，
     * 保证 runtime 读到的就是这份变量。只补缺失键（TTL 过期 / Redis 清空），不覆盖仍在
     * 有效期内的缓存；任何异常只记日志，不影响运行主流程。</p>
     *
     * @param projectId 项目 id，为空时 no-op
     * @param envId 环境 id，为空时 no-op
     */
    public void ensureEnvironmentCache(String projectId, String envId) {
        if (StringUtils.isBlank(projectId) || StringUtils.isBlank(envId)) {
            return;
        }
        try {
            List<EnvironmentVariableEntity> variables = environmentVariableMapper.findByProjectIdAndEnvId(projectId,
                envId);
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
        } catch (Exception e) {
            log.error("ensure environment cache failed, projectId: {}, envId: {}", projectId, envId, e);
        }
    }

}

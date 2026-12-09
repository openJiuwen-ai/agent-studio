/* Copyright (c) Huawei Technologies Co., Ltd. 2024-2026. All rights reserved. */
package com.openjiuwen.studio.agent.manager.service.environment;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doReturn;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.common.redis.RedisLock;
import com.openjiuwen.studio.agent.manager.entity.EnvironmentManagerEntity;
import com.openjiuwen.studio.agent.manager.entity.EnvironmentVariableEntity;
import com.openjiuwen.studio.agent.manager.mapper.EnvironmentManagerMapper;
import com.openjiuwen.studio.agent.manager.mapper.EnvironmentVariableMapper;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.core.task.TaskRejectedException;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.test.util.ReflectionTestUtils;

import java.time.Duration;
import java.util.Collections;
import java.util.List;

@ExtendWith(MockitoExtension.class)
class EnvironmentCacheUtilTest {

    @Mock
    private EnvironmentManagerMapper environmentManagerMapper;

    @Mock
    private EnvironmentVariableMapper environmentVariableMapper;

    @Mock
    private RedisClient redisClient;

    @InjectMocks
    private EnvironmentCacheUtil environmentCacheUtil;

    @Test
    void testUpdateEnvironmentCache_WithValue() {
        environmentCacheUtil.updateEnvironmentCache("env1", "ws1", "{\"key\":\"val\"}");
        verify(redisClient).set(eq("environment:env1:workspaceId:ws1"), eq("{\"key\":\"val\"}"), any(Duration.class));
    }

    @Test
    void testUpdateEnvironmentCache_WithBlankValue() {
        environmentCacheUtil.updateEnvironmentCache("env1", "ws1", "");
        verify(redisClient).set(eq("environment:env1:workspaceId:ws1"), eq("{}"), any(Duration.class));
    }

    @Test
    void testUpdateEnvironmentCache_WithNullValue() {
        environmentCacheUtil.updateEnvironmentCache("env1", "ws1", null);
        verify(redisClient).set(eq("environment:env1:workspaceId:ws1"), eq("{}"), any(Duration.class));
    }

    @Test
    void testDeleteEnvironmentCache() {
        environmentCacheUtil.deleteEnvironmentCache("env1", "ws1");
        verify(redisClient).delete("environment:env1:workspaceId:ws1");
    }

    @Test
    void testGetEnvironmentCache() {
        when(redisClient.get("environment:env1:workspaceId:ws1")).thenReturn("{\"key\":\"val\"}");
        String result = environmentCacheUtil.getEnvironmentCache("env1", "ws1");
        assertEquals("{\"key\":\"val\"}", result);
    }

    @Test
    void testGetEnvironmentCache_NotFound() {
        when(redisClient.get(anyString())).thenReturn(null);
        String result = environmentCacheUtil.getEnvironmentCache("env1", "ws1");
        assertEquals(null, result);
    }

    @Test
    void testIsExistEnvironmentVariableCache_True() {
        when(redisClient.exists("environment:env1:workspaceId:ws1")).thenReturn(true);
        assertTrue(environmentCacheUtil.isExistEnvironmentVariableCache("env1", "ws1"));
    }

    @Test
    void testIsExistEnvironmentVariableCache_False() {
        when(redisClient.exists("environment:env1:workspaceId:ws1")).thenReturn(false);
        assertFalse(environmentCacheUtil.isExistEnvironmentVariableCache("env1", "ws1"));
    }

    @Test
    void testRefreshCachedEnvironmentVariables_LockFailed() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(any(Duration.class))).thenReturn(false);

        environmentCacheUtil.refreshCachedEnvironmentVariables();

        verify(environmentManagerMapper, never()).findAllWithGroupByProjectId();
        // 定时路径拿锁失败同样不得 unlock：未持锁解锁在按 key 删除的实现下
        // 会误删他实例正持有的刷新锁
        verify(lock, never()).unlock();
    }

    @Test
    void testRefreshCachedEnvironmentVariables_EmptyProjects() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(any(Duration.class))).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenReturn(Collections.emptyList());

        environmentCacheUtil.refreshCachedEnvironmentVariables();

        verify(lock).unlock();
    }

    @Test
    void testRefreshCachedEnvironmentVariables_WithData() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(any(Duration.class))).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenReturn(List.of("proj1"));

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env1");
        envEntity.setName("dev");
        when(environmentManagerMapper.findByProjectId("proj1")).thenReturn(List.of(envEntity));

        EnvironmentVariableEntity varEntity = new EnvironmentVariableEntity();
        varEntity.setEnvId("env1");
        varEntity.setWorkspaceId("ws1");
        varEntity.setEnvVariable("{\"k\":\"v\"}");
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj1", "env1")).thenReturn(List.of(varEntity));

        environmentCacheUtil.refreshCachedEnvironmentVariables();

        verify(redisClient).set(eq("environment:env1:workspaceId:ws1"), eq("{\"k\":\"v\"}"), any(Duration.class));
        verify(lock).unlock();
    }

    @Test
    void testRefreshCachedEnvironmentVariables_WithBlankEnvVariable() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(any(Duration.class))).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenReturn(List.of("proj1"));

        EnvironmentManagerEntity envEntity = new EnvironmentManagerEntity();
        envEntity.setId("env1");
        envEntity.setName("dev");
        when(environmentManagerMapper.findByProjectId("proj1")).thenReturn(List.of(envEntity));

        EnvironmentVariableEntity varEntity = new EnvironmentVariableEntity();
        varEntity.setEnvId("env1");
        varEntity.setWorkspaceId("ws1");
        varEntity.setEnvVariable("");
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj1", "env1")).thenReturn(List.of(varEntity));

        environmentCacheUtil.refreshCachedEnvironmentVariables();

        verify(redisClient).set(eq("environment:env1:workspaceId:ws1"), eq("{}"), any(Duration.class));
    }

    @Test
    void testRefreshCachedEnvironmentVariables_ExceptionThrows() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(any(Duration.class))).thenThrow(new RuntimeException("Redis error"));

        assertThrows(AgentStudioException.class, () -> environmentCacheUtil.refreshCachedEnvironmentVariables());
    }

    @Test
    void testUpdateDefaultEnvironmentCache_WithValues() {
        environmentCacheUtil.updateDefaultEnvironmentCache("p1", "env1");
        verify(redisClient).set(eq("project:p1:default_environment"), eq("env1"), any(Duration.class));
    }

    @Test
    void testUpdateDefaultEnvironmentCache_WithBlankProjectId() {
        environmentCacheUtil.updateDefaultEnvironmentCache("", "env1");
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testUpdateDefaultEnvironmentCache_WithNullProjectId() {
        environmentCacheUtil.updateDefaultEnvironmentCache(null, "env1");
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testUpdateDefaultEnvironmentCache_WithBlankEnvId() {
        environmentCacheUtil.updateDefaultEnvironmentCache("p1", "");
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testDeleteDefaultEnvironmentCache_WithProjectId() {
        environmentCacheUtil.deleteDefaultEnvironmentCache("p1");
        verify(redisClient).delete("project:p1:default_environment");
    }

    @Test
    void testDeleteDefaultEnvironmentCache_WithBlankProjectId() {
        environmentCacheUtil.deleteDefaultEnvironmentCache("");
        verify(redisClient, never()).delete(anyString());
    }

    @Test
    void testDeleteDefaultEnvironmentCache_WithNullProjectId() {
        environmentCacheUtil.deleteDefaultEnvironmentCache(null);
        verify(redisClient, never()).delete(anyString());
    }

    // ==================== 读时回源（cache-aside）测试 ====================

    private EnvironmentVariableEntity variable(String envId, String workspaceId, String envVariable) {
        EnvironmentVariableEntity entity = new EnvironmentVariableEntity();
        entity.setEnvId(envId);
        entity.setWorkspaceId(workspaceId);
        entity.setEnvVariable(envVariable);
        return entity;
    }

    @Test
    void testEnsureEnvironmentCache_BackfillsOnlyMissingKeys() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1")).thenReturn(List.of(
            variable("env-1", "ws-missing", "{\"k\":\"v1\"}"),
            variable("env-1", "ws-cached", "{\"k\":\"v2\"}")));
        when(redisClient.exists("environment:env-1:workspaceId:ws-missing")).thenReturn(false);
        when(redisClient.exists("environment:env-1:workspaceId:ws-cached")).thenReturn(true);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-missing", "env-1");

        // 只回填缺失键，仍在有效期内的缓存不被覆盖
        verify(redisClient).set(eq("environment:env-1:workspaceId:ws-missing"), eq("{\"k\":\"v1\"}"),
            eq(Duration.ofDays(1)));
        verify(redisClient, never()).set(eq("environment:env-1:workspaceId:ws-cached"), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_BlankEnvVariableWritesEmptyObject() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(List.of(variable("env-1", "ws-1", "")));
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenReturn(false);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1");

        verify(redisClient).set(eq("environment:env-1:workspaceId:ws-1"), eq("{}"), eq(Duration.ofDays(1)));
    }

    @Test
    void testEnsureEnvironmentCache_BlankArgsNoop() {
        environmentCacheUtil.ensureEnvironmentCache(null, "ws-1", "env-1");
        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", " ");
        environmentCacheUtil.ensureEnvironmentCache(null, null, null);

        verify(environmentVariableMapper, never()).findByProjectIdAndEnvId(anyString(), anyString());
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_NoDbRowsNoop() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1")).thenReturn(Collections.emptyList());

        environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-1");

        verify(redisClient, never()).exists(anyString());
    }

    @Test
    void testEnsureEnvironmentCache_SkipsRowWithoutWorkspace() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(List.of(variable("env-1", null, "{\"k\":\"v\"}")));

        environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-1");

        verify(redisClient, never()).exists(anyString());
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_DbErrorSwallowed() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenThrow(new RuntimeException("db down"));

        assertDoesNotThrow(() -> environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-1"));

        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_RedisErrorSwallowed() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(List.of(variable("env-1", "ws-1", "{\"k\":\"v\"}")));
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenThrow(new RuntimeException("redis down"));

        assertDoesNotThrow(() -> environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-1"));
    }

    @Test
    void testEnsureEnvironmentCache_CachedRuntimeKeySkipsDb() {
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenReturn(true);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1");

        // 稳态短路：runtime 本次要读的键已在缓存，0 次 DB 访问（热路径保护）
        verify(environmentVariableMapper, never()).findByProjectIdAndEnvId(anyString(), anyString());
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_ThrottledWithinWindow() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(List.of(variable("env-1", "ws-1", "{\"k\":\"v\"}")));
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenReturn(false);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1");
        // 窗口内第二次：本地节流直接返回，不重复查 DB / Redis
        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1");

        verify(environmentVariableMapper, times(1)).findByProjectIdAndEnvId("proj-1", "env-1");

        // 窗口过期后恢复回源（测试以 0 窗口模拟窗口过期）
        ReflectionTestUtils.setField(environmentCacheUtil, "ensureAttemptIntervalMs", 0L);
        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1");

        verify(environmentVariableMapper, times(2)).findByProjectIdAndEnvId("proj-1", "env-1");
    }

    @Test
    void testEnsureEnvironmentCache_RedisPrecheckFailureThrottled() {
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenThrow(new RuntimeException("redis down"));

        assertDoesNotThrow(() -> environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1"));
        assertDoesNotThrow(() -> environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-1", "env-1"));

        // 失败退避：Redis 不可用时窗口内不再逐请求重试打 Redis / DB，错误日志按窗口收敛
        verify(redisClient, times(1)).exists(anyString());
        verify(environmentVariableMapper, never()).findByProjectIdAndEnvId(anyString(), anyString());
    }

    @Test
    void testEnsureEnvironmentCache_EnvFromOtherProjectBackfillsByOwnerProject() {
        // 共享智能体/跨项目发布态：显式 environment_id 归属其它项目，调用方项目维度查空
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-caller", "env-shared"))
            .thenReturn(Collections.emptyList());
        EnvironmentManagerEntity env = new EnvironmentManagerEntity();
        env.setId("env-shared");
        env.setProjectId("proj-owner");
        when(environmentManagerMapper.findById("env-shared")).thenReturn(env);
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-owner", "env-shared"))
            .thenReturn(List.of(variable("env-shared", "ws-owner", "{\"k\":\"v\"}")));
        when(redisClient.exists("environment:env-shared:workspaceId:ws-owner")).thenReturn(false);

        // 转发 workspace 恰有归属项目行：行回填即覆盖 runtime 读的键，不重复写
        environmentCacheUtil.ensureEnvironmentCache("proj-caller", "ws-owner", "env-shared");

        // 按 envId 反查真实归属项目回填：缺失缓存不再被调用方项目维度查空静默放过
        verify(redisClient, times(1)).set(eq("environment:env-shared:workspaceId:ws-owner"), eq("{\"k\":\"v\"}"),
            eq(Duration.ofDays(1)));
    }

    @Test
    void testEnsureEnvironmentCache_CrossProjectBackfillsRuntimeWorkspaceKey() {
        // 跨项目链路（百宝箱试用/共享智能体）：runtime 按 (envId, 请求 workspace) 读
        // 缓存，而变量行挂在归属项目的 workspace 下——请求 workspace 无行时按归属
        // 项目行值补写该键，保证发布方占位符解析到发布方配置
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-caller", "env-shared"))
            .thenReturn(Collections.emptyList());
        EnvironmentManagerEntity env = new EnvironmentManagerEntity();
        env.setId("env-shared");
        env.setProjectId("proj-owner");
        when(environmentManagerMapper.findById("env-shared")).thenReturn(env);
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-owner", "env-shared"))
            .thenReturn(List.of(variable("env-shared", "ws-owner", "{\"k\":\"v\"}")));
        when(redisClient.exists("environment:env-shared:workspaceId:ws-owner")).thenReturn(false);
        when(redisClient.exists("environment:env-shared:workspaceId:ws-caller")).thenReturn(false);

        environmentCacheUtil.ensureEnvironmentCache("proj-caller", "ws-caller", "env-shared");

        // 归属项目行键回填
        verify(redisClient).set(eq("environment:env-shared:workspaceId:ws-owner"), eq("{\"k\":\"v\"}"),
            eq(Duration.ofDays(1)));
        // runtime 实际读的键（envId + 请求 workspace）同样回填发布方行值
        verify(redisClient).set(eq("environment:env-shared:workspaceId:ws-caller"), eq("{\"k\":\"v\"}"),
            eq(Duration.ofDays(1)));
    }

    @Test
    void testEnsureEnvironmentCache_SameProjectMissingRuntimeRowNoFallback() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(List.of(variable("env-1", "ws-1", "{\"k\":\"v\"}")));
        when(redisClient.exists("environment:env-1:workspaceId:ws-1")).thenReturn(false);
        when(redisClient.exists("environment:env-1:workspaceId:ws-2")).thenReturn(false);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", "ws-2", "env-1");

        verify(redisClient).set(eq("environment:env-1:workspaceId:ws-1"), eq("{\"k\":\"v\"}"),
            eq(Duration.ofDays(1)));
        // 同项目缺行不兜底：变量按 workspace 维度配置是既有语义，
        // 不向未配置变量的 workspace 复制其它 workspace 的值
        verify(redisClient, never()).set(eq("environment:env-1:workspaceId:ws-2"), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_EnvOwnedByCallerSkipsOwnerRequery() {
        // 环境就是调用方项目自己的（只是没有变量行）：不按归属项目重查，直接 no-op
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-1"))
            .thenReturn(Collections.emptyList());
        EnvironmentManagerEntity env = new EnvironmentManagerEntity();
        env.setId("env-1");
        env.setProjectId("proj-1");
        when(environmentManagerMapper.findById("env-1")).thenReturn(env);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-1");

        verify(environmentVariableMapper, times(1)).findByProjectIdAndEnvId("proj-1", "env-1");
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    @Test
    void testEnsureEnvironmentCache_EnvEntityMissingNoop() {
        when(environmentVariableMapper.findByProjectIdAndEnvId("proj-1", "env-x"))
            .thenReturn(Collections.emptyList());
        when(environmentManagerMapper.findById("env-x")).thenReturn(null);

        environmentCacheUtil.ensureEnvironmentCache("proj-1", null, "env-x");

        verify(environmentVariableMapper, times(1)).findByProjectIdAndEnvId(anyString(), anyString());
        verify(redisClient, never()).set(anyString(), anyString(), any(Duration.class));
    }

    // ==================== 启动预热测试 ====================

    @Test
    void testRefreshIfIdle_DoesNotWaitForLock() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(Duration.ZERO)).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenReturn(Collections.emptyList());

        environmentCacheUtil.refreshCachedEnvironmentVariablesIfIdle();

        // 预热不排队等待他人的刷新：零等待拿锁，拿不到即跳过
        verify(lock).tryLock(Duration.ZERO);
        verify(lock, never()).tryLock(Duration.ofMinutes(30));
        verify(lock).unlock();
    }

    @Test
    void testRefreshIfIdle_LockHeldSkipsRefresh() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(Duration.ZERO)).thenReturn(false);

        environmentCacheUtil.refreshCachedEnvironmentVariablesIfIdle();

        verify(environmentManagerMapper, never()).findAllWithGroupByProjectId();
        // 拿不到锁时本实例对该锁没有所有权，不得调用 unlock：
        // RedisLock 实现若按 key 删除（不校验持有者），误释放会删掉他实例
        // 正持有的刷新锁，导致定时刷新与预热并发执行
        verify(lock, never()).unlock();
    }

    @Test
    void testRefreshIfIdle_SwallowsRefreshErrors() throws Exception {
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(Duration.ZERO)).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenThrow(new RuntimeException("db down"));

        // 定时刷新路径对外抛 AgentStudioException，预热路径必须吞掉，不能影响启动
        assertDoesNotThrow(() -> environmentCacheUtil.refreshCachedEnvironmentVariablesIfIdle());
        verify(lock).unlock();
    }

    @Test
    void testWarmUpOnStartup_SubmitsRefreshToBackgroundExecutor() throws Exception {
        ThreadPoolTaskExecutor executor = mock(ThreadPoolTaskExecutor.class);
        ReflectionTestUtils.setField(environmentCacheUtil, "backgroundAsyncExecutor", executor);
        ReflectionTestUtils.setField(environmentCacheUtil, "warmUpOnStartupEnabled", true);
        RedisLock lock = mock(RedisLock.class);
        when(redisClient.getLock(anyString())).thenReturn(lock);
        when(lock.tryLock(Duration.ZERO)).thenReturn(true);
        when(environmentManagerMapper.findAllWithGroupByProjectId()).thenReturn(Collections.emptyList());

        environmentCacheUtil.warmUpOnStartup();

        ArgumentCaptor<Runnable> task = ArgumentCaptor.forClass(Runnable.class);
        verify(executor).execute(task.capture());
        task.getValue().run();
        verify(environmentManagerMapper).findAllWithGroupByProjectId();
    }

    @Test
    void testWarmUpOnStartup_DisabledSkipsSubmit() {
        ThreadPoolTaskExecutor executor = mock(ThreadPoolTaskExecutor.class);
        ReflectionTestUtils.setField(environmentCacheUtil, "backgroundAsyncExecutor", executor);
        ReflectionTestUtils.setField(environmentCacheUtil, "warmUpOnStartupEnabled", false);

        environmentCacheUtil.warmUpOnStartup();

        verify(executor, never()).execute(any(Runnable.class));
        verify(redisClient, never()).getLock(anyString());
    }

    @Test
    void testWarmUpOnStartup_ExecutorRejectedLoggedNotThrown() {
        ThreadPoolTaskExecutor executor = mock(ThreadPoolTaskExecutor.class);
        doThrow(new TaskRejectedException("shutdown")).when(executor).execute(any(Runnable.class));
        ReflectionTestUtils.setField(environmentCacheUtil, "backgroundAsyncExecutor", executor);
        ReflectionTestUtils.setField(environmentCacheUtil, "warmUpOnStartupEnabled", true);

        assertDoesNotThrow(() -> environmentCacheUtil.warmUpOnStartup());
    }
}

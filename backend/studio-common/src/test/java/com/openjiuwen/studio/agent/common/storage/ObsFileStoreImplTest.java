/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.common.storage;

import com.obs.services.ObsClient;
import com.obs.services.exception.ObsException;
import com.obs.services.model.BucketVersioningConfiguration;
import com.obs.services.model.CreateBucketRequest;
import com.obs.services.model.ObsObject;
import com.obs.services.model.PutObjectRequest;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.junit.jupiter.MockitoSettings;
import org.mockito.quality.Strictness;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * ObsFileStoreImpl 测试：
 * read / readOrNull 的 OBS 404/5xx/正常语义；
 * 以及桶初始化缓存下的并发写与失败重试行为。
 */
@ExtendWith(MockitoExtension.class)
@MockitoSettings(strictness = Strictness.LENIENT)
class ObsFileStoreImplTest {

    @Mock
    private ObsClient obsClient;

    private ObsFileStoreImpl fileStore;

    @BeforeEach
    void setUp() {
        StorageProperties.Obs config = new StorageProperties.Obs();
        config.setBucket("primary");
        // path 含 "/" 时 splitPath 用前缀作 bucket，不依赖 obsConfig.getBucket()。
        fileStore = new ObsFileStoreImpl(config);
        ReflectionTestUtils.setField(fileStore, "obsClient", obsClient);
    }

    /** read: OBS 404 → 抛 OBS_FAILED（不降级 null，404 在多数调用方是数据不一致故障；read 不区分 errorCode）。 */
    @Test
    void read_obsNotFound404_throwsObsFailed() {
        when(obsClient.getObject(eq("bucket"), eq("missing-key")))
            .thenThrow(obsException(404, "NoSuchKey"));
        AgentStudioException thrown = assertThrows(AgentStudioException.class,
            () -> fileStore.read("bucket/missing-key"));
        assertEquals(StudioError.OBS_FAILED, thrown.getErrorCode(),
            "read 404 应抛 OBS_FAILED，不降级 null（避免调用方解引用 NPE）");
    }

    /** read: 真实 OBS 故障（非 404，如 500）→ 抛 OBS_FAILED。 */
    @Test
    void read_obsFailure500_throwsObsFailed() {
        when(obsClient.getObject(eq("bucket"), eq("key")))
            .thenThrow(obsException(500, null));
        AgentStudioException thrown = assertThrows(AgentStudioException.class,
            () -> fileStore.read("bucket/key"));
        assertEquals(StudioError.OBS_FAILED, thrown.getErrorCode(),
            "真实 OBS 故障应抛 OBS_FAILED(500)，不降级为 null");
    }

    /** read: 正常读取 → 返回内容。 */
    @Test
    void read_success_returnsContent() {
        ObsObject obj = new ObsObject();
        obj.setObjectContent(new ByteArrayInputStream("hello".getBytes(StandardCharsets.UTF_8)));
        when(obsClient.getObject(eq("bucket"), eq("key"))).thenReturn(obj);
        assertEquals("hello", fileStore.read("bucket/key"));
    }

    /** readOrNull: OBS 404 + NoSuchKey（对象不存在=未发布）→ 返回 null（仅此语义化为 null，收敛到发布元数据读取）。 */
    @Test
    void readOrNull_obsNotFound404_returnsNull() {
        when(obsClient.getObject(eq("bucket"), eq("missing-key")))
            .thenThrow(obsException(404, "NoSuchKey"));
        assertNull(fileStore.readOrNull("bucket/missing-key"),
            "readOrNull 404+NoSuchKey 应返回 null（对象不存在=业务语义），不抛 500");
    }

    /** readOrNull: OBS 404 + NoSuchBucket（桶缺失/配置错）→ 抛 OBS_FAILED（不误判为未发布，避免掩盖真实 OBS 故障）。 */
    @Test
    void readOrNull_noSuchBucket404_throwsObsFailed() {
        when(obsClient.getObject(eq("bucket"), eq("key")))
            .thenThrow(obsException(404, "NoSuchBucket"));
        AgentStudioException thrown = assertThrows(AgentStudioException.class,
            () -> fileStore.readOrNull("bucket/key"));
        assertEquals(StudioError.OBS_FAILED, thrown.getErrorCode(),
            "readOrNull NoSuchBucket 应抛 OBS_FAILED，不误判为未发布返回 null");
    }

    /** readOrNull: 真实 OBS 故障（非 404，如 500）→ 抛 OBS_FAILED（不掩盖真实故障）。 */
    @Test
    void readOrNull_obsFailure500_throwsObsFailed() {
        when(obsClient.getObject(eq("bucket"), eq("key")))
            .thenThrow(obsException(500, null));
        AgentStudioException thrown = assertThrows(AgentStudioException.class,
            () -> fileStore.readOrNull("bucket/key"));
        assertEquals(StudioError.OBS_FAILED, thrown.getErrorCode(),
            "readOrNull 5xx 应抛 OBS_FAILED，不降级为 null");
    }

    /** readOrNull: 正常读取 → 返回内容。 */
    @Test
    void readOrNull_success_returnsContent() {
        ObsObject obj = new ObsObject();
        obj.setObjectContent(new ByteArrayInputStream("hello".getBytes(StandardCharsets.UTF_8)));
        when(obsClient.getObject(eq("bucket"), eq("key"))).thenReturn(obj);
        assertEquals("hello", fileStore.readOrNull("bucket/key"));
    }

    /** 构造指定 responseCode + errorCode 的 ObsException（SDK 构造器 + 反射设字段）。 */
    private static ObsException obsException(int responseCode, String errorCode) {
        ObsException e = new ObsException("test-" + responseCode);
        ReflectionTestUtils.setField(e, "responseCode", responseCode);
        ReflectionTestUtils.setField(e, "errorCode", errorCode);
        return e;
    }

    @Test
    void concurrentUploadsCheckEachBucketOnlyOnce() throws Exception {
        when(obsClient.headBucket("primary")).thenReturn(true);
        when(obsClient.headBucket("staging")).thenReturn(true);
        var workers = Executors.newFixedThreadPool(2);
        var allReady = new CountDownLatch(2);
        var start = new CountDownLatch(1);
        try {
            var first = workers.submit(() -> {
                allReady.countDown();
                assertTrue(start.await(5, TimeUnit.SECONDS));
                return fileStore.write("primary/one", "one");
            });
            var second = workers.submit(() -> {
                allReady.countDown();
                assertTrue(start.await(5, TimeUnit.SECONDS));
                return fileStore.write("primary/two", "two");
            });
            assertTrue(allReady.await(5, TimeUnit.SECONDS));
            start.countDown();
            assertEquals("primary/one", first.get(5, TimeUnit.SECONDS));
            assertEquals("primary/two", second.get(5, TimeUnit.SECONDS));
        } finally {
            workers.shutdownNow();
        }
        fileStore.write("staging/three", "three");
        fileStore.write("staging/four", "four");

        verify(obsClient).headBucket("primary");
        verify(obsClient).headBucket("staging");
        verify(obsClient, times(4)).putObject(any(PutObjectRequest.class));
    }

    @Test
    void retriesBucketInitializationAfterCreationFails() {
        when(obsClient.headBucket("primary")).thenReturn(false);
        when(obsClient.createBucket(any(CreateBucketRequest.class)))
            .thenThrow(new ObsException("creation failed")).thenReturn(null);

        assertThrows(AgentStudioException.class, () -> fileStore.write("primary/one", "one"));
        fileStore.write("primary/two", "two");
        fileStore.write("primary/three", "three");

        verify(obsClient, times(2)).headBucket("primary");
        verify(obsClient, times(2)).createBucket(any(CreateBucketRequest.class));
        verify(obsClient).setBucketVersioning(eq("primary"), any(BucketVersioningConfiguration.class));
        verify(obsClient, times(2)).putObject(any(PutObjectRequest.class));
    }

    @Test
    void rechecksMissingBucketOnTheNextUpload() {
        when(obsClient.headBucket("primary")).thenReturn(true, false);
        ObsException missingBucket = new ObsException("bucket removed");
        missingBucket.setErrorCode("NoSuchBucket");
        when(obsClient.putObject(any(PutObjectRequest.class))).thenReturn(null)
            .thenThrow(missingBucket).thenReturn(null);

        fileStore.write("primary/one", "one");
        assertThrows(AgentStudioException.class, () -> fileStore.write("primary/two", "two"));
        fileStore.write("primary/two", "two");

        verify(obsClient, times(2)).headBucket("primary");
        verify(obsClient).createBucket(any(CreateBucketRequest.class));
        verify(obsClient).setBucketVersioning(eq("primary"), any(BucketVersioningConfiguration.class));
        verify(obsClient, times(3)).putObject(any(PutObjectRequest.class));
    }
}

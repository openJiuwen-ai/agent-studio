/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.common.storage;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.obs.services.ObsClient;
import com.obs.services.exception.ObsException;
import com.obs.services.model.BucketVersioningConfiguration;
import com.obs.services.model.CreateBucketRequest;
import com.obs.services.model.PutObjectRequest;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

class ObsFileStoreBucketInitializationTest {
    private final ObsClient client = mock(ObsClient.class);

    private ObsFileStoreImpl store;

    @BeforeEach
    void setUp() {
        StorageProperties.Obs config = new StorageProperties.Obs();
        config.setBucket("primary");
        store = new ObsFileStoreImpl(config);
        ReflectionTestUtils.setField(store, "obsClient", client);
    }

    @Test
    void concurrentUploadsCheckEachBucketOnlyOnce() throws Exception {
        when(client.headBucket("primary")).thenReturn(true);
        when(client.headBucket("staging")).thenReturn(true);
        var workers = Executors.newFixedThreadPool(2);
        var allReady = new CountDownLatch(2);
        var start = new CountDownLatch(1);
        try {
            var first = workers.submit(() -> {
                allReady.countDown();
                assertTrue(start.await(5, TimeUnit.SECONDS));
                return store.write("primary/one", "one");
            });
            var second = workers.submit(() -> {
                allReady.countDown();
                assertTrue(start.await(5, TimeUnit.SECONDS));
                return store.write("primary/two", "two");
            });
            assertTrue(allReady.await(5, TimeUnit.SECONDS));
            start.countDown();
            assertEquals("primary/one", first.get(5, TimeUnit.SECONDS));
            assertEquals("primary/two", second.get(5, TimeUnit.SECONDS));
        } finally {
            workers.shutdownNow();
        }
        store.write("staging/three", "three");
        store.write("staging/four", "four");

        verify(client).headBucket("primary");
        verify(client).headBucket("staging");
        verify(client, times(4)).putObject(any(PutObjectRequest.class));
    }

    @Test
    void retriesBucketInitializationAfterCreationFails() {
        when(client.headBucket("primary")).thenReturn(false);
        when(client.createBucket(any(CreateBucketRequest.class)))
            .thenThrow(new ObsException("creation failed")).thenReturn(null);

        assertThrows(AgentStudioException.class, () -> store.write("primary/one", "one"));
        store.write("primary/two", "two");
        store.write("primary/three", "three");

        verify(client, times(2)).headBucket("primary");
        verify(client, times(2)).createBucket(any(CreateBucketRequest.class));
        verify(client).setBucketVersioning(eq("primary"), any(BucketVersioningConfiguration.class));
        verify(client, times(2)).putObject(any(PutObjectRequest.class));
    }

    @Test
    void recoversMissingBucketDuringTheSameUpload() {
        when(client.headBucket("primary")).thenReturn(true, false);
        ObsException missingBucket = new ObsException("bucket removed");
        missingBucket.setErrorCode("NoSuchBucket");
        when(client.putObject(any(PutObjectRequest.class))).thenReturn(null)
            .thenAnswer(call -> {
                PutObjectRequest request = call.getArgument(0);
                assertEquals('t', request.getInput().read());
                throw missingBucket;
            }).thenAnswer(call -> {
                PutObjectRequest request = call.getArgument(0);
                assertEquals("two", new String(request.getInput().readAllBytes(), StandardCharsets.UTF_8));
                return null;
            });

        store.write("primary/one", "one");
        store.write("primary/two", "two");

        verify(client, times(2)).headBucket("primary");
        verify(client).createBucket(any(CreateBucketRequest.class));
        verify(client).setBucketVersioning(eq("primary"), any(BucketVersioningConfiguration.class));
        verify(client, times(3)).putObject(any(PutObjectRequest.class));
    }

    @Test
    void streamUploadChecksTheBucketBeforeConsumingTheStream() {
        when(client.headBucket("primary")).thenReturn(true, false);
        store.write("primary/one", "one");
        store.write("primary/two", new ByteArrayInputStream(new byte[] {2}), 7);
        verify(client, times(2)).headBucket("primary");
        verify(client).createBucket(any(CreateBucketRequest.class));
    }
}

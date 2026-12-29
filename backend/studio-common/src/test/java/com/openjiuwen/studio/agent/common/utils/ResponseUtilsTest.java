/* Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved. */
package com.openjiuwen.studio.agent.common.utils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;

import java.util.concurrent.atomic.AtomicReference;

class ResponseUtilsTest {

    @AfterEach
    void tearDown() {
        ResponseUtils.clear();
    }

    @Test
    void testResponseCode_SetAndClear() {
        ResponseUtils.setResponseCode(HttpStatus.CREATED);

        assertEquals(HttpStatus.CREATED, ResponseUtils.getResponseCode());

        ResponseUtils.clear();

        assertNull(ResponseUtils.getResponseCode());
    }

    @Test
    void testHeaders_SetAndClear() {
        ResponseUtils.addHeader("X-Trace-Id", "trace-1");

        HttpHeaders headers = ResponseUtils.getHeaders();

        assertEquals("trace-1", headers.getFirst("X-Trace-Id"));

        ResponseUtils.clear();

        assertNull(ResponseUtils.getHeaders());
    }

    @Test
    void testThreadLocal_NotInheritedByChildThread() throws InterruptedException {
        ResponseUtils.setResponseCode(HttpStatus.CREATED);
        AtomicReference<HttpStatus> seenByChild = new AtomicReference<>();

        Thread child = new Thread(() -> seenByChild.set(ResponseUtils.getResponseCode()));
        child.start();
        child.join();

        assertNull(seenByChild.get());
        assertEquals(HttpStatus.CREATED, ResponseUtils.getResponseCode());
    }
}

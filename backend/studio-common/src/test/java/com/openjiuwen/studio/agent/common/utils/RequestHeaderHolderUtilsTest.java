/* Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved. */
package com.openjiuwen.studio.agent.common.utils;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.common.constant.Constants;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.junit.jupiter.api.Test;
import org.springframework.http.HttpStatus;

class RequestHeaderHolderUtilsTest {

    @Test
    void testDoFilter_ClearsResponseContextOnSuccess() throws Exception {
        RequestHeaderHolderUtils filter = new RequestHeaderHolderUtils();
        HttpServletRequest request = mock(HttpServletRequest.class);
        HttpServletResponse response = mock(HttpServletResponse.class);
        when(request.getHeader(Constants.Header.X_LANGUAGE)).thenReturn("en-US");
        FilterChain chain = (req, res) -> {
            ResponseUtils.setResponseCode(HttpStatus.CREATED);
            ResponseUtils.addHeader("X-Trace-Id", "trace-1");
        };

        filter.doFilter(request, response, chain);

        assertNull(ResponseUtils.getResponseCode());
        assertNull(ResponseUtils.getHeaders());
        assertEquals(Constants.ZH_CN, RequestHeaderHolderUtils.getRequestLanguage());
    }

    @Test
    void testDoFilter_ClearsResponseContextWhenChainThrows() throws Exception {
        RequestHeaderHolderUtils filter = new RequestHeaderHolderUtils();
        HttpServletRequest request = mock(HttpServletRequest.class);
        HttpServletResponse response = mock(HttpServletResponse.class);
        when(request.getHeader(Constants.Header.X_LANGUAGE)).thenReturn("en-US");
        FilterChain chain = (req, res) -> {
            ResponseUtils.setResponseCode(HttpStatus.CREATED);
            throw new ServletException("downstream failed");
        };

        assertThrows(ServletException.class, () -> filter.doFilter(request, response, chain));

        assertNull(ResponseUtils.getResponseCode());
        assertNull(ResponseUtils.getHeaders());
        assertEquals(Constants.ZH_CN, RequestHeaderHolderUtils.getRequestLanguage());
    }
}

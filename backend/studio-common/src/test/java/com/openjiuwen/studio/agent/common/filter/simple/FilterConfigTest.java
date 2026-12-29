/* Copyright (c) Huawei Technologies Co., Ltd. 2024-2026. All rights reserved. */
package com.openjiuwen.studio.agent.common.filter.simple;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.web.servlet.FilterRegistrationBean;

public class FilterConfigTest {

    private FilterConfig filterConfig;

    @BeforeEach
    void setUp() {
        filterConfig = new FilterConfig();
    }

    @Test
    void testSimpleAuthFilter_ReturnsRegistrationBean() {
        FilterRegistrationBean<SimpleAuthFilter> result = filterConfig.simpleAuthFilter();

        assertNotNull(result);
        assertNotNull(result.getFilter());
        assertTrue(result.getFilter() instanceof SimpleAuthFilter);
        assertEquals(Integer.MIN_VALUE + 10, result.getOrder());
        assertTrue(result.getUrlPatterns().contains("/*"));
    }

    @Test
    void testFilter_ReturnsRegistrationBean() {
        FilterRegistrationBean<SidToTokenFilter> result = filterConfig.filter();

        assertNotNull(result);
        assertNotNull(result.getFilter());
        assertTrue(result.getFilter() instanceof SidToTokenFilter);
        assertEquals(Integer.MIN_VALUE + 11, result.getOrder());
        assertTrue(result.getUrlPatterns().contains("/*"));
    }

    @Test
    void testSimpleUserContextFilter_ReturnsRegistrationBean() {
        FilterRegistrationBean<SimpleUserContextFilter> result = filterConfig.simpleUserContextFilter();

        assertNotNull(result);
        assertNotNull(result.getFilter());
        assertTrue(result.getFilter() instanceof SimpleUserContextFilter);
        assertEquals(Integer.MIN_VALUE + 12, result.getOrder());
        assertTrue(result.getUrlPatterns().contains("/*"));
    }

    @Test
    void testFilters_OrderStrictlyIncreasing() {
        int authOrder = filterConfig.simpleAuthFilter().getOrder();
        int sidToTokenOrder = filterConfig.filter().getOrder();
        int userContextOrder = filterConfig.simpleUserContextFilter().getOrder();

        assertTrue(authOrder < sidToTokenOrder);
        assertTrue(sidToTokenOrder < userContextOrder);
    }

    @Test
    void testSimpleAuthFilter_OrderLessThanUserContextFilter() {
        FilterRegistrationBean<SimpleAuthFilter> authFilter = filterConfig.simpleAuthFilter();
        FilterRegistrationBean<SimpleUserContextFilter> userContextFilter = filterConfig.simpleUserContextFilter();

        assertTrue(authFilter.getOrder() < userContextFilter.getOrder());
    }

    @Test
    void testSidToTokenFilter_OrderLessThanUserContextFilter() {
        FilterRegistrationBean<SidToTokenFilter> sidFilter = filterConfig.filter();
        FilterRegistrationBean<SimpleUserContextFilter> userContextFilter = filterConfig.simpleUserContextFilter();

        assertTrue(sidFilter.getOrder() < userContextFilter.getOrder());
    }
}

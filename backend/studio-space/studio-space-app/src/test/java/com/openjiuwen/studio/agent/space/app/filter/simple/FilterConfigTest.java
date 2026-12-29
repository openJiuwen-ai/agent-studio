package com.openjiuwen.studio.agent.space.app.filter.simple;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.openjiuwen.studio.agent.space.app.filter.OpenApiAuthFilter;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.core.annotation.Order;

class FilterConfigTest {

    private FilterConfig filterConfig;

    @BeforeEach
    void setUp() {
        filterConfig = new FilterConfig();
    }

    @Test
    void testSimpleAuthFilter_ReturnsRegistrationBean() {
        FilterRegistrationBean<SimpleAuthFilter> result = filterConfig.simpleAuthFilter();

        assertNotNull(result.getFilter());
        assertTrue(result.getFilter() instanceof SimpleAuthFilter);
        assertEquals(Integer.MIN_VALUE, result.getOrder());
        assertTrue(result.getUrlPatterns().contains("/*"));
    }

    @Test
    void testSidToTokenFilter_ReturnsRegistrationBean() {
        FilterRegistrationBean<SidToTokenFilter> result = filterConfig.filter();

        assertNotNull(result.getFilter());
        assertTrue(result.getFilter() instanceof SidToTokenFilter);
        assertEquals(Integer.MIN_VALUE + 1, result.getOrder());
        assertTrue(result.getUrlPatterns().contains("/*"));
    }

    @Test
    void testFilters_OrderStrictlyIncreasing() {
        int authOrder = filterConfig.simpleAuthFilter().getOrder();
        int sidToTokenOrder = filterConfig.filter().getOrder();

        assertTrue(authOrder < sidToTokenOrder);
    }

    @Test
    void testOpenApiAuthFilter_RunsAfterSidToTokenFilter() {
        // OpenApiAuthFilter 读 SidToTokenFilter 注入的 X-Auth-Token，顺序反了 IAM 分支取不到 token
        Order order = OpenApiAuthFilter.class.getAnnotation(Order.class);

        assertNotNull(order);
        assertTrue(order.value() > filterConfig.filter().getOrder());
    }
}

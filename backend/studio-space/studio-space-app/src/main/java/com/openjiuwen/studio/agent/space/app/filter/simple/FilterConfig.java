
package com.openjiuwen.studio.agent.space.app.filter.simple;

import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * filter注册类
 */
@Configuration
public class FilterConfig {
    // SidToTokenFilter 依赖 SimpleAuthFilter 解析出的身份，order 必须错开；数值越小越先执行。
    // 紧随其后的 OpenApiAuthFilter 要读 SidToTokenFilter 注入的 X-Auth-Token，故它排在本组之后。
    private static final int ORDER_SIMPLE_AUTH_FILTER = Integer.MIN_VALUE;

    private static final int ORDER_SID_TO_TOKEN_FILTER = ORDER_SIMPLE_AUTH_FILTER + 1;

    @Bean
    @ConditionalOnProperty(name = "env.type", havingValue = "simple")
    public FilterRegistrationBean<SimpleAuthFilter> simpleAuthFilter() {
        FilterRegistrationBean<SimpleAuthFilter> filterRegistrationBean =
            new FilterRegistrationBean<>();
        filterRegistrationBean.setFilter(new SimpleAuthFilter());
        filterRegistrationBean.addUrlPatterns("/*");
        filterRegistrationBean.setOrder(ORDER_SIMPLE_AUTH_FILTER);
        return filterRegistrationBean;
    }

    @Bean
    @ConditionalOnProperty(name = "env.type", havingValue = "simple")
    public FilterRegistrationBean<SidToTokenFilter> filter() {
        FilterRegistrationBean<SidToTokenFilter> filterRegistrationBean =
            new FilterRegistrationBean<>();
        filterRegistrationBean.setFilter(new SidToTokenFilter());
        filterRegistrationBean.addUrlPatterns("/*");
        filterRegistrationBean.setOrder(ORDER_SID_TO_TOKEN_FILTER);
        return filterRegistrationBean;
    }
}

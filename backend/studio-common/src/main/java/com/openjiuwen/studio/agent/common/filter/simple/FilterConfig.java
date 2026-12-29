/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.
 */

package com.openjiuwen.studio.agent.common.filter.simple;

import com.openjiuwen.studio.agent.common.service.simple.PocConfig;

import jakarta.annotation.PostConstruct;

import lombok.extern.slf4j.Slf4j;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.autoconfigure.condition.ConditionalOnExpression;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.web.servlet.FilterRegistrationBean;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.web.SecurityFilterChain;

/**
 * filter注册类
 * 注意：顺序不能换
 *
 */
@Slf4j
@Configuration
@ConditionalOnExpression("'simple'.equals('${env.type:}') && ''.equals('${auth.sso.validate-url:}')")
public class FilterConfig {
    // 顺序有依赖：先由 SimpleAuthFilter 解析身份写入 request，SidToTokenFilter 才能消费它，
    // SimpleUserContextFilter 最后换用户上下文；order 数值越小越先执行，三者必须严格递增。
    // 起始值避开 HIGHEST_PRECEDENCE 段：关联上下文与性能日志占用了 +0/+1，SAML 鉴权也占用 +0/+1。
    private static final int ORDER_SIMPLE_AUTH_FILTER = Integer.MIN_VALUE + 10;

    private static final int ORDER_SID_TO_TOKEN_FILTER = ORDER_SIMPLE_AUTH_FILTER + 1;

    private static final int ORDER_SIMPLE_USER_CONTEXT_FILTER = ORDER_SID_TO_TOKEN_FILTER + 1;

    @Autowired
    private PocConfig pocConfig;

    /**
     * 运行在 Simple 模式时没有任何鉴权，启动时必须让运维看到这一点。
     */
    @PostConstruct
    public void warnSimpleAuthMode() {
        log.warn("Simple auth mode is enabled: identities are taken from X-USER-ID/X-PROJECT-ID query params "
            + "or headers without verification; default user={}, default project={}",
            pocConfig.getDefaultUserId(), pocConfig.getDefaultProject());
    }

    @Bean
    public FilterRegistrationBean<SimpleAuthFilter> simpleAuthFilter() {
        FilterRegistrationBean<SimpleAuthFilter> filterRegistrationBean =
            new FilterRegistrationBean<SimpleAuthFilter>();
        filterRegistrationBean.setFilter(new SimpleAuthFilter());
        filterRegistrationBean.addUrlPatterns("/*");
        filterRegistrationBean.setOrder(ORDER_SIMPLE_AUTH_FILTER);
        return filterRegistrationBean;
    }

    @Bean
    public FilterRegistrationBean<SidToTokenFilter> filter() {
        FilterRegistrationBean<SidToTokenFilter> filterRegistrationBean =
            new FilterRegistrationBean<SidToTokenFilter>();
        filterRegistrationBean.setFilter(new SidToTokenFilter());
        filterRegistrationBean.addUrlPatterns("/*");
        filterRegistrationBean.setOrder(ORDER_SID_TO_TOKEN_FILTER);
        return filterRegistrationBean;
    }

    @Bean
    public FilterRegistrationBean<SimpleUserContextFilter> simpleUserContextFilter() {
        FilterRegistrationBean<SimpleUserContextFilter> filterRegistrationBean =
            new FilterRegistrationBean<SimpleUserContextFilter>();
        filterRegistrationBean.setFilter(new SimpleUserContextFilter());
        filterRegistrationBean.addUrlPatterns("/*");
        filterRegistrationBean.setOrder(ORDER_SIMPLE_USER_CONTEXT_FILTER);
        return filterRegistrationBean;
    }

    @Bean
    public SecurityFilterChain simpleSecurityFilterChain(HttpSecurity http) throws Exception {
        http.csrf(csrf -> csrf.disable())
            .authorizeHttpRequests(auth -> auth.anyRequest().permitAll());
        return http.build();
    }
}

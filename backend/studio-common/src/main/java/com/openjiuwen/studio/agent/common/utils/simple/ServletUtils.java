/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.
 */

package com.openjiuwen.studio.agent.common.utils.simple;

import com.openjiuwen.studio.agent.common.constant.SimpleConstants;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.SpringBeanUtils;

import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.security.NoSuchAlgorithmException;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicBoolean;

public class ServletUtils {
    private static final Logger log = LoggerFactory.getLogger(ServletUtils.class);

    private static final String COOKIE_SECURITY_ENABLE = "cookie_security_enable";

    private static final String SERVER_SSL_ENABLED = "server.ssl.enabled";

    private static final String COOKIE_SESSION_MAX_AGE_SECONDS = "cookie_session_max_age_seconds";

    private static final int DEFAULT_SESSION_MAX_AGE_SECONDS = 28800;

    private static final int MAX_SESSION_MAX_AGE_SECONDS = 2592000;

    private static final AtomicBoolean MAX_AGE_WARNED = new AtomicBoolean(false);

    /**
     * 生成sid
     *
     * @return 返回sessionId
     */
    public static String genAgentSid() {
        String sid;
        try {
            SecureRandom random = SecureRandom.getInstanceStrong();
            byte[] sidBytes = new byte[32];
            random.nextBytes(sidBytes);
            sid = HexFormat.of().withUpperCase().formatHex(sidBytes);
        } catch (NoSuchAlgorithmException e) {
            log.error("generate token id failed.");
            throw new AgentStudioException(StudioError.UNEXPECTED_ERROR);
        }
        return sid;
    }

    /**
     * 获取 agentSessionId
     *
     * @param request 请求对象
     * @return agentSessionId
     */
    public static String getAgentSid(HttpServletRequest request) {
        // 请求中用户信息变化先从attribute取，第一次会设置到attribute，后续才会设置到cookie
        if (request.getAttribute(SimpleConstants.AGENT_SID) != null) {
            return request.getAttribute(SimpleConstants.AGENT_SID).toString();
        }
        Cookie[] cookies = request.getCookies();
        Optional<Cookie> agentSid = Optional.empty();
        if (cookies != null && cookies.length > 0) {
            agentSid =
                Arrays.stream(cookies).filter(c -> c.getName().equalsIgnoreCase(SimpleConstants.AGENT_SID)).findFirst();
        }
        if (agentSid.isPresent()) {
            return agentSid.get().getValue();
        } else {
            return null;
        }
    }

    /**
     * sid设置到cookie
     *
     * @param httpServletRequest 请求对象
     * @param httpServletResponse http响应
     * @param sid agent sessionId
     */
    public static void setSidToCookie(HttpServletRequest httpServletRequest, HttpServletResponse httpServletResponse,
        String sid) {
        // 将该Cookie添加到响应:
        httpServletResponse.addCookie(buildAgentSidCookie(httpServletRequest, sid));
    }

    /**
     * 构建agentSid cookie
     *
     * @param httpServletRequest 请求对象
     * @param sid
     * @return
     */
    public static Cookie buildAgentSidCookie(HttpServletRequest httpServletRequest, String sid) {
        Cookie cookie = new Cookie(SimpleConstants.AGENT_SID, sid);
        setCookieSecurity(httpServletRequest, cookie);
        // 该Cookie生效的路径范围:
        cookie.setPath("/");
        // 该Cookie有效期:
        cookie.setMaxAge(sessionMaxAgeSeconds());
        return cookie;
    }

    /**
     * 删除sid cookie
     *
     * @param httpServletRequest 请求对象
     * @param httpServletResponse 响应对象
     */
    public static void deleteSidCookie(HttpServletRequest httpServletRequest, HttpServletResponse httpServletResponse) {
        Cookie delCookie = new Cookie(SimpleConstants.AGENT_SID, "");
        delCookie.setMaxAge(0);
        delCookie.setPath("/");
        setCookieSecurity(httpServletRequest, delCookie);
        httpServletResponse.addCookie(delCookie);
    }

    private static int sessionMaxAgeSeconds() {
        String configured = SpringBeanUtils.getProperty(COOKIE_SESSION_MAX_AGE_SECONDS,
            String.valueOf(DEFAULT_SESSION_MAX_AGE_SECONDS));
        if (configured == null || configured.isBlank()) {
            return DEFAULT_SESSION_MAX_AGE_SECONDS;
        }
        try {
            int maxAge = Integer.parseInt(configured.trim());
            if (maxAge <= 0) {
                warnInvalidMaxAge(configured);
                return DEFAULT_SESSION_MAX_AGE_SECONDS;
            }
            if (maxAge > MAX_SESSION_MAX_AGE_SECONDS) {
                warnInvalidMaxAge(configured);
                return MAX_SESSION_MAX_AGE_SECONDS;
            }
            return maxAge;
        } catch (NumberFormatException e) {
            warnInvalidMaxAge(configured);
            return DEFAULT_SESSION_MAX_AGE_SECONDS;
        }
    }

    private static void warnInvalidMaxAge(String configured) {
        // 非法配置在每次请求都会走到这里，只提示一次避免刷日志
        if (MAX_AGE_WARNED.compareAndSet(false, true)) {
            log.warn("Invalid {}: {}, expected 1~{} seconds", COOKIE_SESSION_MAX_AGE_SECONDS, configured,
                MAX_SESSION_MAX_AGE_SECONDS);
        }
    }

    private static void setCookieSecurity(HttpServletRequest httpServletRequest, Cookie cookie) {
        // 网关终止 TLS 时 server.ssl.enabled 为 false，此时按请求实际协议决定是否加 Secure
        cookie.setSecure(propertyEnabled(COOKIE_SECURITY_ENABLE, true)
            && (isHttps(httpServletRequest) || propertyEnabled(SERVER_SSL_ENABLED, false)));
    }

    private static boolean isHttps(HttpServletRequest httpServletRequest) {
        if (httpServletRequest == null) {
            return false;
        }
        if (httpServletRequest.isSecure()) {
            return true;
        }
        String forwardedProto = httpServletRequest.getHeader("X-Forwarded-Proto");
        if (forwardedProto == null) {
            return false;
        }
        // 多级代理时该头形如 "https, http"，只认第一段；该头由客户端可控，不能假设一定有内容
        int commaIndex = forwardedProto.indexOf(',');
        String firstProto = commaIndex >= 0 ? forwardedProto.substring(0, commaIndex) : forwardedProto;
        return "https".equalsIgnoreCase(firstProto.trim());
    }

    private static boolean propertyEnabled(String key, boolean defaultValue) {
        String value = SpringBeanUtils.getProperty(key, String.valueOf(defaultValue));
        return value == null ? defaultValue : Boolean.parseBoolean(value.trim());
    }

}

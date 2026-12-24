/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
 */

package com.openjiuwen.studio.agent.common.config;

import lombok.Data;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

/**
 * RDC (Registry & Discovery Center) 接入配置
 *
 * <p>FEAT-131: 低码发布即可被高码调用（被调方向）</p>
 * <p>配置前缀: rdc</p>
 */
@Data
@Component
@ConfigurationProperties(prefix = "rdc")
public class RdcProperties {

    /**
     * 是否启用 A2A 注册（灰度开关，默认关闭）
     */
    private boolean enabled = false;

    /**
     * RDC 服务地址
     */
    private String baseUrl;

    /**
     * 平台级统一租户 ID（manager 与 RDC 内部交互携带，不构成对外契约）
     */
    private String tenantId;

    /**
     * RDC 认证 Bearer Token
     */
    private String token;

    /**
     * HTTP 调用超时（毫秒）
     */
    private int timeoutMs = 10000;

    /**
     * 心跳请求 HTTP 超时（毫秒），独立于 timeoutMs
     *
     * <p>心跳由定时任务批量提交且有外层 5s 的 orTimeout 保护，但 Java HttpClient 的请求超时
     * 不会被外层取消传递，若沿用 10s 的 timeoutMs，RDC 不可达时底层请求仍会占住连接直到超时，
     * 因此心跳单独使用更短的超时。</p>
     */
    private int heartbeatTimeoutMs = 5000;

    /**
     * runtime 存活探活地址（如 http://studio-runtime:31014/v1/health）
     *
     * <p>须指向 runtime 主端口：31016 是 A2A adapter 端口，只放行 /a2a 路径，/v1/health 会返回 404。
     * 配置后每轮心跳前先 GET 该地址：连接失败、超时或返回非 2xx 则跳过本轮心跳，实例 TTL 到期后由 RDC 自动下线，
     * 避免 runtime 宕机期间 manager 仍持续续期、调用方持续拿到不可达地址；404 视为配置错误，仅告警不阻断心跳。
     * 为空则不探活（保持原有行为）。</p>
     */
    private String runtimeHealthUrl;

    /**
     * runtime 探活 HTTP 超时（毫秒）
     */
    private int healthTimeoutMs = 2000;

    /**
     * runtime 对外可达地址（用于 Agent Card 的 url 字段）
     */
    private String runtimeBaseUrl;

    /**
     * runtime 监听端口
     */
    private int runtimePort;

    /**
     * A2A 服务面路径（默认 /a2a）
     */
    private String endpointPath = "/a2a";

    /**
     * 判断配置是否完整可用
     */
    public boolean isConfigured() {
        return enabled && baseUrl != null && !baseUrl.isBlank()
            && tenantId != null && !tenantId.isBlank()
            && token != null && !token.isBlank()
            && runtimePort > 0
            && runtimeBaseUrl != null && !runtimeBaseUrl.isBlank();
    }
}

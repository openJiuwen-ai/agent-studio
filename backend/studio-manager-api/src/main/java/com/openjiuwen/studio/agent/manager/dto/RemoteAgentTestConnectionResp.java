/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.dto;

import com.fasterxml.jackson.annotation.JsonProperty;

import io.swagger.annotations.ApiModel;
import io.swagger.v3.oas.annotations.media.Schema;

import jakarta.validation.Valid;

import org.springframework.validation.annotation.Validated;

import java.io.Serializable;
import java.util.List;
import java.util.Objects;

/**
 * 远程Agent测试连接响应
 */
@ApiModel(description = "远程Agent测试连接响应")
@Validated
public class RemoteAgentTestConnectionResp implements Serializable {
    private static final long serialVersionUID = 1L;

    @JsonProperty("success")
    @Schema(description = "是否成功", example = "true")
    private Boolean success = null;

    @JsonProperty("agent_name")
    @Schema(description = "对端Agent名称（成功时返回）", example = "研报分析Agent")
    private String agentName = null;

    @JsonProperty("skills")
    @Schema(description = "技能列表（成功时返回）")
    @Valid
    private List<String> skills = null;

    @JsonProperty("latency_ms")
    @Schema(description = "延迟毫秒（直连模式成功时返回）", example = "42")
    private Long latencyMs = null;

    @JsonProperty("healthy_instances")
    @Schema(description = "健康实例数（选卡模式成功时返回）", example = "3")
    private Integer healthyInstances = null;

    @JsonProperty("reason")
    @Schema(description = "失败原因（失败时返回）", example = "unreachable")
    private String reason = null;

    @JsonProperty("auth_verified")
    @Schema(description = "鉴权是否已校验（直连模式选择 api_key/bearer 时为 false：仅验证可达性，凭证在运行时解析）")
    private Boolean authVerified = null;

    public Boolean getSuccess() {
        return success;
    }

    public RemoteAgentTestConnectionResp setSuccess(Boolean success) {
        this.success = success;
        return this;
    }

    public String getAgentName() {
        return agentName;
    }

    public RemoteAgentTestConnectionResp setAgentName(String agentName) {
        this.agentName = agentName;
        return this;
    }

    public List<String> getSkills() {
        return skills;
    }

    public RemoteAgentTestConnectionResp setSkills(List<String> skills) {
        this.skills = skills;
        return this;
    }

    public Long getLatencyMs() {
        return latencyMs;
    }

    public RemoteAgentTestConnectionResp setLatencyMs(Long latencyMs) {
        this.latencyMs = latencyMs;
        return this;
    }

    public Integer getHealthyInstances() {
        return healthyInstances;
    }

    public RemoteAgentTestConnectionResp setHealthyInstances(Integer healthyInstances) {
        this.healthyInstances = healthyInstances;
        return this;
    }

    public String getReason() {
        return reason;
    }

    public RemoteAgentTestConnectionResp setReason(String reason) {
        this.reason = reason;
        return this;
    }

    public Boolean getAuthVerified() {
        return authVerified;
    }

    public RemoteAgentTestConnectionResp setAuthVerified(Boolean authVerified) {
        this.authVerified = authVerified;
        return this;
    }

    @Override
    public boolean equals(Object o) {
        if (this == o) {
            return true;
        }
        if (o == null || getClass() != o.getClass()) {
            return false;
        }
        RemoteAgentTestConnectionResp that = (RemoteAgentTestConnectionResp) o;
        return Objects.equals(this.success, that.success);
    }

    @Override
    public int hashCode() {
        return Objects.hash(success);
    }
}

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
 * 远程Agent目录项
 */
@ApiModel(description = "远程Agent目录项")
@Validated
public class RemoteAgentDirectoryItemDto implements Serializable {
    private static final long serialVersionUID = 1L;

    @JsonProperty("agent_id")
    @Schema(description = "Agent逻辑ID", example = "agent-research-001")
    private String agentId = null;

    @JsonProperty("name")
    @Schema(description = "Agent名称", example = "研报分析Agent")
    private String name = null;

    @JsonProperty("description")
    @Schema(description = "Agent描述", example = "提供研报分析与摘要能力")
    private String description = null;

    @JsonProperty("skills")
    @Schema(description = "技能列表")
    @Valid
    private List<String> skills = null;

    @JsonProperty("owner")
    @Schema(description = "所有者", example = "team-alpha")
    private String owner = null;

    @JsonProperty("healthy_instances")
    @Schema(description = "健康实例数；健康检查超时未完成时为 null", example = "3")
    private Integer healthyInstances = null;

    @JsonProperty("status")
    @Schema(description = "状态：online/offline/no_instances/health_check_unknown（健康检查超时未完成）", example = "online")
    private String status = null;

    @JsonProperty("version_labels")
    @Schema(description = "可用版本标签列表")
    @Valid
    private List<String> versionLabels = null;

    @JsonProperty("card_version")
    @Schema(description = "card版本", example = "1.0.0")
    private String cardVersion = null;

    public String getAgentId() {
        return agentId;
    }

    public RemoteAgentDirectoryItemDto setAgentId(String agentId) {
        this.agentId = agentId;
        return this;
    }

    public String getName() {
        return name;
    }

    public RemoteAgentDirectoryItemDto setName(String name) {
        this.name = name;
        return this;
    }

    public String getDescription() {
        return description;
    }

    public RemoteAgentDirectoryItemDto setDescription(String description) {
        this.description = description;
        return this;
    }

    public List<String> getSkills() {
        return skills;
    }

    public RemoteAgentDirectoryItemDto setSkills(List<String> skills) {
        this.skills = skills;
        return this;
    }

    public String getOwner() {
        return owner;
    }

    public RemoteAgentDirectoryItemDto setOwner(String owner) {
        this.owner = owner;
        return this;
    }

    public Integer getHealthyInstances() {
        return healthyInstances;
    }

    public RemoteAgentDirectoryItemDto setHealthyInstances(Integer healthyInstances) {
        this.healthyInstances = healthyInstances;
        return this;
    }

    public String getStatus() {
        return status;
    }

    public RemoteAgentDirectoryItemDto setStatus(String status) {
        this.status = status;
        return this;
    }

    public List<String> getVersionLabels() {
        return versionLabels;
    }

    public RemoteAgentDirectoryItemDto setVersionLabels(List<String> versionLabels) {
        this.versionLabels = versionLabels;
        return this;
    }

    public String getCardVersion() {
        return cardVersion;
    }

    public RemoteAgentDirectoryItemDto setCardVersion(String cardVersion) {
        this.cardVersion = cardVersion;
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
        RemoteAgentDirectoryItemDto that = (RemoteAgentDirectoryItemDto) o;
        return Objects.equals(this.agentId, that.agentId);
    }

    @Override
    public int hashCode() {
        return Objects.hash(agentId);
    }
}

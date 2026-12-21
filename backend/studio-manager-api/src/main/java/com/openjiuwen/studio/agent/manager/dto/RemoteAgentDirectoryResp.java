/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.dto;

import com.fasterxml.jackson.annotation.JsonProperty;

import io.swagger.annotations.ApiModel;
import io.swagger.v3.oas.annotations.media.Schema;

import jakarta.validation.Valid;
import jakarta.validation.constraints.Size;

import org.springframework.validation.annotation.Validated;

import java.io.Serializable;
import java.util.List;
import java.util.Objects;

/**
 * 远程Agent目录列表响应
 */
@ApiModel(description = "远程Agent目录列表响应")
@Validated
public class RemoteAgentDirectoryResp implements Serializable {
    private static final long serialVersionUID = 1L;

    @JsonProperty("agents")
    @Schema(description = "Agent目录列表")
    @Valid
    @Size
    private List<RemoteAgentDirectoryItemDto> agents = null;

    @JsonProperty("total")
    @Schema(description = "总数", example = "1")
    private Long total = null;

    @JsonProperty("rdc_available")
    @Schema(description = "RDC接入是否可用", example = "true")
    private Boolean rdcAvailable = null;

    public List<RemoteAgentDirectoryItemDto> getAgents() {
        return agents;
    }

    public RemoteAgentDirectoryResp setAgents(List<RemoteAgentDirectoryItemDto> agents) {
        this.agents = agents;
        return this;
    }

    public Long getTotal() {
        return total;
    }

    public RemoteAgentDirectoryResp setTotal(Long total) {
        this.total = total;
        return this;
    }

    public Boolean getRdcAvailable() {
        return rdcAvailable;
    }

    public RemoteAgentDirectoryResp setRdcAvailable(Boolean rdcAvailable) {
        this.rdcAvailable = rdcAvailable;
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
        RemoteAgentDirectoryResp that = (RemoteAgentDirectoryResp) o;
        return Objects.equals(this.agents, that.agents) && Objects.equals(this.total, that.total)
            && Objects.equals(this.rdcAvailable, that.rdcAvailable);
    }

    @Override
    public int hashCode() {
        return Objects.hash(agents, total, rdcAvailable);
    }
}

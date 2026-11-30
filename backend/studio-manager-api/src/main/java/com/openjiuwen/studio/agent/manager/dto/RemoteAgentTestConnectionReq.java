/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.dto;

import com.fasterxml.jackson.annotation.JsonProperty;

import io.swagger.annotations.ApiModel;
import io.swagger.v3.oas.annotations.media.Schema;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;

import org.springframework.validation.annotation.Validated;

import java.io.Serializable;
import java.util.Map;
import java.util.Objects;

/**
 * 远程Agent测试连接请求
 */
@ApiModel(description = "远程Agent测试连接请求")
@Validated
public class RemoteAgentTestConnectionReq implements Serializable {
    private static final long serialVersionUID = 1L;

    @JsonProperty("addressing_mode")
    @Schema(description = "寻址模式：direct/rdc_card", example = "direct", required = true)
    @NotNull
    private String addressingMode = null;

    @JsonProperty("direct")
    @Schema(description = "直连配置")
    @Valid
    private Map<String, Object> direct = null;

    @JsonProperty("rdc_card")
    @Schema(description = "RDC选卡配置")
    @Valid
    private Map<String, Object> rdcCard = null;

    public String getAddressingMode() {
        return addressingMode;
    }

    public RemoteAgentTestConnectionReq setAddressingMode(String addressingMode) {
        this.addressingMode = addressingMode;
        return this;
    }

    public Map<String, Object> getDirect() {
        return direct;
    }

    public RemoteAgentTestConnectionReq setDirect(Map<String, Object> direct) {
        this.direct = direct;
        return this;
    }

    public Map<String, Object> getRdcCard() {
        return rdcCard;
    }

    public RemoteAgentTestConnectionReq setRdcCard(Map<String, Object> rdcCard) {
        this.rdcCard = rdcCard;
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
        RemoteAgentTestConnectionReq that = (RemoteAgentTestConnectionReq) o;
        return Objects.equals(this.addressingMode, that.addressingMode);
    }

    @Override
    public int hashCode() {
        return Objects.hash(addressingMode);
    }
}

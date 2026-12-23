/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.dto;

import com.fasterxml.jackson.annotation.JsonIgnore;
import com.fasterxml.jackson.annotation.JsonProperty;

import io.swagger.annotations.ApiModel;
import io.swagger.v3.oas.annotations.media.Schema;

import jakarta.validation.constraints.AssertTrue;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Size;

import org.springframework.validation.annotation.Validated;

import java.io.Serializable;
import java.util.Objects;

/**
 * 超长上下文压缩配置（Issue #1475）。
 *
 * <p>JSON 字段名与 IR `configs.context.compression` 完全一致（camelCase），
 * 使实体可直接透传进 IR，无需逐字段适配。</p>
 *
 * <p>阈值字段在入口即校验正数：运行时对非法值仅是静默禁用压缩（且相关日志默认被
 * 过滤），用户无从得知配置未生效，必须在保存时给出明确错误。</p>
 */
@ApiModel(description = "超长上下文压缩配置。")

@Validated

public class ContextCompressionConfig implements Serializable {
    private static final long serialVersionUID = 1L;

    /**
     * 自定义摘要提示词长度上限：该提示词随每次压缩作为 system 消息发给模型
     */
    private static final int SUMMARY_PROMPT_MAX_LENGTH = 20000;

    @JsonProperty("enable")
    @Schema(description = "是否启用上下文压缩", example = "false")
    private Boolean enable = false;

    @JsonProperty("tokensThreshold")
    @Schema(description = "触发 LLM 摘要压缩的上下文 token 阈值", example = "10000")
    @Min(value = 1, message = "tokensThreshold 必须大于 0")
    private Integer tokensThreshold = 10000;

    @JsonProperty("messagesThreshold")
    @Schema(description = "触发压缩的上下文消息数阈值", example = "200")
    @Min(value = 1, message = "messagesThreshold 必须大于 0")
    private Integer messagesThreshold = 200;

    @JsonProperty("messagesToKeep")
    @Schema(description = "压缩时保持原样的最近消息条数", example = "30")
    @Min(value = 1, message = "messagesToKeep 必须大于 0")
    private Integer messagesToKeep = 30;

    @JsonProperty("keepLastRound")
    @Schema(description = "压缩时保护最后一个完整对话轮次", example = "true")
    private Boolean keepLastRound = true;

    @JsonProperty("compressionTargetTokens")
    @Schema(description = "压缩摘要的目标 token 长度", example = "1800")
    @Min(value = 1, message = "compressionTargetTokens 必须大于 0")
    private Integer compressionTargetTokens = 1800;

    @JsonProperty("toolResultTokensThreshold")
    @Schema(description = "单轮工具结果 token 预算，超限触发规则裁剪", example = "8000")
    @Min(value = 1, message = "toolResultTokensThreshold 必须大于 0")
    private Integer toolResultTokensThreshold = 8000;

    @JsonProperty("enableRecall")
    @Schema(description = "是否启用压缩归档回召（预留，默认关闭）", example = "false")
    private Boolean enableRecall = false;

    @JsonProperty("summaryPrompt")
    @Schema(description = "自定义摘要提示词；{history} 为待压缩对话占位符，{target_tokens} 为目标长度占位符",
        example = "")
    @Size(max = SUMMARY_PROMPT_MAX_LENGTH, message = "summaryPrompt 长度不能超过 20000 个字符")
    private String summaryPrompt = null;

    public Boolean getEnable() {
        return enable;
    }

    public ContextCompressionConfig setEnable(Boolean enable) {
        this.enable = enable;
        return this;
    }

    public Integer getTokensThreshold() {
        return tokensThreshold;
    }

    public ContextCompressionConfig setTokensThreshold(Integer tokensThreshold) {
        this.tokensThreshold = tokensThreshold;
        return this;
    }

    public Integer getMessagesThreshold() {
        return messagesThreshold;
    }

    public ContextCompressionConfig setMessagesThreshold(Integer messagesThreshold) {
        this.messagesThreshold = messagesThreshold;
        return this;
    }

    public Integer getMessagesToKeep() {
        return messagesToKeep;
    }

    public ContextCompressionConfig setMessagesToKeep(Integer messagesToKeep) {
        this.messagesToKeep = messagesToKeep;
        return this;
    }

    public Boolean getKeepLastRound() {
        return keepLastRound;
    }

    public ContextCompressionConfig setKeepLastRound(Boolean keepLastRound) {
        this.keepLastRound = keepLastRound;
        return this;
    }

    /**
     * 跨字段校验：messagesThreshold 必须大于 messagesToKeep（与运行时两条链路的约束一致，
     * 非法组合在保存时即拒绝，避免 ReAct 静默禁用、Controller 抛错的不一致）。
     * 任一为 null 时交由缺省值兜底，不做比较；@JsonIgnore 避免被序列化为响应字段。
     */
    @JsonIgnore
    @AssertTrue(message = "messagesThreshold 必须大于 messagesToKeep")
    public boolean isThresholdOrderValid() {
        return messagesThreshold == null || messagesToKeep == null || messagesThreshold > messagesToKeep;
    }

    public Integer getCompressionTargetTokens() {
        return compressionTargetTokens;
    }

    public ContextCompressionConfig setCompressionTargetTokens(Integer compressionTargetTokens) {
        this.compressionTargetTokens = compressionTargetTokens;
        return this;
    }

    public Integer getToolResultTokensThreshold() {
        return toolResultTokensThreshold;
    }

    public ContextCompressionConfig setToolResultTokensThreshold(Integer toolResultTokensThreshold) {
        this.toolResultTokensThreshold = toolResultTokensThreshold;
        return this;
    }

    public Boolean getEnableRecall() {
        return enableRecall;
    }

    public ContextCompressionConfig setEnableRecall(Boolean enableRecall) {
        this.enableRecall = enableRecall;
        return this;
    }

    public String getSummaryPrompt() {
        return summaryPrompt;
    }

    public ContextCompressionConfig setSummaryPrompt(String summaryPrompt) {
        this.summaryPrompt = summaryPrompt;
        return this;
    }

    @Override
    public String toString() {
        StringBuilder sb = new StringBuilder();
        sb.append("class ContextCompressionConfig {\n");
        sb.append("    enable: ").append(toIndentedString(enable)).append("\n");
        sb.append("    tokensThreshold: ").append(toIndentedString(tokensThreshold)).append("\n");
        sb.append("    messagesThreshold: ").append(toIndentedString(messagesThreshold)).append("\n");
        sb.append("    messagesToKeep: ").append(toIndentedString(messagesToKeep)).append("\n");
        sb.append("    keepLastRound: ").append(toIndentedString(keepLastRound)).append("\n");
        sb.append("    compressionTargetTokens: ").append(toIndentedString(compressionTargetTokens))
            .append("\n");
        sb.append("    toolResultTokensThreshold: ").append(toIndentedString(toolResultTokensThreshold))
            .append("\n");
        sb.append("    enableRecall: ").append(toIndentedString(enableRecall)).append("\n");
        sb.append("    summaryPrompt: ").append(toIndentedString(summaryPrompt)).append("\n");
        sb.append("}");
        return sb.toString();
    }

    @Override
    public boolean equals(Object o) {
        if (this == o) {
            return true;
        }
        if (o == null || getClass() != o.getClass()) {
            return false;
        }
        ContextCompressionConfig that = (ContextCompressionConfig) o;
        return Objects.equals(this.enable, that.enable) && Objects.equals(this.tokensThreshold,
            that.tokensThreshold) && Objects.equals(this.messagesThreshold, that.messagesThreshold)
            && Objects.equals(this.messagesToKeep, that.messagesToKeep) && Objects.equals(
            this.keepLastRound, that.keepLastRound) && Objects.equals(this.compressionTargetTokens,
            that.compressionTargetTokens) && Objects.equals(this.toolResultTokensThreshold,
            that.toolResultTokensThreshold) && Objects.equals(this.enableRecall, that.enableRecall)
            && Objects.equals(this.summaryPrompt, that.summaryPrompt);
    }

    @Override
    public int hashCode() {
        return Objects.hash(enable, tokensThreshold, messagesThreshold, messagesToKeep, keepLastRound,
            compressionTargetTokens, toolResultTokensThreshold, enableRecall, summaryPrompt);
    }

    /**
     * Convert the given object to string with each line indented by 4 spaces
     * (except the first line).
     */
    private String toIndentedString(Object o) {
        if (o == null) {
            return "null";
        }
        return o.toString().replace("\n", "\n    ");
    }
}

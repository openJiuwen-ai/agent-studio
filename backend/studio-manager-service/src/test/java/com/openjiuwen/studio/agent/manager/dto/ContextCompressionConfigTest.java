/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.dto;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.ObjectMapper;
import jakarta.validation.ConstraintViolation;
import jakarta.validation.Validation;
import jakarta.validation.Validator;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * ContextCompressionConfig（Issue #1475）Bean Validation 单元测试。
 *
 * <p>阈值必须为正数：运行时对 0/负值仅静默禁用压缩，入口必须明确拒绝；
 * 自定义摘要提示词随每次压缩发给模型，需有长度上限。</p>
 */
class ContextCompressionConfigTest {

    /** 进程级共享的校验器：无状态、线程安全，测试进程退出时随之释放。 */
    private static final Validator VALIDATOR = Validation.buildDefaultValidatorFactory().getValidator();

    private static Set<String> violationProperties(ContextCompressionConfig config) {
        Set<String> properties = new HashSet<>();
        Set<ConstraintViolation<ContextCompressionConfig>> violations = VALIDATOR.validate(config);
        for (ConstraintViolation<ContextCompressionConfig> violation : violations) {
            properties.add(violation.getPropertyPath().toString());
        }
        return properties;
    }

    private static List<String> sortedViolationProperties(ContextCompressionConfig config) {
        List<String> properties = new ArrayList<>(violationProperties(config));
        properties.sort(String::compareTo);
        return properties;
    }

    @Test
    void testDefaults_ShouldPassValidation() {
        assertTrue(violationProperties(new ContextCompressionConfig()).isEmpty(), "默认值应全部合法");
    }

    @Test
    void testFrontendPayload_ShouldPassValidation() {
        // 与 model-config-tip 组件 buildCompressionPayload 的载荷一致
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setEnable(true);
        config.setTokensThreshold(1000);
        config.setMessagesToKeep(4);
        config.setCompressionTargetTokens(200);
        config.setSummaryPrompt("压缩：{history}，不超过 {target_tokens} tokens");

        assertTrue(violationProperties(config).isEmpty(), "前端合法载荷不应被拦截");
    }

    @ParameterizedTest
    @ValueSource(ints = {0, -1, Integer.MIN_VALUE})
    void testNonPositiveThresholds_ShouldBeRejected(int value) {
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setTokensThreshold(value);
        config.setMessagesThreshold(value);
        config.setMessagesToKeep(value);
        config.setCompressionTargetTokens(value);
        config.setToolResultTokensThreshold(value);

        assertEquals(
            List.of("compressionTargetTokens", "messagesThreshold", "messagesToKeep",
                "thresholdOrderValid", "tokensThreshold", "toolResultTokensThreshold"),
            sortedViolationProperties(config),
            "五个阈值字段的非正值都应在保存时被拒绝，且同值触发跨字段顺序校验，而非落到运行时静默禁用");
    }

    @Test
    void testNullThresholds_ShouldPassValidation() {
        // @Min 对 null 放行：未传的字段保持 null，由序列化层按缺省处理
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setTokensThreshold(null);
        config.setSummaryPrompt(null);

        assertTrue(violationProperties(config).isEmpty());
    }

    @Test
    void testMessagesThresholdNotGreaterThanKeep_ShouldBeRejected() {
        // 与运行时约束一致：messagesThreshold 必须大于 messagesToKeep，非法组合在保存时即拒绝
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setMessagesThreshold(10);
        config.setMessagesToKeep(10);

        assertEquals(Set.of("thresholdOrderValid"), violationProperties(config));

        config.setMessagesToKeep(9);
        assertTrue(violationProperties(config).isEmpty(), "严格大于即合法");
    }

    @Test
    void testThresholdOrderRuleNotSerialized() throws Exception {
        // @JsonIgnore：校验用 getter 不得泄漏为 JSON 字段
        ContextCompressionConfig config = new ContextCompressionConfig();
        String json = new ObjectMapper().writeValueAsString(config);

        assertFalse(json.contains("thresholdOrderValid"), json);
    }

    @Test
    void testSummaryPromptAtLimit_ShouldPassValidation() {
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setSummaryPrompt("a".repeat(20000));

        assertTrue(violationProperties(config).isEmpty());
    }

    @Test
    void testOversizedSummaryPrompt_ShouldBeRejected() {
        ContextCompressionConfig config = new ContextCompressionConfig();
        config.setSummaryPrompt("a".repeat(20001));

        assertEquals(Set.of("summaryPrompt"), violationProperties(config));
    }
}

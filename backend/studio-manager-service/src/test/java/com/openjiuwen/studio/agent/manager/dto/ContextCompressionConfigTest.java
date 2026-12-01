/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.dto;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import jakarta.validation.ConstraintViolation;
import jakarta.validation.Validation;
import jakarta.validation.Validator;
import jakarta.validation.ValidatorFactory;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;

/**
 * ContextCompressionConfig（Issue #1475）Bean Validation 单元测试。
 *
 * <p>阈值必须为正数：运行时对 0/负值仅静默禁用压缩，入口必须明确拒绝；
 * 自定义摘要提示词随每次压缩发给模型，需有长度上限。</p>
 */
class ContextCompressionConfigTest {

    private static ValidatorFactory validatorFactory;

    private static Validator validator;

    @BeforeAll
    static void setUpValidator() {
        validatorFactory = Validation.buildDefaultValidatorFactory();
        validator = validatorFactory.getValidator();
    }

    @AfterAll
    static void tearDownValidator() {
        if (validatorFactory != null) {
            validatorFactory.close();
        }
    }

    private static Set<String> violationProperties(ContextCompressionConfig config) {
        Set<ConstraintViolation<ContextCompressionConfig>> violations = validator.validate(config);
        return violations.stream()
            .map(v -> v.getPropertyPath().toString())
            .collect(Collectors.toSet());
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

        Set<String> violated = violationProperties(config);

        assertEquals(
            List.of("compressionTargetTokens", "messagesThreshold", "messagesToKeep",
                "tokensThreshold", "toolResultTokensThreshold"),
            violated.stream().sorted().collect(Collectors.toList()),
            "五个阈值字段的非正值都应在保存时被拒绝，而非落到运行时静默禁用");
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

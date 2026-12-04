/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.auth;

import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo;
import com.openjiuwen.studio.agent.common.dto.auth.OauthInfo;

import java.util.HashMap;
import java.util.List;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.DisplayName;
import org.junit.jupiter.api.Nested;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * #1785 「有效鉴权」统一判定回归：
 *
 * 空鉴权对象（auth_info={}，前端无鉴权时提交的形态）此前被
 * `authInfo != null` 判定为有鉴权，导致导出 requires_auth_configuration=true
 * 且空对象原样落库。判定须区分三种形态：
 * - null：无鉴权；
 * - {} 或所有鉴权字段均为空（含嵌套空对象）：无鉴权；
 * - 至少存在一个实际鉴权字段：有鉴权。
 */
@DisplayName("McpBaseImpl 有效鉴权判定与空对象归一化")
class McpBaseImplAuthEffectiveTest {

    private McpBaseImpl mcpBase;

    @BeforeEach
    void setUp() {
        mcpBase = new McpBaseImpl();
    }

    // ================================================================ helpers

    private static AuthInfo serviceAuth() {
        AuthInfo authInfo = new AuthInfo();
        authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
        authInfo.setDomain(AuthInfo.DomainEnum.HEADERS);
        AuthKeyInfo keyInfo = new AuthKeyInfo();
        keyInfo.setTargetName("Authorization");
        keyInfo.setAuthKey("secret-key");
        authInfo.setAuthKeys(List.of(keyInfo));
        return authInfo;
    }

    // ================================================================ hasEffectiveAuthInfo

    @Nested
    @DisplayName("hasEffectiveAuthInfo")
    class HasEffectiveAuthInfo {

        @Test
        @DisplayName("null 鉴权 → 无效")
        void nullAuthIsNotEffective() {
            assertFalse(mcpBase.hasEffectiveAuthInfo(null));
        }

        @Test
        @DisplayName("#1785: 空对象 {} → 无效（不得按非 null 判有鉴权）")
        void emptyObjectIsNotEffective() {
            assertFalse(mcpBase.hasEffectiveAuthInfo(new AuthInfo()));
        }

        @Test
        @DisplayName("配置 scope（如 SERVICE）→ 有效")
        void scopeIsEffective() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setScope(AuthInfo.ScopeEnum.SERVICE);
            assertTrue(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("无 scope 但 auth_keys 非空 → 有效")
        void authKeysWithoutScopeAreEffective() {
            AuthInfo authInfo = new AuthInfo();
            AuthKeyInfo keyInfo = new AuthKeyInfo();
            keyInfo.setTargetName("Authorization");
            keyInfo.setAuthKey("secret-key");
            authInfo.setAuthKeys(List.of(keyInfo));
            assertTrue(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("无 scope 但 iam_credentials 非空 → 有效")
        void iamCredentialsWithoutScopeAreEffective() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setIamCredentials(new HashMap<>(java.util.Map.of("ak", "sk-value")));
            assertTrue(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("空 iam_credentials map → 无效")
        void emptyIamCredentialsMapIsNotEffective() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setIamCredentials(new HashMap<>());
            assertFalse(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("PR 2827 评审: iam_credentials 键存在但值全空白 → 无效（与其他嵌套对象口径一致）")
        void blankIamCredentialsValuesAreNotEffective() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setIamCredentials(new HashMap<>(java.util.Map.of("account", "", "secret", " ")));
            assertFalse(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("嵌套空对象（custom_oauth={}）→ 无效（不能只判嵌套对象非 null）")
        void emptyNestedOauthIsNotEffective() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setCustomOauth(new OauthInfo());
            assertFalse(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("嵌套对象含实际字段（custom_oauth 有 endpoint_url）→ 有效")
        void oauthWithEndpointIsEffective() {
            AuthInfo authInfo = new AuthInfo();
            OauthInfo oauth = new OauthInfo();
            oauth.setEndpointUrl("https://example.com/oauth/token");
            authInfo.setCustomOauth(oauth);
            assertTrue(mcpBase.hasEffectiveAuthInfo(authInfo));
        }

        @Test
        @DisplayName("实际 SERVICE 鉴权配置 → 有效")
        void serviceAuthIsEffective() {
            assertTrue(mcpBase.hasEffectiveAuthInfo(serviceAuth()));
        }
    }

    // ================================================================ normalizeAuthInfo

    @Nested
    @DisplayName("normalizeAuthInfo")
    class NormalizeAuthInfo {

        @Test
        @DisplayName("null → 保持 null")
        void nullStaysNull() {
            assertNull(mcpBase.normalizeAuthInfo(null));
        }

        @Test
        @DisplayName("#1785: 空对象 {} → 归一化为 null（不落空凭据）")
        void emptyObjectNormalizedToNull() {
            assertNull(mcpBase.normalizeAuthInfo(new AuthInfo()));
        }

        @Test
        @DisplayName("嵌套空对象 → 归一化为 null")
        void emptyNestedObjectNormalizedToNull() {
            AuthInfo authInfo = new AuthInfo();
            authInfo.setCustomOauth(new OauthInfo());
            assertNull(mcpBase.normalizeAuthInfo(authInfo));
        }

        @Test
        @DisplayName("有效鉴权 → 原样保留")
        void effectiveAuthKeptAsIs() {
            AuthInfo authInfo = serviceAuth();
            AuthInfo normalized = mcpBase.normalizeAuthInfo(authInfo);
            assertNotNull(normalized);
            assertSame(authInfo, normalized);
        }
    }
}

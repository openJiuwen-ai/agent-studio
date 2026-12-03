/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.auth;


import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.manager.entity.MappingEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;

import java.util.Map;

public interface IMcpBase {

    String exchangeTokenByAuth(AuthInfo authInfo, Map<String, String> headers, String mcpUrl);

    AuthInfo anonymizeAuthInfo(AuthInfo authInfo);

    AuthInfo encryptedAuthInfo(AuthInfo authInfo);

    AuthInfo decryptedAuthInfo(AuthInfo authInfo);

    void validAuthInfo(AuthInfo authInfo);

    /**
     * #1785 「有效鉴权」统一判定：区分 null（无鉴权）、空对象/全字段为空
     * （含嵌套空对象，均无鉴权）、至少一个实际鉴权字段（有鉴权）。
     * 导出 requires_auth_configuration 推断与空对象归一化共用此口径，
     * 不得以 `authInfo != null` 或 toString() 非空代替。
     */
    boolean hasEffectiveAuthInfo(AuthInfo authInfo);

    /**
     * #1785 空鉴权对象归一化：无实际鉴权内容（null 或全空对象，典型为
     * 前端无鉴权时提交的 {}）时归一化为 null，避免空凭据落库。
     * 修改请求不传 auth_info（null）由调用方按「保持原值」处理，
     * 显式提交 {} 归一化为 null 后按「清空鉴权」处理。
     */
    AuthInfo normalizeAuthInfo(AuthInfo authInfo);

    /**
     * FEAT-093 动态鉴权头 vs serverConfig 固定请求头同名拒绝
     * （scope=DYNAMIC 时比对 auth_keys[].target_name 与 serverConfig 的
     * headers 键，大小写不敏感，同名抛 MCP_AUTH_DATA_INVALID）。
     */
    void validDynamicAuthHeaderConflict(AuthInfo authInfo, String serverConfig);

    AuthInfo validIsNeedToUpdateAuthInfo(AuthInfo newAuth, AuthInfo oldAuth);

    String parseMcpInput2ResourceParameter(McpServiceEntity mcpService);

    void fillExtendInfoOfMcpWhenRetrieveAgent(MappingEntity agentMcp);

}

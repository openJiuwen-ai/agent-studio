/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.mcp.auth;

import com.alibaba.fastjson2.JSON;
import com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.common.utils.UrlCheckUtils;
import com.openjiuwen.studio.agent.manager.constant.CommonConstant;
import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.common.dto.auth.OauthInfo;
import com.openjiuwen.studio.agent.manager.dto.plugin.ResourceParam;
import com.openjiuwen.studio.agent.manager.entity.MappingEntity;
import com.openjiuwen.studio.agent.manager.entity.McpServiceEntity;
import com.openjiuwen.studio.agent.manager.mapper.MappingMapper;
import com.openjiuwen.studio.agent.manager.service.mcp.model.dao.McpServiceDao;
import com.openjiuwen.studio.agent.manager.utils.CommonUtil;
import com.openjiuwen.studio.agent.manager.utils.McpJsonUtils;
import com.openjiuwen.studio.common.service.service.EncryptionAdapter;

import jakarta.annotation.Resource;
import lombok.extern.slf4j.Slf4j;

import org.apache.commons.lang3.StringUtils;
import org.apache.hc.core5.net.URIBuilder;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;
import org.springframework.util.CollectionUtils;

import java.net.URISyntaxException;
import java.util.*;
import java.util.regex.Pattern;

@Slf4j
@Component
public class McpBaseImpl implements IMcpBase {

    private static final String GRANT_TYPE = "client_credentials";

    private static final Pattern OAUTH_URL_PATTERN = Pattern.compile(".*oauth.*", Pattern.CASE_INSENSITIVE);

    private static final Pattern SECRET_IS_NEED_SKIP = Pattern.compile("^.{1}\\*{4}.{1}$", Pattern.CASE_INSENSITIVE);

    @Autowired
    private McpOauthAdapter mcpOauthAdapter;

    @Autowired
    private EncryptionAdapter encryptionAdapter;

    @Autowired
    private UrlCheckUtils urlCheckUtils;

    @Resource
    private McpServiceDao serviceDao;

    @Autowired
    private MappingMapper mappingMapper;


    /**
     * OAUTH认证 换取token
     * @param authInfo 鉴权信息
     * @param headers 请求头
     */
    @Override
    public String exchangeTokenByAuth(AuthInfo authInfo, Map<String, String> headers, String mcpUrl) {
        log.info("Mcp start to exchange token by oauth!");

        // oauth 鉴权
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.OAUTH.equals(authInfo.getScope())) {
            validOauthUrl(authInfo.getCustomOauth().getEndpointUrl());
            mcpOauthAdapter.requestHeaderHandler(authInfo.getCustomOauth(), headers);
        }

        // apikey 鉴权解密
        if (!Objects.isNull(authInfo) && !CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            if (AuthInfo.DomainEnum.HEADERS.equals(authInfo.getDomain())) {
                // domain为HEADERS时，添加到headers中
                for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
                    if (StringUtils.isBlank(authKeyInfo.getAuthKey()) || CommonConstant.ANONYMIZED_TEXT.equals(
                            authKeyInfo.getAuthKey())) {
                        continue ;
                    }
                    headers.put(authKeyInfo.getTargetName(), encryptionAdapter.decrypt(authKeyInfo.getAuthKey()));
                }
            } else if (AuthInfo.DomainEnum.QUERY.equals(authInfo.getDomain())) {
                // domain为QUERY时，添加到URL的query参数中
                for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
                    if (StringUtils.isBlank(authKeyInfo.getAuthKey()) || CommonConstant.ANONYMIZED_TEXT.equals(
                            authKeyInfo.getAuthKey())) {
                        continue ;
                    }
                    String decryptedValue = encryptionAdapter.decrypt(authKeyInfo.getAuthKey());
                    
                    // 解析URL并添加query参数
                    try {
                        URIBuilder uriBuilder = new URIBuilder(mcpUrl);
                        uriBuilder.addParameter(authKeyInfo.getTargetName(), decryptedValue);

                        // 将修改后的URL重新赋值给mcpUrl
                        return uriBuilder.build().toString();
                    } catch (URISyntaxException e) {
                        log.error("Failed to build URI with query parameters: {}", e.getMessage(), e);
                    }
                }
            }
        }

        return mcpUrl;
    }

    /**
     * 查询数据时，隐私信息以******展示出来
     * @param authInfo 鉴权信息
     * @return authInfo
     */
    @Override
    // 对于鉴权信息，需要把authKey值设置为null，0625修改为"******"与其他服务统一
    public AuthInfo anonymizeAuthInfo(AuthInfo authInfo) {
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.OAUTH.equals(authInfo.getScope())) {
            authInfo.getCustomOauth().setClientSecret(maskKey(authInfo.getCustomOauth().getClientSecret()));
        }

        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.SERVICE.equals(authInfo.getScope())) {
            authInfo.getAuthKeys().forEach(authKeyInfo -> authKeyInfo.setAuthKey(maskKey(authKeyInfo.getAuthKey())));
        }

        return authInfo;
    }

    /**
     * 加密鉴权信息中的隐私信息
     * @param authInfo 鉴权信息
     * @return authInfo
     */
    @Override
    public AuthInfo encryptedAuthInfo(AuthInfo authInfo) {
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.SERVICE.equals(authInfo.getScope())) {
            for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
                if (StringUtils.isBlank(authKeyInfo.getAuthKey()) || CommonConstant.ANONYMIZED_TEXT.equals(
                        authKeyInfo.getAuthKey())) {
                    return null;
                }
                authKeyInfo.setAuthKey(encryptionAdapter.encrypt(authKeyInfo.getAuthKey(), RequestContextUtils.getRequestUserDomainId()));
            }
        }

        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.OAUTH.equals(authInfo.getScope())) {
            OauthInfo oauth = authInfo.getCustomOauth();
            if (oauth != null && StringUtils.isNotBlank(oauth.getClientSecret())) {
                oauth.setClientSecret(encryptionAdapter.encrypt(oauth.getClientSecret(), RequestContextUtils.getRequestUserDomainId()));
            }
        }
        return authInfo;
    }

    @Override
    public AuthInfo decryptedAuthInfo(AuthInfo authInfo) {
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.SERVICE.equals(authInfo.getScope())) {
            for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
                if (StringUtils.isBlank(authKeyInfo.getAuthKey()) || CommonConstant.ANONYMIZED_TEXT.equals(
                        authKeyInfo.getAuthKey())) {
                    return null;
                }
                authKeyInfo.setAuthKey(encryptionAdapter.decrypt(authKeyInfo.getAuthKey(), RequestContextUtils.getRequestUserDomainId()));
            }
        }

        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.OAUTH.equals(authInfo.getScope())) {
            OauthInfo oauth = authInfo.getCustomOauth();
            if (oauth != null && StringUtils.isNotBlank(oauth.getClientSecret())) {
                oauth.setClientSecret(encryptionAdapter.decrypt(oauth.getClientSecret(), RequestContextUtils.getRequestUserDomainId()));
            }
        }
        return authInfo;
    }

    private String maskKey(String key) {
        if (StringUtils.isBlank(key)) {
            return CommonConstant.ANONYMIZED_TEXT;
        }

        String decryptedKey;
        try {
            // 使用适配器解密，并用 try-catch
            decryptedKey = encryptionAdapter.decrypt(key);
        } catch (AgentStudioException e) {
            // 捕获跨租户、无权限等解密失败的异常（如 KMS.0307 403 Forbidden），保护列表不崩溃
            log.warn("Failed to decrypt MCP auth key for masking. Key might be cross-domain or deleted.");
            return CommonConstant.ANONYMIZED_TEXT;
        } catch (Exception e) {
            log.warn("Unexpected error when decrypting MCP auth key for masking.", e);
            return CommonConstant.ANONYMIZED_TEXT;
        }

        if (StringUtils.isBlank(decryptedKey)) {
            return CommonConstant.ANONYMIZED_TEXT;
        }

        // 判断明文(decryptedKey)的长度，而不是密文(key)的长度
        if (decryptedKey.length() == 1) {
            return decryptedKey.charAt(0) + CommonConstant.ANONYMIZED_TEXT.substring(1);
        }

        return decryptedKey.charAt(0) + CommonConstant.ANONYMIZED_TEXT.substring(1,
                CommonConstant.ANONYMIZED_TEXT.length() - 1) + decryptedKey.charAt(decryptedKey.length() - 1);
    }

    /**
     * #1785 「有效鉴权」判定：null 与全空对象（含嵌套空对象、空 map、空列表）
     * 均为无鉴权；scope、auth_keys、iam_credentials 或任一嵌套鉴权对象含
     * 实际字段则为有鉴权。判定用 JSON 投影逐字段检查，不依赖 toString()。
     *
     * @param authInfo 鉴权信息
     * @return true 表示存在实际鉴权内容
     */
    @Override
    public boolean hasEffectiveAuthInfo(AuthInfo authInfo) {
        if (authInfo == null) {
            return false;
        }
        // 业务约定：配置鉴权必带 scope（前端 selectedAuthType → auth_info.scope）
        if (authInfo.getScope() != null) {
            return true;
        }
        if (!CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            return true;
        }
        // PR 2827 评审：与其他嵌套鉴权对象同口径——键存在但值全空白
        // 的 iam_credentials 仍是无鉴权（防空白凭据落库与误判 requires_auth）
        if (hasAnyEffectiveEntry(authInfo.getIamCredentials())) {
            return true;
        }
        return hasAnyEffectiveField(authInfo.getHisIamInfo())
            || hasAnyEffectiveField(authInfo.getHisSgov())
            || hasAnyEffectiveField(authInfo.getCustomIamCredentials())
            || hasAnyEffectiveField(authInfo.getCustomOauth());
    }

    /**
     * #1785 空鉴权对象归一化：无实际鉴权内容（典型为前端无鉴权时提交的 {}）
     * 归一化为 null，避免空凭据落库。
     *
     * @param authInfo 鉴权信息
     * @return 有效鉴权原样返回；null/空对象返回 null
     */
    @Override
    public AuthInfo normalizeAuthInfo(AuthInfo authInfo) {
        return hasEffectiveAuthInfo(authInfo) ? authInfo : null;
    }

    /**
     * 嵌套鉴权对象的「实际内容」检查：仅判非 null 不够（{"custom_oauth":{}}
     * 仍是空鉴权），用 JSON 投影逐字段检查，null/空容器/空白字符串均视为空。
     */
    private static boolean hasAnyEffectiveField(Object obj) {
        if (obj == null) {
            return false;
        }
        com.fasterxml.jackson.databind.JsonNode node =
            McpJsonUtils.strToJson(McpJsonUtils.toJson(obj));
        if (node == null || !node.isObject() || node.isEmpty()) {
            return false;
        }
        for (com.fasterxml.jackson.databind.JsonNode field : node) {
            if (!isEffectivelyEmpty(field)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isEffectivelyEmpty(com.fasterxml.jackson.databind.JsonNode value) {
        if (value.isNull()) {
            return true;
        }
        if (value.isObject() || value.isArray()) {
            return value.isEmpty();
        }
        return value.isTextual() && StringUtils.isBlank(value.asText());
    }

    /**
     * iam_credentials map 的「实际内容」检查：任一 value 非空白即有效，
     * 空 map 与全空白值 map 均视为无鉴权（与其他嵌套对象口径一致）。
     */
    private static boolean hasAnyEffectiveEntry(Map<String, String> credentials) {
        if (credentials == null || credentials.isEmpty()) {
            return false;
        }
        for (String value : credentials.values()) {
            if (StringUtils.isNotBlank(value)) {
                return true;
            }
        }
        return false;
    }

    /**
     * 校验鉴权
     * @param authInfo 鉴权信息
     */
    @Override
    public void validAuthInfo(AuthInfo authInfo) {
        // oauth 鉴权
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.OAUTH.equals(authInfo.getScope())) {
            OauthInfo oauth = authInfo.getCustomOauth();
            String endpointUrl = oauth.getEndpointUrl();

            // url黑白名单校验
            urlCheckUtils.checkUrl(null, endpointUrl);
            if (endpointUrl.isEmpty() || oauth.getClientId().isEmpty() || oauth.getClientSecret().isEmpty()) {
                throw new AgentStudioException(StudioError.OAUTH_INFORMATION_OVER_LENGTH);
            }

            if (endpointUrl.length() > 255 || oauth.getClientId().length() > 255 || oauth.getClientSecret().length() > 255) {
                throw new AgentStudioException(StudioError.OAUTH_INFORMATION_OVER_LENGTH);
            }
        }

        // FEAT-093 动态鉴权：只配置出站头名（target_name），凭证值由工作流编排期绑定，禁止入库
        if (!Objects.isNull(authInfo) && AuthInfo.ScopeEnum.DYNAMIC.equals(authInfo.getScope())) {
            validDynamicAuthInfo(authInfo);
            return;
        }

        // apikey 鉴权解密
        if (!Objects.isNull(authInfo) && !CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
                String targetName = authKeyInfo.getTargetName();
                String authKey = authKeyInfo.getAuthKey();
                if (StringUtils.isBlank(targetName) || StringUtils.isBlank(authKey)) {
                    throw new AgentStudioException(StudioError.APIKEY_INFORMATION_OVER_LENGTH);
                }
                if (targetName.length() > 64 || authKey.length() > 20000) {
                    throw new AgentStudioException(StudioError.APIKEY_INFORMATION_OVER_LENGTH);
                }
            }
        }
    }

    /**
     * D-02/B07 平台保留关联头（与 Python 侧 strip_correlation_headers 的
     * _RESERVED_CORRELATION_HEADERS 同一份名单，统一小写比较）。
     * 这些头由平台链路追踪/租户关联独占，禁止登记为 DYNAMIC auth_keys 的
     * target_name，调测 debug_headers 亦不接受（防伪造关联头绕过出站剥离边界）。
     */
    public static final Set<String> RESERVED_CORRELATION_HEADERS =
        Set.of("x-request-id", "x-execution-id", "traceparent");

    /**
     * RFC 7230 token 字符集（HTTP 头名合法字符）：防 CR/LF/冒号/空格/控制字符
     * 注入（请求头注入/请求走私）。调测 debug_headers 键名同受此约束。
     */
    public static final Pattern VALID_HEADER_NAME_PATTERN =
        Pattern.compile("^[!#$%&'*+\\-.^_`|~0-9A-Za-z]+$");

    /**
     * 框架/逐跳（hop-by-hop）敏感头（小写）：不可作为 DYNAMIC target_name，
     * 防调测或运行期头名覆盖帧控/路由语义。
     */
    public static final Set<String> FORBIDDEN_HEADER_NAMES = Set.of(
        "host", "content-length", "transfer-encoding", "connection",
        "keep-alive", "te", "trailer", "upgrade",
        "proxy-authenticate", "proxy-authorization");

    /** DYNAMIC auth_keys 条数上限（与 AuthInfo.auth_keys 的 @Size(max=5) 一致）。 */
    public static final int MAX_DYNAMIC_AUTH_KEYS = 5;

    /**
     * FEAT-093 动态鉴权配置校验：
     * - domain 仅支持 HEADERS（值注入仅在出站请求头层）
     * - auth_keys 1~{@value #MAX_DYNAMIC_AUTH_KEYS} 条，target_name 必填、长度 1~64、
     *   合法 HTTP 头名字符、非保留关联头/逐跳敏感头、不重复
     * - auth_key 必须为空（平台不存储凭证值）
     *
     * @param authInfo 鉴权信息
     */
    private void validDynamicAuthInfo(AuthInfo authInfo) {
        if (!AuthInfo.DomainEnum.HEADERS.equals(authInfo.getDomain())) {
            throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                "dynamic auth only supports HEADERS domain");
        }
        if (CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                "dynamic auth requires at least one auth key entry");
        }
        if (authInfo.getAuthKeys().size() > MAX_DYNAMIC_AUTH_KEYS) {
            throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                "dynamic auth supports at most " + MAX_DYNAMIC_AUTH_KEYS + " auth key entries");
        }
        Set<String> targetNames = new HashSet<>();
        for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
            if (Objects.isNull(authKeyInfo)) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth auth_keys contains null element");
            }
            String targetName = authKeyInfo.getTargetName();
            if (StringUtils.isBlank(targetName) || targetName.length() > 64) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth target_name is required and its length must be 1-64");
            }
            if (RESERVED_CORRELATION_HEADERS.contains(targetName.toLowerCase(Locale.ROOT))) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth target_name must not be a reserved correlation header: " + targetName);
            }
            if (!VALID_HEADER_NAME_PATTERN.matcher(targetName).matches()
                || FORBIDDEN_HEADER_NAMES.contains(targetName.toLowerCase(Locale.ROOT))) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth target_name is not a valid http header name: " + targetName);
            }
            if (StringUtils.isNotBlank(authKeyInfo.getAuthKey())) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth must not persist credential value");
            }
            if (!targetNames.add(targetName.toLowerCase(Locale.ROOT))) {
                throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                    "dynamic auth target_name is duplicated: " + targetName);
            }
        }
    }

    /**
     * FEAT-093 动态鉴权头 vs serverConfig 固定请求头同名拒绝：
     * scope=DYNAMIC 时把 serverConfig 的 headers（递归提取）与
     * auth_keys[].target_name 做大小写不敏感比对，同名即抛错——
     * 固定头在运行期先注入，动态凭证头按绑定值注入，同名会互相覆盖
     * 造成凭证值被固定头值顶掉（或反向，固定头被运行期绑定值覆盖）。
     *
     * @param authInfo 鉴权信息（非 DYNAMIC 或空时直接跳过）
     * @param serverConfig MCP 服务的 serverConfig JSON（可空）
     */
    @Override
    public void validDynamicAuthHeaderConflict(AuthInfo authInfo, String serverConfig) {
        if (Objects.isNull(authInfo) || !AuthInfo.ScopeEnum.DYNAMIC.equals(authInfo.getScope())
                || CollectionUtils.isEmpty(authInfo.getAuthKeys())
                || StringUtils.isBlank(serverConfig)) {
            return;
        }
        Map<String, String> fixedHeaders;
        try {
            fixedHeaders = CommonUtil.parseMcpConfigHeaderInfo(serverConfig);
        } catch (Exception e) {
            // 解析失败不在此处报错——调用方各自的 serverConfig 格式校验
            // 会以更具体的错误码报出，此处跳过同名检查即可
            log.warn("Skip dynamic auth header conflict check: serverConfig parse failed: {}", e.getMessage());
            return;
        }
        if (fixedHeaders.isEmpty()) {
            return;
        }
        for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
            if (Objects.isNull(authKeyInfo) || StringUtils.isBlank(authKeyInfo.getTargetName())) {
                continue;
            }
            String targetName = authKeyInfo.getTargetName();
            for (String fixedName : fixedHeaders.keySet()) {
                if (fixedName != null && fixedName.equalsIgnoreCase(targetName)) {
                    throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID,
                        "serverConfig header '" + fixedName
                            + "' conflicts with dynamic auth header '" + targetName + "', remove the duplicate");
                }
            }
        }
    }

    @Override
    public AuthInfo validIsNeedToUpdateAuthInfo(AuthInfo newAuth, AuthInfo oldAuth) {
        log.info("Start to valid is need to update auth info!");

        // oauth 鉴权
        if (!Objects.isNull(newAuth) && AuthInfo.ScopeEnum.OAUTH.equals(newAuth.getScope())) {
            OauthInfo oauth = newAuth.getCustomOauth();
            String clientSecret = encryptionAdapter.decrypt(oauth.getClientSecret());
            if (SECRET_IS_NEED_SKIP.matcher(clientSecret).matches()) {
                return null;
            }
        }

        // FEAT-093 动态鉴权：auth_key 恒为空，无需解密比对，始终按新配置更新
        if (!Objects.isNull(newAuth) && AuthInfo.ScopeEnum.DYNAMIC.equals(newAuth.getScope())) {
            return newAuth;
        }

        // apikey 鉴权解密
        if (!Objects.isNull(newAuth) && !CollectionUtils.isEmpty(newAuth.getAuthKeys())) {
            for (AuthKeyInfo authKeyInfo : newAuth.getAuthKeys()) {
                String authKey = encryptionAdapter.decrypt(authKeyInfo.getAuthKey());
                if (SECRET_IS_NEED_SKIP.matcher(authKey).matches()) {
                    return null;
                }
            }
        }

        return newAuth;
    }


    /**
     * 解析请求头，转为ResourceParameter
     * @param mcpService mcp
     * @return resourceParameter
     */
    @Override
    public String parseMcpInput2ResourceParameter(McpServiceEntity mcpService) {
        Map<String, String> headerInfo = new HashMap<>();
        // 将开始节点参数复制到ResourceParam
        List<ResourceParam> mcpParams = new ArrayList<>();
        headerInfo = CommonUtil.parseMcpConfigHeaderInfo(encryptionAdapter.decrypt(mcpService.getServerConfig()));

        if (!headerInfo.isEmpty()) {
            headerInfo.forEach((key, value) -> {
                ResourceParam mcpParam = ResourceParam.builder()
                        .defaultValue(value)
                        .name(key)
                        .type("string")
                        .description("")
                        .value(ResourceParam.ValueDTO.builder()
                                // 参数类型默认 literal
                                .type("literal")
                                .content(value)
                                .build())
                        // 参数可见性默认 true
                        .visibility(true)
                        .required(true)
                        .build();
                mcpParams.add(mcpParam);
            });
        }

        // FEAT-093 动态鉴权：auth_keys[].target_name 追加为参数条目（值不落库，
        // 由智能体 MCP 参数配置绑定 literal/ref——记忆变量/入参引用），与
        // IrAdapterService.appendDynamicAuthParams 的 IR 通道同源；否则单智能体
        // 详情的参数快照不含动态凭证参数，前端「MCP参数配置」入参为空、无从绑定
        appendDynamicAuthParamsToResourceParam(mcpService, mcpParams, headerInfo.keySet());

        return JSON.toJSONString(mcpParams);
    }

    /**
     * FEAT-093 动态鉴权参数追加（单智能体参数快照通道）：
     * scope=DYNAMIC 时把 auth_keys 的 target_name 追加为 ResourceParam 条目
     * （与 server_config headers 按名去重、大小写不敏感，同 IR 通道约定）。
     * defaultValue/value 恒空——凭证值不落库，绑定关系由前端保存进 extend_info。
     *
     * @param mcpService mcp服务实体
     * @param mcpParams 待追加的参数列表
     * @param existingNames 已存在的参数名（server_config headers），用于去重
     */
    private void appendDynamicAuthParamsToResourceParam(McpServiceEntity mcpService,
        List<ResourceParam> mcpParams, Set<String> existingNames) {
        AuthInfo authInfo = mcpService.getAuthInfo();
        if (Objects.isNull(authInfo) || Objects.isNull(authInfo.getScope())
                || !AuthInfo.ScopeEnum.DYNAMIC.equals(authInfo.getScope())
                || CollectionUtils.isEmpty(authInfo.getAuthKeys())) {
            return;
        }
        Set<String> existingNamesLower = new HashSet<>();
        for (String name : existingNames) {
            if (name != null) {
                existingNamesLower.add(name.toLowerCase(Locale.ROOT));
            }
        }
        for (AuthKeyInfo authKeyInfo : authInfo.getAuthKeys()) {
            if (Objects.isNull(authKeyInfo)) {
                continue;
            }
            String targetName = authKeyInfo.getTargetName();
            if (StringUtils.isBlank(targetName)
                    || existingNamesLower.contains(targetName.toLowerCase(Locale.ROOT))) {
                continue;
            }
            mcpParams.add(ResourceParam.builder()
                    .defaultValue(null)
                    .name(targetName)
                    .type("string")
                    .description("")
                    .value(ResourceParam.ValueDTO.builder()
                            .type("literal")
                            .content("")
                            .build())
                    .visibility(true)
                    .required(false)
                    .build());
            existingNamesLower.add(targetName.toLowerCase(Locale.ROOT));
        }
    }

    /**
     * 兼容老版本mcp 填充
     * @param agentMcp 映射
     */
    @Override
    public void fillExtendInfoOfMcpWhenRetrieveAgent(MappingEntity agentMcp) {
        log.info("Start to fill extend info of mcp when retrieve agent, mcp id: {}", agentMcp.getResourceId());

        if (!agentMcp.isValid()) {
            return;
        }

        // FEAT-093：历史快照为空列表（"[]"，动态凭证参数补齐前落库）时同样允许回填，
        // 否则纯动态鉴权服务的参数快照永远停在空列表，前端入参为空且无从绑定；
        // 非空列表（用户已配置）仍尊重现状不覆盖
        if (StringUtils.isNotBlank(agentMcp.getExtendInfo())
                && !isEmptyResourceParamList(agentMcp.getExtendInfo())) {
            return;
        }

        String mcpId = agentMcp.getResourceId();
        McpServiceEntity mcpService = serviceDao.selectById(mcpId, CommonUtil.getTenantId(), CommonUtil.getDeptCode(), null);
        // FEAT-093 回填判空：映射仍 valid 但底层 MCP 服务已删除/不可见时
        // selectById 返回 null——历史"[]"形态此场景会提前返回（非空列表
        // 挡在上方），空列表回填放行后此处若不判空，parseMcpInput2ResourceParameter
        // 直接 NPE 使详情加载整体失败。保持"查不到即不回填"的既有语义
        if (Objects.isNull(mcpService)) {
            log.warn("Skip extend info fill: mcp service {} not found (deleted or invisible)", mcpId);
            return;
        }
        String parameter = parseMcpInput2ResourceParameter(mcpService);
        // 新生成仍为空列表时不回写，避免每次详情加载都触发无意义落库
        if (isEmptyResourceParamList(parameter)) {
            return;
        }
        agentMcp.setExtendInfo(parameter);

        mappingMapper.updateResourceParameterByAppIDAndResourceId(agentMcp);
    }

    /**
     * 判断 extend_info 的 ResourceParam JSON 是否为空列表
     * （空/“[]”/解析为空列表 → true；解析失败按非空处理，保守不动既有数据）。
     *
     * @param extendInfo 映射存储的参数 JSON
     * @return 是否为空参数列表
     */
    private boolean isEmptyResourceParamList(String extendInfo) {
        if (StringUtils.isBlank(extendInfo)) {
            return true;
        }
        try {
            return JSON.parseArray(extendInfo).isEmpty();
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * url 校验
     * @param oauthUrl oauth地址
     */
    public void validOauthUrl(String oauthUrl) {
        if (StringUtils.isBlank(oauthUrl)) {
            log.info("oauth url is null");
            return;
        }

        if (!OAUTH_URL_PATTERN.matcher(oauthUrl).matches()) {
            log.error("oauth url is invalid: {}", oauthUrl);
            throw new AgentStudioException(StudioError.MCP_AUTH_DATA_INVALID);
        }
    }
}

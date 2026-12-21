/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.workflow.jiuwen.adapt;

import com.openjiuwen.studio.agent.common.enums.NodeType;
import com.openjiuwen.studio.agent.manager.dto.WorkflowNodeVO;

import java.util.HashMap;
import java.util.Map;

/**
 * 远程智能体节点转换IR
 * <p>
 * 支持两种互斥寻址模式：
 * 1. 直连模式（direct）：手填endpoint + 静态凭证（不落地明文，引用凭证中心）
 * 2. RDC选卡模式（rdc_card）：保存逻辑身份（agentId + 版本策略），不保存物理地址
 * <p>
 * IR configs结构一期定型，后续只加不改。auth字段组按"无/API Key/Bearer + 网关统一鉴权"定型。
 */
public class RemoteAgentNodeAdapter extends AbstractIRNodeAdapter {

    private static final String ADDRESSING_MODE = "addressing_mode";
    private static final String DIRECT = "direct";
    private static final String RDC_CARD = "rdc_card";
    private static final String ENDPOINT = "endpoint";
    private static final String AUTH = "auth";
    private static final String AUTH_TYPE = "type";
    private static final String CREDENTIAL_REF = "credential_ref";
    private static final String HEADER_NAME = "header_name";
    private static final String AGENT_ID = "agent_id";
    private static final String VERSION_STRATEGY = "version_strategy";
    private static final String VERSION_LABEL = "version_label";
    private static final String QUERY = "query";
    private static final String TIMEOUT = "timeout";
    private static final String SESSION_STRATEGY = "session_strategy";

    private static final String DIRECT_MODE = "direct";
    private static final String RDC_CARD_MODE = "rdc_card";
    private static final String FIXED_LABEL = "fixed_label";

    @Override
    public Map<String, Object> adaptConfig(WorkflowNodeVO workflowNodeVo) {
        Map<String, Object> nodeConfigs = workflowNodeVo.getConfigs();
        Map<String, Object> configs = new HashMap<>();

        // 寻址模式
        configs.put(ADDRESSING_MODE, nodeConfigs.get(ADDRESSING_MODE));

        // 直连配置：保存endpoint + 鉴权引用（不落地明文）
        Object directObj = nodeConfigs.get(DIRECT);
        if (directObj instanceof Map) {
            @SuppressWarnings("unchecked")
            Map<String, Object> direct = (Map<String, Object>) directObj;
            Map<String, Object> directIr = new HashMap<>();
            directIr.put(ENDPOINT, direct.get(ENDPOINT));

            // auth字段组一期定型：none/api_key/bearer + credential_ref
            Object authObj = direct.get(AUTH);
            if (authObj instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> auth = (Map<String, Object>) authObj;
                Map<String, Object> authIr = new HashMap<>();
                authIr.put(AUTH_TYPE, auth.get(AUTH_TYPE));
                // credential_ref引用凭证中心，不保存明文
                if (auth.get(CREDENTIAL_REF) != null) {
                    authIr.put(CREDENTIAL_REF, auth.get(CREDENTIAL_REF));
                }
                // API Key 自定义请求头名称（缺省由运行时使用 X-API-Key）
                if (auth.get(HEADER_NAME) != null) {
                    authIr.put(HEADER_NAME, auth.get(HEADER_NAME));
                }
                directIr.put(AUTH, authIr);
            } else {
                directIr.put(AUTH, new HashMap<>());
            }
            configs.put(DIRECT, directIr);
        }

        // RDC选卡配置：保存逻辑身份（agentId + 版本策略），不保存任何物理地址
        Object rdcCardObj = nodeConfigs.get(RDC_CARD);
        if (rdcCardObj instanceof Map) {
            @SuppressWarnings("unchecked")
            Map<String, Object> rdcCard = (Map<String, Object>) rdcCardObj;
            Map<String, Object> rdcIr = new HashMap<>();
            rdcIr.put(AGENT_ID, rdcCard.get(AGENT_ID));
            rdcIr.put(VERSION_STRATEGY, rdcCard.getOrDefault(VERSION_STRATEGY, "follow_registration"));
            // 固定版本标签仅用于联调，保存时有易碎性警告
            if (FIXED_LABEL.equals(rdcCard.get(VERSION_STRATEGY))) {
                rdcIr.put(VERSION_LABEL, rdcCard.get(VERSION_LABEL));
            }
            configs.put(RDC_CARD, rdcIr);
        }

        // 超时配置
        configs.put(TIMEOUT, nodeConfigs.get(TIMEOUT));

        // 会话策略：跟随低码会话（默认）/每次新建
        configs.put(SESSION_STRATEGY, nodeConfigs.getOrDefault(SESSION_STRATEGY, "follow_lowcode"));

        return configs;
    }

    @Override
    public String getNodeType() {
        return NodeType.REMOTE_AGENT.getIrType();
    }
}

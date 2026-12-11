package com.openjiuwen.studio.agent.manager.service.remoteagent;

import com.openjiuwen.studio.agent.manager.dto.ServiceWorkflowRunReq;
import com.openjiuwen.studio.agent.manager.dto.WorkflowRunReq;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;

import javax.annotation.PostConstruct;
import java.util.HashMap;

/**
 * RemoteAgent 运行所需的网关参数注入。
 * 所有调用 runtime 的入口（资产运行、单节点试运行、定时任务、智能体触发）都必须经过这里，
 * 保证 Python runtime 能从 globals 中读到网关地址和 RDC 租户 ID。
 */
@Component
public class RemoteAgentRuntimeParams {

    private static volatile RemoteAgentRuntimeParams instance;

    @Value("${studio.remote-agent.gateway.endpoint:}")
    private String gatewayEndpoint;

    @Value("${studio.remote-agent.rdc.tenant-id:default}")
    private String rdcTenantId;

    @PostConstruct
    void init() {
        instance = this;
    }

    /**
     * 向运行请求的 globals 注入 RemoteAgent 网关地址与 RDC 租户 ID。
     * 未配置网关地址时不注入，由 Python runtime 回退读取环境变量。
     */
    public static void inject(WorkflowRunReq body) {
        RemoteAgentRuntimeParams current = configuredInstance();
        if (current == null || body == null) {
            return;
        }
        if (body.getGlobals() == null) {
            body.setGlobals(new HashMap<>());
        }
        body.getGlobals().put("remote_agent_gateway_url", current.gatewayEndpoint);
        body.getGlobals().put("rdc_tenant_id", current.rdcTenantId);
    }

    /**
     * 资产运行入口使用 ServiceWorkflowRunReq，注入逻辑与 {@link #inject(WorkflowRunReq)} 相同。
     */
    public static void inject(ServiceWorkflowRunReq body) {
        RemoteAgentRuntimeParams current = configuredInstance();
        if (current == null || body == null) {
            return;
        }
        if (body.getGlobals() == null) {
            body.setGlobals(new HashMap<>());
        }
        body.getGlobals().put("remote_agent_gateway_url", current.gatewayEndpoint);
        body.getGlobals().put("rdc_tenant_id", current.rdcTenantId);
    }

    private static RemoteAgentRuntimeParams configuredInstance() {
        RemoteAgentRuntimeParams current = instance;
        if (current == null || !StringUtils.hasText(current.gatewayEndpoint)) {
            return null;
        }
        return current;
    }
}

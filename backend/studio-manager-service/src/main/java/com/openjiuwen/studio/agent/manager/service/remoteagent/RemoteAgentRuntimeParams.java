package com.openjiuwen.studio.agent.manager.service.remoteagent;

import com.openjiuwen.studio.agent.manager.dto.ServiceWorkflowRunReq;
import com.openjiuwen.studio.agent.manager.dto.WorkflowRunReq;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import jakarta.annotation.PostConstruct;
import java.util.HashMap;
import java.util.Map;

/**
 * RemoteAgent 运行所需的网关参数注入。
 * 所有调用 runtime 的入口（资产运行、单节点试运行、定时任务、智能体触发）都必须经过这里，
 * 保证 Python runtime 能从 globals 中读到网关地址和 RDC 租户 ID。
 * <p>以静态方法暴露是因为调用方分散在多个无共享基类的 Service 中，且入参类型不同；
 * Spring 上下文未启动（如单元测试切片）时 {@link #instance} 为空，会打印告警并跳过注入。
 */
@Slf4j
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
     * 始终覆盖调用方传入的同名参数（网关地址属于服务端配置，不允许由请求方指定）；
     * 未配置网关地址时注入空值，由 Python runtime 回退读取环境变量。
     */
    public static void inject(WorkflowRunReq body) {
        if (body != null) {
            Map<String, Object> globals = body.getGlobals() == null ? new HashMap<>() : body.getGlobals();
            apply(globals);
            body.setGlobals(globals);
        }
    }

    /**
     * 资产运行入口使用 ServiceWorkflowRunReq，注入逻辑与 {@link #inject(WorkflowRunReq)} 相同。
     */
    public static void inject(ServiceWorkflowRunReq body) {
        if (body != null) {
            Map<String, Object> globals = body.getGlobals() == null ? new HashMap<>() : body.getGlobals();
            apply(globals);
            body.setGlobals(globals);
        }
    }

    private static void apply(Map<String, Object> globals) {
        RemoteAgentRuntimeParams current = instance;
        if (current == null) {
            log.warn("RemoteAgentRuntimeParams not initialized (Spring context absent), skip injecting remote agent params");
            return;
        }
        globals.put("remote_agent_gateway_url", current.gatewayEndpoint);
        globals.put("rdc_tenant_id", current.rdcTenantId);
    }
}

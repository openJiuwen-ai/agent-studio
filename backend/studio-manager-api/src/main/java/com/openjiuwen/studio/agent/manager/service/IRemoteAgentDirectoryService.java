/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service;

import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryResp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionReq;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionResp;

/**
 * 远程Agent目录服务
 */
public interface IRemoteAgentDirectoryService {

    /**
     * 查询远程Agent目录
     * <p>
     * 内部转查RDC D3/D1，对外契约不含租户字段、不含物理地址。
     * 本期全量可见，不做空间过滤。
     *
     * @param projectId 项目ID
     * @param workspaceId 工作空间ID
     * @return Agent目录列表
     */
    RemoteAgentDirectoryResp listDirectory(String projectId, String workspaceId);

    /**
     * 测试远程Agent连接
     * <p>
     * 直连模式：拉取对端agent-card验证可达+鉴权
     * 选卡模式：验证card存在且有健康实例
     *
     * @param projectId 项目ID
     * @param workspaceId 工作空间ID
     * @param request 测试连接请求
     * @return 测试连接结果
     */
    RemoteAgentTestConnectionResp testConnection(String projectId, String workspaceId,
        RemoteAgentTestConnectionReq request);
}

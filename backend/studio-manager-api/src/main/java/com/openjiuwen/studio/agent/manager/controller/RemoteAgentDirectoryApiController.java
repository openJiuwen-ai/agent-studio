/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.controller;

import com.openjiuwen.studio.agent.common.utils.ResponseModel;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryResp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionReq;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionResp;
import com.openjiuwen.studio.agent.manager.service.IRemoteAgentDirectoryService;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.RestController;

/**
 * RemoteAgentDirectory API Controller
 */
@RestController
public class RemoteAgentDirectoryApiController implements RemoteAgentDirectoryApi {

    private static final Logger log = LoggerFactory.getLogger(RemoteAgentDirectoryApiController.class);

    @Autowired
    private IRemoteAgentDirectoryService remoteAgentDirectoryService;

    @Override
    public ResponseEntity<RemoteAgentDirectoryResp> listRemoteAgentDirectory(String projectId,
        String workspaceId) {
        log.info("listRemoteAgentDirectory projectId={}, workspaceId={}", projectId, workspaceId);
        return ResponseModel.success(remoteAgentDirectoryService.listDirectory(projectId, workspaceId));
    }

    @Override
    public ResponseEntity<RemoteAgentTestConnectionResp> testRemoteAgentConnection(String projectId,
        String workspaceId, RemoteAgentTestConnectionReq body) {
        log.info("testRemoteAgentConnection projectId={}, workspaceId={}, mode={}", projectId, workspaceId,
            body.getAddressingMode());
        return ResponseModel.success(
            remoteAgentDirectoryService.testConnection(projectId, workspaceId, body));
    }
}

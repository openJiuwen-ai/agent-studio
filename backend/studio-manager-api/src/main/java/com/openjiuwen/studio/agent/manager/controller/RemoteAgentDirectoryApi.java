/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.controller;

import com.openjiuwen.studio.agent.common.dto.ErrorRsp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentDirectoryResp;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionReq;
import com.openjiuwen.studio.agent.manager.dto.RemoteAgentTestConnectionResp;

import io.swagger.annotations.Api;
import io.swagger.annotations.ApiOperation;
import io.swagger.annotations.ApiParam;
import io.swagger.annotations.ApiResponse;
import io.swagger.annotations.ApiResponses;
import io.swagger.v3.oas.annotations.Parameter;
import io.swagger.v3.oas.annotations.enums.ParameterIn;

import jakarta.validation.Valid;
import jakarta.validation.constraints.Pattern;
import jakarta.validation.constraints.Size;

import org.springframework.http.ResponseEntity;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RequestParam;

/**
 * RemoteAgentDirectory API
 */
@Api(value = "RemoteAgentDirectory", description = "the RemoteAgentDirectory API")
@Validated
public interface RemoteAgentDirectoryApi {

    @ApiOperation(value = "查询远程Agent目录", nickname = "listRemoteAgentDirectory",
        response = RemoteAgentDirectoryResp.class, tags = {"RemoteAgentDirectory"})
    @ApiResponses(value = {
        @ApiResponse(code = 200, message = "成功", response = RemoteAgentDirectoryResp.class),
        @ApiResponse(code = 400, message = "请求错误", response = ErrorRsp.class),
        @ApiResponse(code = 401, message = "未授权", response = ErrorRsp.class),
        @ApiResponse(code = 500, message = "服务器内部错误", response = ErrorRsp.class)
    })
    @RequestMapping(value = "/v1/{project_id}/remote-agents/directory",
        produces = {"application/json"}, method = RequestMethod.GET)
    ResponseEntity<RemoteAgentDirectoryResp> listRemoteAgentDirectory(
        @Pattern(regexp = "^[a-zA-Z0-9_-]+$") @Size(max = 64)
        @Parameter(in = ParameterIn.PATH, description = "租户项目ID", required = true)
        @PathVariable("project_id") String projectId,
        @ApiParam(value = "工作空间ID", required = true)
        @RequestParam(value = "workspace_id", required = true) String workspaceId);

    @ApiOperation(value = "测试远程Agent连接", nickname = "testRemoteAgentConnection",
        response = RemoteAgentTestConnectionResp.class, tags = {"RemoteAgentDirectory"})
    @ApiResponses(value = {
        @ApiResponse(code = 200, message = "成功", response = RemoteAgentTestConnectionResp.class),
        @ApiResponse(code = 400, message = "请求错误", response = ErrorRsp.class),
        @ApiResponse(code = 401, message = "未授权", response = ErrorRsp.class),
        @ApiResponse(code = 500, message = "服务器内部错误", response = ErrorRsp.class)
    })
    @RequestMapping(value = "/v1/{project_id}/remote-agents/test-connection",
        produces = {"application/json"}, consumes = {"application/json"}, method = RequestMethod.POST)
    ResponseEntity<RemoteAgentTestConnectionResp> testRemoteAgentConnection(
        @Pattern(regexp = "^[a-zA-Z0-9_-]+$") @Size(max = 64)
        @Parameter(in = ParameterIn.PATH, description = "租户项目ID", required = true)
        @PathVariable("project_id") String projectId,
        @ApiParam(value = "工作空间ID", required = true)
        @RequestParam(value = "workspace_id", required = true) String workspaceId,
        @ApiParam(value = "测试连接请求", required = true)
        @Valid @RequestBody RemoteAgentTestConnectionReq body);
}

/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.controller;

import jakarta.validation.ConstraintViolationException;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.validation.beanvalidation.LocalValidatorFactoryBean;
import org.springframework.validation.beanvalidation.MethodValidationPostProcessor;
import org.springframework.web.bind.annotation.ControllerAdvice;
import org.springframework.web.bind.annotation.ExceptionHandler;

import com.openjiuwen.studio.agent.common.redis.RedisClient;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.mapper.AppMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.mapper.WorkflowMapper;
import com.openjiuwen.studio.agent.manager.rce.client.AgentRuntimeClient;
import com.openjiuwen.studio.agent.manager.service.AgentRuntimeService;
import com.openjiuwen.studio.agent.manager.service.ShareResourceManagerService;
import com.openjiuwen.studio.agent.manager.service.WorkflowRuntimeService;
import com.openjiuwen.studio.agent.manager.service.asset.AssetFreeTrialMgmtService;
import com.openjiuwen.studio.agent.manager.service.proxy.AgentServiceProxyService;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.ArgumentMatchers.isNull;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class AgentServiceProxyControllerWebAgentTest {

    private static final String WEB_AGENT_CHAT_URL = "/v1/p1/agent-manager/agents/chat/code-1";
    private static final String AGENT_BODY = "{\"query\":\"hello\"}";

    private MockMvc mockMvc;
    private AgentServiceProxyService agentProxyService;

    @BeforeEach
    void setUp() {
        LocalValidatorFactoryBean validator = new LocalValidatorFactoryBean();
        validator.afterPropertiesSet();
        MethodValidationPostProcessor processor = new MethodValidationPostProcessor();
        processor.setValidator(validator);
        processor.afterPropertiesSet();

        agentProxyService = mock(AgentServiceProxyService.class);
        AgentServiceProxyController controller = (AgentServiceProxyController) processor
            .postProcessAfterInitialization(new AgentServiceProxyController(
                mock(AgentRuntimeClient.class),
                mock(RedisClient.class),
                mock(AgentMapper.class),
                mock(WorkflowMapper.class),
                agentProxyService,
                mock(ShareResourceManagerService.class),
                mock(AppMapper.class),
                mock(AssetFreeTrialMgmtService.class),
                mock(ReleaseVersionMapper.class),
                mock(WorkflowRuntimeService.class),
                mock(AgentRuntimeService.class)),
                "agentController");
        mockMvc = MockMvcBuilders.standaloneSetup(controller)
            .setControllerAdvice(new ConstraintViolationAdvice())
            .build();
    }

    @Test
    void conversationId_isPassedToService() throws Exception {
        when(agentProxyService.runWebAgent(any(), any(), any(), any(), any(), any(), any()))
            .thenReturn(ResponseEntity.ok("ok"));

        mockMvc.perform(post(WEB_AGENT_CHAT_URL)
                .queryParam("workspace_id", "ws1")
                .queryParam("conversation_id", "conv-1")
                .contentType(MediaType.APPLICATION_JSON)
                .content(AGENT_BODY))
            .andExpect(status().isOk());

        verify(agentProxyService).runWebAgent(eq("code-1"), eq("p1"), any(), eq("ws1"), eq("conv-1"), any(), any());
    }

    @Test
    void absentConversationId_passesNullToService() throws Exception {
        when(agentProxyService.runWebAgent(any(), any(), any(), any(), any(), any(), any()))
            .thenReturn(ResponseEntity.ok("ok"));

        mockMvc.perform(post(WEB_AGENT_CHAT_URL)
                .queryParam("workspace_id", "ws1")
                .contentType(MediaType.APPLICATION_JSON)
                .content(AGENT_BODY))
            .andExpect(status().isOk());

        verify(agentProxyService).runWebAgent(eq("code-1"), eq("p1"), any(), eq("ws1"), isNull(), any(), any());
    }

    @Test
    void dotInConversationId_rejectedBeforeService() throws Exception {
        mockMvc.perform(post(WEB_AGENT_CHAT_URL)
                .queryParam("workspace_id", "ws1")
                .queryParam("conversation_id", "bad.value")
                .contentType(MediaType.APPLICATION_JSON)
                .content(AGENT_BODY))
            .andExpect(status().isBadRequest())
            .andExpect(result -> assertThat(result.getResolvedException())
                .isInstanceOf(ConstraintViolationException.class));

        verifyNoInteractions(agentProxyService);
    }

    @Test
    void overLengthConversationId_rejectedBeforeService() throws Exception {
        mockMvc.perform(post(WEB_AGENT_CHAT_URL)
                .queryParam("workspace_id", "ws1")
                .queryParam("conversation_id", "a".repeat(65))
                .contentType(MediaType.APPLICATION_JSON)
                .content(AGENT_BODY))
            .andExpect(status().isBadRequest())
            .andExpect(result -> assertThat(result.getResolvedException())
                .isInstanceOf(ConstraintViolationException.class));

        verifyNoInteractions(agentProxyService);
    }

    @ControllerAdvice
    static class ConstraintViolationAdvice {
        @ExceptionHandler(ConstraintViolationException.class)
        public ResponseEntity<String> handle(ConstraintViolationException e) {
            return ResponseEntity.badRequest().body("validation error");
        }
    }
}

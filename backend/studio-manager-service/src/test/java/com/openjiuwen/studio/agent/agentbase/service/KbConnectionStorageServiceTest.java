/* Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved. */
package com.openjiuwen.studio.agent.agentbase.service;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;

import com.openjiuwen.studio.agent.agentbase.entity.KnowledgeBaseConnectionEntity;
import com.openjiuwen.studio.agent.agentbase.entity.KnowledgeBaseEntity;
import com.openjiuwen.studio.agent.agentbase.enums.KnowledgeBaseConnectionStatus;
import com.openjiuwen.studio.agent.agentbase.model.KnowledgeBaseConnectionParam;
import com.openjiuwen.studio.agent.agentbase.model.obs.KbConnectionObsData;
import com.openjiuwen.studio.agent.agentbase.model.obs.KbKnowledgeBaseObsData;
import com.openjiuwen.studio.agent.foundation.base.utils.JacksonUtils;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.mockito.Mockito;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.List;

/**
 * 校验知识库连接/知识库 OBS 文件的 JSON 字段契约（驼峰 key + knowledgeSource），
 * 这是 Python 运行时读取端依赖的协议，序列化结果必须与历史 Map 实现保持一致。
 */
class KbConnectionStorageServiceTest {

    private KbConnectionStorageService service;

    @BeforeEach
    void setUp() {
        service = new KbConnectionStorageService(Mockito.mock(MgObsService.class));
        ReflectionTestUtils.setField(service, "knowledgeSource", "CUSTOM");
    }

    private KnowledgeBaseConnectionEntity sampleConnection() {
        KnowledgeBaseConnectionEntity conn = new KnowledgeBaseConnectionEntity();
        conn.setId("conn-1");
        conn.setConnectorId("LakeSearchInside");
        conn.setName("my-conn");
        conn.setStatus(KnowledgeBaseConnectionStatus.OPEN);
        conn.setKrb5File("krb5");
        conn.setKeytabFile("keytab");
        conn.setParams(List.of(
            new KnowledgeBaseConnectionParam("endpoint", "http://host"),
            new KnowledgeBaseConnectionParam("password", "cipher")
        ));
        return conn;
    }

    @Test
    void buildConnectionData_serializesCamelCaseKeysWithKnowledgeSource() {
        KbConnectionObsData data = ReflectionTestUtils.invokeMethod(
            service, "buildConnectionData", sampleConnection(), "inside", "LakeSearch");
        assertNotNull(data);

        JsonNode json = JacksonUtils.readValue(JacksonUtils.toJson(data), JsonNode.class);
        // 驼峰 key（命名策略不可改写）+ 新增 knowledgeSource 标记
        assertEquals("conn-1", json.get("connectionId").asText());
        assertEquals("LakeSearchInside", json.get("connectorId").asText());
        assertEquals("inside", json.get("connectorType").asText());
        assertEquals("LakeSearch", json.get("connectorName").asText());
        assertEquals("CUSTOM", json.get("knowledgeSource").asText());
        assertEquals("OPEN", json.get("status").asText());
        // params 子对象 code/value
        assertTrue(json.get("params").isArray());
        assertEquals("endpoint", json.get("params").get(0).get("code").asText());
        assertEquals("http://host", json.get("params").get(0).get("value").asText());
    }

    @Test
    void buildKnowledgeBaseData_serializesCamelCaseKeys() {
        KnowledgeBaseEntity kb = new KnowledgeBaseEntity();
        kb.setId("kb-1");
        kb.setName("kb-name");
        kb.setType("INTERNAL");
        kb.setExternalId("ext-1");
        kb.setStatus("OPEN");
        kb.setKnowledgeBaseConnectionId("conn-1");

        KbKnowledgeBaseObsData data = ReflectionTestUtils.invokeMethod(
            service, "buildKnowledgeBaseData", kb);
        assertNotNull(data);

        JsonNode json = JacksonUtils.readValue(JacksonUtils.toJson(data), JsonNode.class);
        assertEquals("kb-1", json.get("knowledgeBaseId").asText());
        assertEquals("kb-name", json.get("knowledgeBaseName").asText());
        assertEquals("INTERNAL", json.get("type").asText());
        assertEquals("ext-1", json.get("externalId").asText());
        assertEquals("conn-1", json.get("connectionId").asText());
        // 非 OpenJiuwen 知识库没有模型配置，文件内容与历史保持一致
        assertFalse(json.has("modelConfig"));
        assertFalse(json.has("rerankerConfig"));
    }

    @Test
    void writeKnowledgeBase_keepsEachKnowledgeBasesOwnModels() {
        MgObsService mockObs = Mockito.mock(MgObsService.class);
        KbConnectionStorageService obsService = new KbConnectionStorageService(mockObs);

        KnowledgeBaseEntity kbA = new KnowledgeBaseEntity();
        kbA.setId("kb-a");
        kbA.setKnowledgeBaseConnectionId("default_lakesearch_inside_connection_id");
        kbA.setEmbeddingModelServiceId("embed-A");
        kbA.setRerankModelServiceId("rerank-A");
        kbA.setWorkspaceId("ws-A");
        KnowledgeBaseEntity kbB = new KnowledgeBaseEntity();
        kbB.setId("kb-b");
        kbB.setKnowledgeBaseConnectionId("default_lakesearch_inside_connection_id");
        kbB.setEmbeddingModelServiceId("embed-B");
        kbB.setWorkspaceId("ws-B");

        obsService.writeKnowledgeBaseToObs(kbA);
        obsService.writeKnowledgeBaseToObs(kbB);

        JsonNode jsonA = uploadedJson(mockObs, "kb-connection/ir/knowledge-base/kb-a.json");
        // 必须是 JSON 对象而非 JSON 字符串，Python 运行时直接按对象读取
        assertTrue(jsonA.get("modelConfig").isObject());
        assertEquals("embed-A", jsonA.get("modelConfig").get("model_service_id").asText());
        assertEquals("ws-A", jsonA.get("modelConfig").get("workspace_id").asText());
        assertEquals("0", jsonA.get("modelConfig").get("project_id").asText());
        assertEquals("", jsonA.get("modelConfig").get("auth_id").asText());
        assertEquals("rerank-A", jsonA.get("rerankerConfig").get("model_service_id").asText());

        JsonNode jsonB = uploadedJson(mockObs, "kb-connection/ir/knowledge-base/kb-b.json");
        assertEquals("embed-B", jsonB.get("modelConfig").get("model_service_id").asText());
        assertEquals("ws-B", jsonB.get("modelConfig").get("workspace_id").asText());
        assertFalse(jsonB.has("rerankerConfig"));
    }

    private JsonNode uploadedJson(MgObsService mockObs, String objectKey) {
        ArgumentCaptor<String> contentCaptor = ArgumentCaptor.forClass(String.class);
        verify(mockObs).uploadObsFile(eq(objectKey), contentCaptor.capture(), anyInt());
        return JacksonUtils.readValue(contentCaptor.getValue(), JsonNode.class);
    }

    @Test
    void connectionData_omitsNullFields() {
        KnowledgeBaseConnectionEntity conn = new KnowledgeBaseConnectionEntity();
        conn.setId("conn-2");
        conn.setConnectorId("Ragflow");
        // name/status/krb5File 等为 null —— NON_NULL 策略应省略

        KbConnectionObsData data = ReflectionTestUtils.invokeMethod(
            service, "buildConnectionData", conn, "outside", "Ragflow");
        JsonNode json = JacksonUtils.readValue(JacksonUtils.toJson(data), JsonNode.class);

        assertEquals("conn-2", json.get("connectionId").asText());
        assertTrue(json.has("knowledgeSource"));
        // null 字段被省略
        assertFalse(json.has("name"));
        assertFalse(json.has("status"));
    }

    @Test
    void writeOpenJiuwenConnection_serializesModelConfigParams() {
        MgObsService mockObs = Mockito.mock(MgObsService.class);
        KbConnectionStorageService obsService =
            new KbConnectionStorageService(mockObs);
        ReflectionTestUtils.setField(obsService, "knowledgeSource", "CUSTOM");

        KnowledgeBaseEntity kb = new KnowledgeBaseEntity();
        kb.setId("kb-1");
        kb.setEmbeddingModelServiceId("embed-ms-001");
        kb.setWorkspaceId("ws-001");

        obsService.writeOpenJiuwenConnectionToObs(
            "default_lakesearch_inside_connection_id", kb);

        ArgumentCaptor<String> contentCaptor = ArgumentCaptor.forClass(String.class);
        verify(mockObs).uploadObsFile(anyString(), contentCaptor.capture(), anyInt());

        JsonNode json = JacksonUtils.readValue(contentCaptor.getValue(), JsonNode.class);
        assertEquals("default_lakesearch_inside_connection_id", json.get("connectionId").asText());
        assertEquals("OpenJiuwen", json.get("connectorId").asText());
        assertEquals("inside", json.get("connectorType").asText());
        assertEquals("OpenJiuwen", json.get("knowledgeSource").asText());

        ArrayNode params = (ArrayNode) json.get("params");
        assertNotNull(params);
        assertEquals(1, params.size());
        assertEquals("model_config", params.get(0).get("code").asText());

        JsonNode modelConfig = JacksonUtils.readValue(params.get(0).get("value").asText(), JsonNode.class);
        assertEquals("embed-ms-001", modelConfig.get("model_service_id").asText());
        assertEquals("ws-001", modelConfig.get("workspace_id").asText());
        assertFalse(json.has("reranker_config"));
    }

    @Test
    void writeOpenJiuwenConnection_includesRerankerWhenPresent() {
        MgObsService mockObs = Mockito.mock(MgObsService.class);
        KbConnectionStorageService obsService =
            new KbConnectionStorageService(mockObs);
        ReflectionTestUtils.setField(obsService, "knowledgeSource", "CUSTOM");

        KnowledgeBaseEntity kb = new KnowledgeBaseEntity();
        kb.setId("kb-1");
        kb.setEmbeddingModelServiceId("embed-ms-001");
        kb.setRerankModelServiceId("rerank-ms-001");
        kb.setWorkspaceId("ws-002");

        obsService.writeOpenJiuwenConnectionToObs("conn-1", kb);

        ArgumentCaptor<String> contentCaptor = ArgumentCaptor.forClass(String.class);
        verify(mockObs).uploadObsFile(anyString(), contentCaptor.capture(), anyInt());

        JsonNode json = JacksonUtils.readValue(contentCaptor.getValue(), JsonNode.class);
        ArrayNode params = (ArrayNode) json.get("params");
        assertEquals(2, params.size());
        assertEquals("model_config", params.get(0).get("code").asText());
        assertEquals("reranker_config", params.get(1).get("code").asText());

        JsonNode rerankerConfig = JacksonUtils.readValue(params.get(1).get("value").asText(), JsonNode.class);
        assertEquals("rerank-ms-001", rerankerConfig.get("model_service_id").asText());
        assertEquals("ws-002", rerankerConfig.get("workspace_id").asText());
    }

    @Test
    void hasOpenJiuwenModelConfig_detectsPresenceInObsJson() {
        MgObsService mockObs = Mockito.mock(MgObsService.class);
        KbConnectionStorageService obsService = new KbConnectionStorageService(mockObs);

        Mockito.when(mockObs.getObjectOrNull("kb-connection/ir/connection/conn-with-model.json"))
            .thenReturn("{\"connectionId\":\"conn-with-model\",\"params\":[{\"code\":\"model_config\",\"value\":\"{\\\"model_service_id\\\":\\\"svc-1\\\"}\"}]}");
        Mockito.when(mockObs.getObjectOrNull("kb-connection/ir/connection/conn-no-model.json"))
            .thenReturn("{\"connectionId\":\"conn-no-model\",\"params\":[{\"code\":\"auth_mode\",\"value\":\"openjiuwen\"}]}");
        Mockito.when(mockObs.getObjectOrNull("kb-connection/ir/connection/conn-missing.json"))
            .thenReturn(null);

        assertTrue(obsService.hasOpenJiuwenModelConfig("conn-with-model"));
        assertFalse(obsService.hasOpenJiuwenModelConfig("conn-no-model"));
        assertFalse(obsService.hasOpenJiuwenModelConfig("conn-missing"));
    }
}

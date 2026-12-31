/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.workflow.jiuwen.adapt;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.mockStatic;

import com.openjiuwen.studio.agent.common.utils.SpringBeanUtils;
import com.openjiuwen.studio.agent.manager.dto.WorkflowFieldVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowNodeVO;
import com.openjiuwen.studio.agent.manager.service.WorkflowManagementService;

import org.junit.jupiter.api.Test;
import org.mockito.MockedStatic;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * ParamExtractionAdapter 单元测试 — 领域对象子字段 schema 透传。
 *
 * 覆盖：
 * 1. adaptConfig() — 从节点入参 domain_objects 的 schema 按对象 name 匹配，写入对应 domainObjectIr
 * 2. 入参中没有对应 schema 时不造 schema 键，已有 id / processingWorkflows 保持不变
 */
class ParamExtractionAdapterTest {

    private static final String SCHEMA = "schema";

    private static final String DOMAIN_OBJECTS_IR_KEY = "domainObjects";

    private static final String PROCESSING_WORKFLOWS_IR_KEY = "processingWorkflows";

    private final ParamExtractionAdapter adapter = new ParamExtractionAdapter();

    // ─── helpers ────────────────────────────────────────────────────

    private Map<String, Object> leaf(String name, String type, String description) {
        Map<String, Object> field = new HashMap<>();
        field.put("name", name);
        field.put("type", type);
        field.put("description", description);
        return field;
    }

    private Map<String, Object> domainObjectSchema(String name, List<Map<String, Object>> fields) {
        Map<String, Object> schema = new HashMap<>();
        schema.put("name", name);
        schema.put("type", "object");
        schema.put(SCHEMA, fields);
        return schema;
    }

    private Map<String, Object> domainObjectConfig(String name) {
        Map<String, Object> domainObject = new HashMap<>();
        domainObject.put("name", name);
        domainObject.put("processing_workflows", new ArrayList<>());
        return domainObject;
    }

    private WorkflowNodeVO makeNode(List<WorkflowFieldVO> inputs, List<Map<String, Object>> domainObjects) {
        Map<String, Object> configs = new HashMap<>();
        configs.put("domain_objects", domainObjects);
        WorkflowNodeVO vo = new WorkflowNodeVO();
        vo.setType("ParamExtraction");
        vo.setInputs(inputs);
        vo.setConfigs(configs);
        return vo;
    }

    private WorkflowFieldVO domainObjectsInput(List<Map<String, Object>> schema) {
        return new WorkflowFieldVO().setName("domain_objects").setType("object").setSchema(schema);
    }

    @SuppressWarnings("unchecked")
    private List<Map<String, Object>> adaptDomainObjects(WorkflowNodeVO vo) {
        try (MockedStatic<SpringBeanUtils> beans = mockStatic(SpringBeanUtils.class)) {
            beans.when(() -> SpringBeanUtils.getBean(WorkflowManagementService.class))
                .thenReturn(mock(WorkflowManagementService.class));

            Map<String, Object> result = adapter.adaptConfig(vo);
            return (List<Map<String, Object>>) result.get(DOMAIN_OBJECTS_IR_KEY);
        }
    }

    // ─── adaptConfig — 领域对象 schema 透传 ──────────────────────────

    @Test
    void adaptConfig_passesDomainObjectSchemaFromInputs() {
        List<Map<String, Object>> personFields = List.of(
            leaf("name", "string", "姓名"),
            domainObjectSchema("address", List.of(leaf("city", "string", "城市"))));
        List<Map<String, Object>> companyFields = List.of(leaf("name", "string", "公司名称"));
        WorkflowNodeVO vo = makeNode(
            List.of(domainObjectsInput(List.of(
                domainObjectSchema("person", personFields),
                domainObjectSchema("company", companyFields)))),
            List.of(domainObjectConfig("person"), domainObjectConfig("company")));

        List<Map<String, Object>> domainObjects = adaptDomainObjects(vo);

        assertEquals(2, domainObjects.size());
        assertEquals("person", domainObjects.get(0).get("id"));
        // 嵌套子字段原样透传，由运行时展平
        assertEquals(personFields, domainObjects.get(0).get(SCHEMA));
        assertEquals(List.of(), domainObjects.get(0).get(PROCESSING_WORKFLOWS_IR_KEY));
        assertEquals("company", domainObjects.get(1).get("id"));
        assertEquals(companyFields, domainObjects.get(1).get(SCHEMA));
    }

    @Test
    void adaptConfig_domainObjectWithoutFieldDefinition_hasNoSchemaKey() {
        // person 在入参中没有定义，team 定义了但没有子字段
        WorkflowNodeVO vo = makeNode(
            List.of(domainObjectsInput(List.of(
                domainObjectSchema("company", List.of(leaf("name", "string", "公司名称"))),
                domainObjectSchema("team", null)))),
            List.of(domainObjectConfig("person"), domainObjectConfig("company"), domainObjectConfig("team")));

        List<Map<String, Object>> domainObjects = adaptDomainObjects(vo);

        assertEquals(3, domainObjects.size());
        assertEquals("person", domainObjects.get(0).get("id"));
        assertFalse(domainObjects.get(0).containsKey(SCHEMA));
        assertEquals(List.of(leaf("name", "string", "公司名称")), domainObjects.get(1).get(SCHEMA));
        assertEquals("team", domainObjects.get(2).get("id"));
        assertFalse(domainObjects.get(2).containsKey(SCHEMA));
        assertEquals(List.of(), domainObjects.get(2).get(PROCESSING_WORKFLOWS_IR_KEY));
    }

    @Test
    void adaptConfig_withoutInputs_keepsIdAndProcessingWorkflows() {
        WorkflowNodeVO vo = makeNode(null, List.of(domainObjectConfig("person")));

        List<Map<String, Object>> domainObjects = adaptDomainObjects(vo);

        assertEquals(1, domainObjects.size());
        assertEquals("person", domainObjects.get(0).get("id"));
        assertFalse(domainObjects.get(0).containsKey(SCHEMA));
        assertEquals(List.of(), domainObjects.get(0).get(PROCESSING_WORKFLOWS_IR_KEY));
    }
}

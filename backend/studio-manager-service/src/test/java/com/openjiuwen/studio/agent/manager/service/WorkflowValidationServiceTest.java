/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */

package com.openjiuwen.studio.agent.manager.service;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.MockedStatic;
import org.springframework.test.util.ReflectionTestUtils;

import com.openjiuwen.studio.agent.common.enums.NodeType;
import com.openjiuwen.studio.agent.common.enums.StudioError;
import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.common.utils.I18nUtil;
import com.openjiuwen.studio.agent.common.utils.RequestContextUtils;
import com.openjiuwen.studio.agent.manager.dto.WorkflowEdgeVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowFieldVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowFieldVOValue;
import com.openjiuwen.studio.agent.manager.dto.WorkflowNodeVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowValidationVO;
import com.openjiuwen.studio.agent.manager.dto.WorkflowValidationVOErrors;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;
import com.openjiuwen.studio.agent.manager.service.md.ModelServiceManager;
import com.openjiuwen.studio.agent.manager.service.plugin.IPluginBase;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.mockStatic;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.anyMap;
import static org.mockito.ArgumentMatchers.anySet;
import static org.mockito.ArgumentMatchers.eq;

/**
 * WorkflowValidationService 默认值类型校验相关纯函数单元测试。
 * 覆盖 bug001 高/中/低风险修复：parseJsonValue / isElementTypeValid / isDefaultValueTypeValid / isNameValid。
 * 被测方法为 private 纯函数。service 用 new 实例，i18nUtil 等字段通过反射注入 mock
 * （validateSchemaFieldNames/validateStartNodeDefaultValues 命中违规时调 i18nUtil.getMessage）。
 */
class WorkflowValidationServiceTest {

    private final WorkflowValidationService service = new WorkflowValidationService();

    private IrAdapterService irAdapterService;

    @BeforeEach
    void setUp() {
        // 注入 i18nUtil mock，避免 validateSchemaFieldNames/validateStartNodeDefaultValues 命中违规时 NPE。
        // 返回带 {0}/{1} 占位符的模板串：被测代码外层用 MessageFormat.format 把
        // 节点 ID/字段名替换进 reason（validateSchemaFieldNames_arrayObjectNested_shouldRecurse
        // 断言错误原因含违规字段名 123）。Mockito 会把单参 varargs 调用归入两参存根，
        // 两个存根必须给同一模板才一致。
        I18nUtil i18nUtil = mock(I18nUtil.class);
        when(i18nUtil.getMessage(anyString())).thenReturn("mocked message {0} {1}");
        when(i18nUtil.getMessage(anyString(), any(Object[].class))).thenReturn("mocked message {0} {1}");
        ReflectionTestUtils.setField(service, "i18nUtil", i18nUtil);

        // 注入 irAdapterService mock：AGENT 节点工具存在性校验（issue-1729 回归链）走该依赖。
        irAdapterService = mock(IrAdapterService.class);
        ReflectionTestUtils.setField(service, "irAdapterService", irAdapterService);
    }

    // ===== parseJsonValue（高风险：默认值 JSON 字符串解析）=====

    @Test
    void parseJsonObjectString_shouldReturnMap() {
        Object result = invoke("parseJsonValue", "{\"a\":1}");
        assertTrue(result instanceof Map, "JSON 对象字符串应解析为 Map");
    }

    @Test
    void parseJsonArrayString_shouldReturnList() {
        Object result = invoke("parseJsonValue", "[1,2,3]");
        assertTrue(result instanceof List, "JSON 数组字符串应解析为 List");
    }

    @Test
    void parseEmptyArrayString_shouldReturnEmptyList() {
        Object result = invoke("parseJsonValue", "[]");
        assertTrue(result instanceof List, "空数组字符串应解析为空 List");
        assertEquals(0, ((List<?>) result).size());
    }

    @Test
    void parseNonJsonString_shouldReturnOriginal() {
        // 非 JSON 字符串应原样返回（交给后续 instanceof 判定）
        Object result = invoke("parseJsonValue", "hello");
        assertEquals("hello", result);
    }

    @Test
    void parseNonString_shouldReturnOriginal() {
        // 非 String 输入原样返回
        List<Object> list = List.of(1, 2);
        Object result = invoke("parseJsonValue", list);
        assertSame(list, result);
    }

    @Test
    void parseBlankString_shouldReturnOriginal() {
        Object result = invoke("parseJsonValue", "   ");
        assertEquals("   ", result, "空白字符串原样返回");
    }

    // ===== isNameValid（字段名正则：不能以数字开头）=====

    @Test
    void isNameValid_legalName_shouldReturnTrue() {
        assertTrue(invokeNameValid("ppp"), "合法字段名应通过");
        assertTrue(invokeNameValid("_name"), "下划线开头合法");
        assertTrue(invokeNameValid("name_1"), "含数字合法");
    }

    @Test
    void isNameValid_digitStart_shouldReturnFalse() {
        assertFalse(invokeNameValid("123"), "数字开头应拒绝");
        assertFalse(invokeNameValid("1abc"), "数字开头应拒绝");
    }

    @Test
    void isNameValid_null_shouldReturnFalse() {
        assertFalse(invokeNameValid(null), "null 应拒绝");
    }

    // ===== FEAT-093 isHeaderChannelField（头通道豁免：location 或 标记描述）=====

    @Test
    void isHeaderChannelField_locationHeaders_shouldReturnTrue() {
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setLocation("Headers");
        field.setName("456");
        assertTrue(invokeHeaderChannelField(field), "location=Headers 直通豁免");
    }

    @Test
    void isHeaderChannelField_markerDescWithHeaderTokenName_shouldReturnTrue() {
        // 历史 DSL 兜底：标记描述 + 标识符非法但 HTTP 头名合法（数字开头等）→ 豁免
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setDescription(IrAdapterService.DYNAMIC_AUTH_PARAM_DESC);
        field.setName("456");
        assertTrue(invokeHeaderChannelField(field), "标记描述+合法头名应豁免（456 动态头人群）");
    }

    @Test
    void isHeaderChannelField_markerDescWithIllegalHeaderName_shouldReturnFalse() {
        // 兜底收窄：description 是用户可自由编辑字段——头名非法的名字不因
        // 填写标记串获得豁免（防任意参数绕过 isNameValid）
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setDescription(IrAdapterService.DYNAMIC_AUTH_PARAM_DESC);
        field.setName("my param");
        assertFalse(invokeHeaderChannelField(field), "头名非法（含空格）不应豁免");
        field.setName("bad\r\nname");
        assertFalse(invokeHeaderChannelField(field), "头名含控制字符不应豁免");
    }

    @Test
    void isHeaderChannelField_markerDescWithNullName_shouldReturnFalse() {
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setDescription(IrAdapterService.DYNAMIC_AUTH_PARAM_DESC);
        assertFalse(invokeHeaderChannelField(field), "无字段名不豁免");
    }

    @Test
    void isHeaderChannelField_plainDesc_shouldReturnFalse() {
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setDescription("dynamic auth credential, bind value in workflowX");
        field.setName("456");
        assertFalse(invokeHeaderChannelField(field), "非标记描述不豁免");
    }

    private boolean invokeHeaderChannelField(WorkflowFieldVO field) {
        return (boolean) ReflectionTestUtils.invokeMethod(service, "isHeaderChannelField", field);
    }

    // ===== isElementTypeValid：integer 整数约束（低风险）=====

    @Test
    void isElementTypeValid_integer_shouldRejectFloat() {
        assertFalse(invokeIsElementTypeValid(1.5, "integer", null), "integer 不应接受浮点 1.5");
        assertFalse(invokeIsElementTypeValid("1.5", "integer", null), "integer 不应接受字符串 \"1.5\"");
    }

    @Test
    void isElementTypeValid_integer_shouldAcceptInteger() {
        assertTrue(invokeIsElementTypeValid(1, "integer", null), "integer 应接受整数 1");
        assertTrue(invokeIsElementTypeValid(1.0, "integer", null), "1.0 无小数部分应通过");
        assertTrue(invokeIsElementTypeValid(-3, "integer", null), "负整数应通过");
        assertTrue(invokeIsElementTypeValid("1", "integer", null), "字符串整数应通过");
    }

    @Test
    void isElementTypeValid_number_shouldAcceptFloat() {
        assertTrue(invokeIsElementTypeValid(1.5, "number", null), "number 应接受浮点");
        assertTrue(invokeIsElementTypeValid("1.5", "number", null), "number 应接受字符串浮点");
        assertTrue(invokeIsElementTypeValid(1, "number", null), "number 应接受整数");
    }

    @Test
    void isElementTypeValid_number_shouldRejectNaNAndInfinity() {
        // 与前端 Number.isFinite 一致，拒绝 NaN/Infinity
        // Double.parseDouble 对 "NaN"/"Infinity" 不抛异常，需显式 finite 校验
        assertFalse(invokeIsElementTypeValid("NaN", "number", null), "number 不应接受字符串 NaN");
        assertFalse(invokeIsElementTypeValid("Infinity", "number", null), "number 不应接受字符串 Infinity");
        assertFalse(invokeIsElementTypeValid("-Infinity", "number", null), "number 不应接受字符串 -Infinity");
        assertFalse(invokeIsElementTypeValid(Double.NaN, "number", null), "number 不应接受 Double.NaN");
        assertFalse(invokeIsElementTypeValid(Double.POSITIVE_INFINITY, "number", null), "number 不应接受 Infinity");
    }

    @Test
    void isElementTypeValid_integer_shouldRejectNaNAndInfinity() {
        assertFalse(invokeIsElementTypeValid("NaN", "integer", null), "integer 不应接受 NaN");
        assertFalse(invokeIsElementTypeValid("Infinity", "integer", null), "integer 不应接受 Infinity");
        assertFalse(invokeIsElementTypeValid(Double.NaN, "integer", null), "integer 不应接受 Double.NaN");
    }

    @Test
    void isElementTypeValid_string_shouldRejectNumber() {
        assertFalse(invokeIsElementTypeValid(1, "string", null), "string 不应接受数字");
        assertTrue(invokeIsElementTypeValid("abc", "string", null), "string 应接受字符串");
    }

    @Test
    void isElementTypeValid_boolean_shouldAcceptBooleanAndStringBoolean() {
        // 高风险修复：兼容前端 START 节点布尔默认值以字符串 "true"/"false" 写入 value.default
        assertTrue(invokeIsElementTypeValid(true, "boolean", null), "boolean 应接受 Boolean 实例");
        assertTrue(invokeIsElementTypeValid(false, "boolean", null), "boolean 应接受 Boolean 实例");
        assertTrue(invokeIsElementTypeValid("true", "boolean", null), "boolean 应接受字符串 \"true\"");
        assertTrue(invokeIsElementTypeValid("false", "boolean", null), "boolean 应接受字符串 \"false\"");
        assertFalse(invokeIsElementTypeValid("yes", "boolean", null), "boolean 不应接受非布尔字符串");
        assertFalse(invokeIsElementTypeValid(1, "boolean", null), "boolean 不应接受数字");
    }

    @Test
    void isElementTypeValid_object_jsonString_shouldParseAndValidate() {
        // object 分支应解析 JSON 字符串再校验
        assertTrue(invokeIsElementTypeValid("{\"a\":1}", "object", null), "JSON 对象字符串应通过");
        assertFalse(invokeIsElementTypeValid("hello", "object", null), "非 JSON 字符串应拒绝");
    }

    @Test
    void isElementTypeValid_array_jsonString_shouldParseAndValidate() {
        // array 分支应解析 JSON 字符串，并递归校验元素类型（中风险 2）
        assertTrue(invokeIsElementTypeValid("[1,2]", "array", null), "JSON 数组字符串无 schema 应通过");
        assertFalse(invokeIsElementTypeValid("123", "array", null), "非数组应拒绝");
    }

    @Test
    void isElementTypeValid_array_withElementSchema_shouldValidateElements() {
        // array + schema={type:string}：元素应为 string，数字元素应拒绝（中风险 2）
        Map<String, Object> schema = new HashMap<>();
        schema.put("type", "string");
        assertFalse(invokeIsElementTypeValid(List.of(1, 2), "array", schema), "array<string> 元素为数字应拒绝");
        assertTrue(invokeIsElementTypeValid(List.of("a", "b"), "array", schema), "array<string> 元素为字符串应通过");
    }

    @Test
    void isElementTypeValid_array_withObjectElementSchema_shouldValidateSubFields() {
        // array + schema={type:object, schema:[{name:name,type:string}]}：元素子字段类型应递归校验
        Map<String, Object> nameField = new HashMap<>();
        nameField.put("name", "name");
        nameField.put("type", "string");
        Map<String, Object> elementSchema = new HashMap<>();
        elementSchema.put("type", "object");
        elementSchema.put("schema", List.of(nameField));

        Map<String, Object> validObj = new HashMap<>();
        validObj.put("name", "ppp");
        assertTrue(invokeIsElementTypeValid(List.of(validObj), "array", elementSchema), "元素子字段类型正确应通过");

        Map<String, Object> invalidObj = new HashMap<>();
        invalidObj.put("name", 123); // name 应 string 实 number
        assertFalse(invokeIsElementTypeValid(List.of(invalidObj), "array", elementSchema), "元素子字段类型错误应拒绝");
    }

    // ===== isDefaultValueTypeValid：默认值类型校验（高风险 + 中风险）=====

    @Test
    void isDefaultValueTypeValid_arrayJsonString_shouldNotFalseReport() {
        // 高风险：前端复杂类型默认值以 JSON 字符串写入 value.default，不应被误报类型不匹配
        WorkflowFieldVO field = buildField("array<object>",
            buildObjectElementSchema(List.of(buildSubField("name", "string"))));
        assertTrue(invokeIsDefaultValueTypeValid(field, "[{\"name\":\"x\"}]"), "合法 array<object> JSON 字符串默认值不应被误报");
    }

    @Test
    void isDefaultValueTypeValid_objectJsonString_shouldNotFalseReport() {
        WorkflowFieldVO field = buildField("object",
            List.of(buildSubField("a", "integer")));
        assertTrue(invokeIsDefaultValueTypeValid(field, "{\"a\":1}"), "合法 object JSON 字符串默认值不应被误报");
    }

    @Test
    void isDefaultValueTypeValid_objectWithArrayObjectSubField_shouldRecurse() {
        // reviewer 风险:object 默认值的子字段类型为 array<object>（带尖括号），
        // isElementTypeValid 原 switch 无 array<...> 分支走 default 返回 true 跳过元素递归。
        // 子字段 arr 类型 array<object>，schema 为元素描述 {type:object, schema:[{name:name,type:string}]}
        Map<String, Object> nameField = buildSubField("name", "string");
        Map<String, Object> elementDesc = new HashMap<>();
        elementDesc.put("type", "object");
        elementDesc.put("schema", List.of(nameField));
        Map<String, Object> arrSubField = buildSubField("arr", "array<object>");
        arrSubField.put("schema", elementDesc);

        WorkflowFieldVO field = buildField("object", List.of(arrSubField));
        // 合法：arr 元素子字段类型正确
        assertTrue(invokeIsDefaultValueTypeValid(field, "{\"arr\":[{\"name\":\"x\"}]}"),
            "object 子字段 array<object> 合法默认值应通过");
        // 非法：arr 元素子字段 name 应 string 实 number
        assertFalse(invokeIsDefaultValueTypeValid(field, "{\"arr\":[{\"name\":123}]}"),
            "object 子字段 array<object> 元素子字段类型不匹配应拒绝（递归校验）");
    }

    @Test
    void isDefaultValueTypeValid_arrayObject_mismatchedElementField_shouldReject() {
        // 中风险：array<object> 元素子字段类型不匹配应拒绝
        WorkflowFieldVO field = buildField("array<object>",
            buildObjectElementSchema(List.of(buildSubField("name", "string"))));
        assertFalse(invokeIsDefaultValueTypeValid(field, "[{\"name\":123}]"), "元素子字段 name 应 string 实 number 应拒绝");
    }

    @Test
    void isDefaultValueTypeValid_integerFloat_shouldReject() {
        // 低风险：integer 默认值 1.5 应拒绝
        WorkflowFieldVO field = buildField("integer", null);
        assertFalse(invokeIsDefaultValueTypeValid(field, "1.5"), "integer 默认值 1.5 应拒绝");
        assertTrue(invokeIsDefaultValueTypeValid(field, "1"), "integer 默认值 1 应通过");
    }

    // ===== validateSchemaFieldNames：array<object> 递归（低风险4）=====

    @Test
    void validateSchemaFieldNames_arrayObjectNested_shouldRecurse() {
        // 子字段类型为 array<object>，其元素 object 的子字段名违规应被递归发现
        // schema = [{name:addr, type:array<object>, schema:{type:object, schema:[{name:123, type:string}]}}]
        Map<String, Object> grandChild = buildSubField("123", "string");
        Map<String, Object> elementDesc = new HashMap<>();
        elementDesc.put("type", "object");
        elementDesc.put("schema", List.of(grandChild));
        Map<String, Object> subField = buildSubField("addr", "array<object>");
        subField.put("schema", elementDesc);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateSchemaFieldNames", List.of(subField), node, errors);

        assertFalse(errors.isEmpty(), "array<object> 嵌套子字段名 123 违规应被发现");
        assertTrue(errors.stream().anyMatch(e -> e.getReason().contains("123")), "错误原因应含字段名 123");
    }

    @Test
    void validateSchemaFieldNames_arrayNested_shouldRecurse() {
        // 子字段类型为 array（无尖括号）+ schema 元素为 object，子字段名违规应被发现
        Map<String, Object> grandChild = buildSubField("456", "string");
        Map<String, Object> elementDesc = new HashMap<>();
        elementDesc.put("type", "object");
        elementDesc.put("schema", List.of(grandChild));
        Map<String, Object> subField = buildSubField("addr", "array");
        subField.put("schema", elementDesc);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateSchemaFieldNames", List.of(subField), node, errors);

        assertFalse(errors.isEmpty(), "array 嵌套子字段名 456 违规应被发现");
    }

    @Test
    void validateSchemaFieldNames_allValid_shouldNotReport() {
        Map<String, Object> grandChild = buildSubField("city", "string");
        Map<String, Object> elementDesc = new HashMap<>();
        elementDesc.put("type", "object");
        elementDesc.put("schema", List.of(grandChild));
        Map<String, Object> subField = buildSubField("addr", "array<object>");
        subField.put("schema", elementDesc);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateSchemaFieldNames", List.of(subField), node, errors);

        assertTrue(errors.isEmpty(), "全合法应不报错");
    }

    // ===== validateStartNodeDefaultValues：generated 默认值不再跳过（高风险）=====

    @Test
    void validateStartNodeDefaultValues_generatedWithInvalidDefault_shouldReport() {
        // 高风险：前端 getInitOutputParamConfig 创建开始节点输出 value.type 默认 generated，
        // set-default 写默认值只改 value.default 不改 type，故 generated + 非法默认值应被校验而非跳过。
        WorkflowFieldVO field = buildField("array<object>",
            buildObjectElementSchema(List.of(buildSubField("name", "string"))));
        WorkflowFieldVOValue value = new WorkflowFieldVOValue();
        value.setType(WorkflowFieldVOValue.TypeEnum.GENERATED);
        value.setDefault("[{\"name\":123}]"); // name 应 string 实 number
        field.setValue(value);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateStartNodeDefaultValues", List.of(field), node, errors);

        assertFalse(errors.isEmpty(), "generated 类型 + 非法默认值应报错（不应跳过）");
    }

    @Test
    void validateStartNodeDefaultValues_generatedWithValidDefault_shouldNotReport() {
        WorkflowFieldVO field = buildField("array<object>",
            buildObjectElementSchema(List.of(buildSubField("name", "string"))));
        WorkflowFieldVOValue value = new WorkflowFieldVOValue();
        value.setType(WorkflowFieldVOValue.TypeEnum.GENERATED);
        value.setDefault("[{\"name\":\"x\"}]"); // 合法
        field.setValue(value);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateStartNodeDefaultValues", List.of(field), node, errors);

        assertTrue(errors.isEmpty(), "generated 类型 + 合法默认值应不报错");
    }

    @Test
    void validateStartNodeDefaultValues_ref_shouldSkip() {
        // ref 引用别的节点，无字面量默认值，应跳过
        WorkflowFieldVO field = buildField("array<object>", null);
        WorkflowFieldVOValue value = new WorkflowFieldVOValue();
        value.setType(WorkflowFieldVOValue.TypeEnum.REF);
        value.setDefault("invalid_not_checked");
        field.setValue(value);

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        WorkflowValidationService.Node node = mock(WorkflowValidationService.Node.class);
        when(node.getId()).thenReturn("node_start");
        when(node.getType()).thenReturn("Start");
        ReflectionTestUtils.invokeMethod(service, "validateStartNodeDefaultValues", List.of(field), node, errors);

        assertTrue(errors.isEmpty(), "ref 类型应跳过校验");
    }

    // ===== 辅助方法 =====

    private Object invoke(String methodName, Object... args) {
        return ReflectionTestUtils.invokeMethod(service, methodName, args);
    }

    private boolean invokeNameValid(String name) {
        return (boolean) ReflectionTestUtils.invokeMethod(service, "isNameValid", name);
    }

    private boolean invokeIsElementTypeValid(Object value, String type, Object schema) {
        return (boolean) ReflectionTestUtils.invokeMethod(service, "isElementTypeValid", value, type, schema);
    }

    private boolean invokeIsDefaultValueTypeValid(WorkflowFieldVO field, Object defaultValue) {
        return (boolean) ReflectionTestUtils.invokeMethod(service, "isDefaultValueTypeValid", field, defaultValue);
    }

    private static void assertSame(Object expected, Object actual) {
        assertTrue(expected == actual, "应返回同一对象引用");
    }

    /** 构造 WorkflowFieldVO，type 为声明类型，schema 为子字段声明。 */
    private WorkflowFieldVO buildField(String type, Object schema) {
        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setName("test_field");
        field.setType(type);
        field.setSchema(schema);
        return field;
    }

    /** 构造后端 schema 子字段描述 Map（{name, type, schema}）。 */
    private Map<String, Object> buildSubField(String name, String type) {
        Map<String, Object> sub = new HashMap<>();
        sub.put("name", name);
        sub.put("type", type);
        return sub;
    }

    /** array<object> 的 schema 为元素描述 {type:object, schema:[子字段列表]}。 */
    private Map<String, Object> buildObjectElementSchema(List<Map<String, Object>> subFields) {
        Map<String, Object> elementSchema = new HashMap<>();
        elementSchema.put("type", "object");
        elementSchema.put("schema", subFields);
        return elementSchema;
    }

    // ===== 插件引用类型兼容（bug 5142740）=====

    @Test
    void isRefTypeCompatible_integerVsString_shouldBeFalse() {
        Boolean ok = (Boolean) invoke("isRefTypeCompatible", "integer", "string");
        assertFalse(ok, "integer 入参不可引用 string");
    }

    @Test
    void isRefTypeCompatible_stringVsFileImage_shouldBeTrue() {
        Boolean ok = (Boolean) invoke("isRefTypeCompatible", "string", "file/image");
        assertTrue(ok, "string 入参可兼容 file/image");
    }

    @Test
    void isRefTypeCompatible_stringVsFileVideo_shouldBeTrue() {
        Boolean ok = (Boolean) invoke("isRefTypeCompatible", "string", "file/video");
        assertTrue(ok, "string 入参可兼容 file/video");
    }

    @Test
    void normalizeWorkflowFieldType_arrayWithSchema_shouldExpand() {
        WorkflowFieldVO field = buildField("array", Map.of("type", "string"));
        String normalized = (String) invoke("normalizeWorkflowFieldType", field);
        assertEquals("array<string>", normalized);
    }

    @Test
    void validateRefTypeMatch_pluginIntegerRefQuery_shouldAddError() {
        WorkflowFieldVO startQuery = new WorkflowFieldVO();
        startQuery.setName("query");
        startQuery.setType("string");

        WorkflowNodeVO startInfo = new WorkflowNodeVO();
        startInfo.setId("node_start");
        startInfo.setType("Start");
        startInfo.setOutputs(List.of(startQuery));

        WorkflowFieldVO pluginInput = new WorkflowFieldVO();
        pluginInput.setName("count");
        pluginInput.setType("integer");

        WorkflowNodeVO pluginInfo = new WorkflowNodeVO();
        pluginInfo.setId("node_plugin");
        pluginInfo.setType("Plugin");
        pluginInfo.setInputs(List.of(pluginInput));

        WorkflowValidationService.Node startNode = new WorkflowValidationService.Node(startInfo);
        WorkflowValidationService.Node pluginNode = new WorkflowValidationService.Node(pluginInfo);

        Map<String, WorkflowValidationService.Node> nodeMap = new HashMap<>();
        nodeMap.put("node_start", startNode);
        nodeMap.put("node_plugin", pluginNode);

        Map<String, String> refMap = new HashMap<>();
        refMap.put("ref_node_id", "node_start");
        refMap.put("ref_var_name", "query");
        refMap.put("source", "system");

        java.util.Set<WorkflowValidationVOErrors> errors = new java.util.HashSet<>();
        ReflectionTestUtils.invokeMethod(service, "validateRefTypeMatch", nodeMap, refMap, pluginNode, pluginInput,
            errors);
        assertFalse(errors.isEmpty(), "插件 integer 引用 start.query(string) 应报类型不一致");
    }

    @Test
    void validateRefTypeMatch_stringExpectedArrayActual_shouldPass() {
        // !2886：runtime 对期望 string 的入参统一执行 str() 隐式强转，放行任意非空类型
        // 避免存量不兼容（见 WorkflowValidationService.isSingleExpectedTypeCompatible）
        WorkflowFieldVO startData = new WorkflowFieldVO();
        startData.setName("data");
        startData.setType("array");

        WorkflowNodeVO startInfo = new WorkflowNodeVO();
        startInfo.setId("node_start");
        startInfo.setType("Start");
        startInfo.setOutputs(List.of(startData));

        WorkflowFieldVO pluginInput = new WorkflowFieldVO();
        pluginInput.setName("coordinates");
        pluginInput.setType("string");

        WorkflowNodeVO pluginInfo = new WorkflowNodeVO();
        pluginInfo.setId("node_plugin");
        pluginInfo.setType("Plugin");
        pluginInfo.setInputs(List.of(pluginInput));

        WorkflowValidationService.Node startNode = new WorkflowValidationService.Node(startInfo);
        WorkflowValidationService.Node pluginNode = new WorkflowValidationService.Node(pluginInfo);

        Map<String, WorkflowValidationService.Node> nodeMap = new HashMap<>();
        nodeMap.put("node_start", startNode);
        nodeMap.put("node_plugin", pluginNode);

        Map<String, String> refMap = new HashMap<>();
        refMap.put("ref_node_id", "node_start");
        refMap.put("ref_var_name", "data");
        refMap.put("source", "system");

        java.util.Set<WorkflowValidationVOErrors> errors = new java.util.HashSet<>();
        ReflectionTestUtils.invokeMethod(service, "validateRefTypeMatch", nodeMap, refMap, pluginNode, pluginInput,
            errors);
        assertTrue(errors.isEmpty(), "string 入参引用 array 上游应放行（运行时 str() 隐式强转）");
    }

    @Test
    void resolveOutputFieldByRefPath_nestedObject_shouldResolveLeafType() {
        WorkflowFieldVO userId = new WorkflowFieldVO();
        userId.setName("user_id");
        userId.setType("string");

        WorkflowFieldVO sys = new WorkflowFieldVO();
        sys.setName("sys");
        sys.setType("object");
        sys.setSchema(List.of(userId));

        WorkflowFieldVO resolved = (WorkflowFieldVO) invoke("resolveOutputFieldByRefPath", List.of(sys), "sys.user_id");
        assertNotNull(resolved);
        assertEquals("user_id", resolved.getName());
        assertEquals("string", resolved.getType());
    }

    @Test
    void validateRefTypeMatch_pluginIntegerRefNestedString_shouldAddError() {
        WorkflowFieldVO userId = new WorkflowFieldVO();
        userId.setName("user_id");
        userId.setType("string");

        WorkflowFieldVO sys = new WorkflowFieldVO();
        sys.setName("sys");
        sys.setType("object");
        sys.setSchema(List.of(userId));

        WorkflowNodeVO startInfo = new WorkflowNodeVO();
        startInfo.setId("node_start");
        startInfo.setType("Start");
        startInfo.setOutputs(List.of(sys));

        WorkflowFieldVO pluginInput = new WorkflowFieldVO();
        pluginInput.setName("count");
        pluginInput.setType("integer");

        WorkflowNodeVO pluginInfo = new WorkflowNodeVO();
        pluginInfo.setId("node_plugin");
        pluginInfo.setType("Plugin");
        pluginInfo.setInputs(List.of(pluginInput));

        WorkflowValidationService.Node startNode = new WorkflowValidationService.Node(startInfo);
        WorkflowValidationService.Node pluginNode = new WorkflowValidationService.Node(pluginInfo);

        Map<String, WorkflowValidationService.Node> nodeMap = new HashMap<>();
        nodeMap.put("node_start", startNode);
        nodeMap.put("node_plugin", pluginNode);

        Map<String, String> refMap = new HashMap<>();
        refMap.put("ref_node_id", "node_start");
        refMap.put("ref_var_name", "sys.user_id");
        refMap.put("source", "system");

        java.util.Set<WorkflowValidationVOErrors> errors = new java.util.HashSet<>();
        ReflectionTestUtils.invokeMethod(service, "validateRefTypeMatch", nodeMap, refMap, pluginNode, pluginInput,
            errors);
        assertFalse(errors.isEmpty(), "插件 integer 引用 sys.user_id(string) 应报类型不一致");
    }

    @Test
    void validateRefTypeMatch_pluginIntegerRefNestedObject_shouldAddError() {
        WorkflowFieldVO nested = new WorkflowFieldVO();
        nested.setName("sub");
        nested.setType("object");
        nested.setSchema(List.of());

        WorkflowFieldVO sys = new WorkflowFieldVO();
        sys.setName("sys");
        sys.setType("object");
        sys.setSchema(List.of(nested));

        WorkflowNodeVO startInfo = new WorkflowNodeVO();
        startInfo.setId("node_start");
        startInfo.setType("Start");
        startInfo.setOutputs(List.of(sys));

        WorkflowFieldVO pluginInput = new WorkflowFieldVO();
        pluginInput.setName("count");
        pluginInput.setType("integer");

        WorkflowNodeVO pluginInfo = new WorkflowNodeVO();
        pluginInfo.setId("node_plugin");
        pluginInfo.setType("Plugin");
        pluginInfo.setInputs(List.of(pluginInput));

        WorkflowValidationService.Node startNode = new WorkflowValidationService.Node(startInfo);
        WorkflowValidationService.Node pluginNode = new WorkflowValidationService.Node(pluginInfo);

        Map<String, WorkflowValidationService.Node> nodeMap = new HashMap<>();
        nodeMap.put("node_start", startNode);
        nodeMap.put("node_plugin", pluginNode);

        Map<String, String> refMap = new HashMap<>();
        refMap.put("ref_node_id", "node_start");
        refMap.put("ref_var_name", "sys.sub");
        refMap.put("source", "system");

        java.util.Set<WorkflowValidationVOErrors> errors = new java.util.HashSet<>();
        ReflectionTestUtils.invokeMethod(service, "validateRefTypeMatch", nodeMap, refMap, pluginNode, pluginInput,
            errors);
        assertFalse(errors.isEmpty(), "插件 integer 引用嵌套 object sys.sub 应报类型不一致");
    }

    // ===== issue-1729 回归：AGENT 节点引用广场插件的工具存在性校验链 =====
    // 广场选择插件后写入 configs.plugins 的形态为 {"id": pluginId, "tool_id": toolId}（无 #），
    // AGENT 分支不做预拼接，原始配置须直达 IrAdapterService.getPluginToolEntity
    // （id 归一化兜底在 IrAdapter 侧，契约见 IrAdapterServiceTest）。

    @Test
    void validateNodeExtraConfig_agentNode_dispatchesToAgentToolValidation() {
        // AGENT 分支须派发到 validateAgentTools（校验链入口接线）
        Map<String, Object> pluginConfig = new HashMap<>();
        pluginConfig.put("id", "plaza-plugin-1#tool-9");
        when(irAdapterService.getPluginToolEntity(any(), any())).thenReturn(new ToolEntity());

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        // validateToolExist 取 RequestContextUtils.getRequestProjectId()，单测无请求上下文须打桩
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestProjectId).thenReturn("proj-1");
            ReflectionTestUtils.invokeMethod(service, "validateNodeExtraConfig", NodeType.AGENT,
                agentNodeWithPlugins(pluginConfig), errors);
        }

        assertTrue(errors.isEmpty(), "工具存在时不应产生校验错误");
        verify(irAdapterService).getPluginToolEntity(any(), eq(pluginConfig));
    }

    @Test
    void validateAgentTools_plazaStylePluginConfig_passesRawConfigToIrAdapter() {
        // 广场形态配置（id 无 #）原样传给 IrAdapter，归一化不在校验层做
        Map<String, Object> pluginConfig = new HashMap<>();
        pluginConfig.put("id", "plaza-plugin-1");
        pluginConfig.put("tool_id", "tool-9");
        when(irAdapterService.getPluginToolEntity(any(), any())).thenReturn(new ToolEntity());

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestProjectId).thenReturn("proj-1");
            ReflectionTestUtils.invokeMethod(service, "validateAgentTools", agentNodeWithPlugins(pluginConfig), errors);
        }

        assertTrue(errors.isEmpty(), "工具存在时不应产生校验错误");
        verify(irAdapterService).getPluginToolEntity(any(), eq(pluginConfig));
    }

    @Test
    void validateAgentTools_toolNotExist_recordsError() {
        // 工具不存在（TOOL_NOT_EXIST）须转为节点校验错误而非抛出
        Map<String, Object> pluginConfig = new HashMap<>();
        pluginConfig.put("id", "plaza-plugin-1");
        pluginConfig.put("tool_id", "tool-9");
        when(irAdapterService.getPluginToolEntity(any(), any()))
            .thenThrow(new AgentStudioException(StudioError.TOOL_NOT_EXIST));

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        try (MockedStatic<RequestContextUtils> ctx = mockStatic(RequestContextUtils.class)) {
            ctx.when(RequestContextUtils::getRequestProjectId).thenReturn("proj-1");
            ReflectionTestUtils.invokeMethod(service, "validateAgentTools", agentNodeWithPlugins(pluginConfig), errors);
        }

        assertEquals(1, errors.size(), "工具不存在须产生一条校验错误");
        assertEquals("node_agent", errors.get(0).getId());
    }

    @Test
    void validateAgentTools_missingPluginId_recordsError() {
        // 插件配置缺 id 须报错，且不触发工具查询
        Map<String, Object> pluginConfig = new HashMap<>();
        pluginConfig.put("tool_id", "tool-9");

        List<WorkflowValidationVOErrors> errors = new java.util.ArrayList<>();
        ReflectionTestUtils.invokeMethod(service, "validateAgentTools", agentNodeWithPlugins(pluginConfig), errors);

        assertEquals(1, errors.size(), "缺插件 id 须报错");
        verify(irAdapterService, never()).getPluginToolEntity(any(), any());
    }

    /** 构造带 plugins 配置的 AGENT 节点（广场形态：{"id": pluginId, "tool_id": toolId}）。 */
    private WorkflowValidationService.Node agentNodeWithPlugins(Map<String, Object> pluginConfig) {
        WorkflowNodeVO nodeInfo = new WorkflowNodeVO();
        nodeInfo.setId("node_agent");
        nodeInfo.setType("Agent");
        Map<String, Object> configs = new HashMap<>();
        configs.put("plugins", List.of(pluginConfig));
        nodeInfo.setConfigs(configs);
        return new WorkflowValidationService.Node(nodeInfo);
    }

    // ===== 插件 / MCP 精准放宽回归测试（#1839 + 数值拓宽 + 联合类型）=====

    @Test
    void validate_pluginStringInputRefObjectAndInteger_shouldPass() {
        WorkflowFieldVO objOutput = buildField("object", List.of(buildSubField("b", "string")));
        objOutput.setName("payload");
        WorkflowFieldVO intOutput = buildField("integer", null);
        intOutput.setName("count");

        WorkflowNodeVO startNode = buildStartNode(List.of(objOutput, intOutput));
        WorkflowNodeVO pluginNode = buildMiddleNode("node_plugin", "Plugin",
            List.of(
                buildRefInput("text_from_obj", "string", "node_start", "payload"),
                buildRefInput("text_from_int", "string", "node_start", "count")));

        WorkflowValidationVO result = runValidate(startNode, pluginNode);
        assertTrue(result.isSuccess(), "插件 string 入参引用上游 object/integer 时应校验通过");
        assertTrue(result.getErrors().isEmpty(), "不应产生类型不一致错误: " + result.getErrors());
    }

    @Test
    void validate_mcpStringInputRefObject_shouldPass() {
        WorkflowFieldVO objOutput = buildField("object", List.of(buildSubField("b", "string")));
        objOutput.setName("payload");

        WorkflowNodeVO startNode = buildStartNode(List.of(objOutput));
        WorkflowNodeVO mcpNode = buildMiddleNode("node_mcp", "Mcp",
            List.of(buildRefInput("text_from_obj", "string", "node_start", "payload")));

        WorkflowValidationVO result = runValidate(startNode, mcpNode);
        assertTrue(result.isSuccess(), "MCP string 入参引用上游 object 时应校验通过");
        assertTrue(result.getErrors().isEmpty(), "不应产生类型不一致错误: " + result.getErrors());
    }

    @Test
    void validate_pluginNumberInputRefInteger_shouldPass() {
        WorkflowFieldVO intOutput = buildField("integer", null);
        intOutput.setName("count");
        WorkflowFieldVO intArrOutput = buildField("array", Map.of("type", "integer"));
        intArrOutput.setName("counts");
        WorkflowFieldVO objOutput = buildField("object", List.of());
        objOutput.setName("payload");

        WorkflowNodeVO startNode = buildStartNode(List.of(intOutput, intArrOutput, objOutput));

        WorkflowNodeVO passPlugin = buildMiddleNode("node_plugin", "Plugin",
            List.of(
                buildRefInput("num_in", "number", "node_start", "count"),
                buildRefInput("arr_in", "array<number>", "node_start", "counts")));
        WorkflowValidationVO passResult = runValidate(startNode, passPlugin);
        assertTrue(passResult.isSuccess(), "number <- integer 与 array<number> <- array<integer> 应放行");
        assertTrue(passResult.getErrors().isEmpty());

        WorkflowNodeVO failPlugin = buildMiddleNode("node_plugin", "Plugin",
            List.of(buildRefInput("num_in", "number", "node_start", "payload")));
        WorkflowValidationVO failResult = runValidate(startNode, failPlugin);
        assertFalse(failResult.isSuccess(), "number 引用 object 应被拦截");
        assertFalse(failResult.getErrors().isEmpty());
    }

    @Test
    void validate_mcpUnionTypeInput_shouldMatchAnyMember() {
        WorkflowFieldVO objOutput = buildField("object", List.of());
        objOutput.setName("payload");
        WorkflowFieldVO strOutput = buildField("string", null);
        strOutput.setName("text");

        WorkflowNodeVO startNode = buildStartNode(List.of(objOutput, strOutput));

        WorkflowNodeVO passMcp = buildMiddleNode("node_mcp", "Mcp",
            List.of(
                buildRefInput("obj_opt", "object | null", "node_start", "payload"),
                buildRefInput("union_str_obj", "string | object", "node_start", "payload")));
        WorkflowValidationVO passResult = runValidate(startNode, passMcp);
        assertTrue(passResult.isSuccess(), "object | null 与 string | object 引用 object 应放行");
        assertTrue(passResult.getErrors().isEmpty());

        WorkflowNodeVO failObjNullMcp = buildMiddleNode("node_mcp", "Mcp",
            List.of(buildRefInput("obj_opt", "object | null", "node_start", "text")));
        WorkflowValidationVO failObjNullResult = runValidate(startNode, failObjNullMcp);
        assertFalse(failObjNullResult.isSuccess(), "object | null 引用 string 应被拦截");

        WorkflowNodeVO failIntNullMcp = buildMiddleNode("node_mcp", "Mcp",
            List.of(buildRefInput("int_opt", "integer | null", "node_start", "text")));
        WorkflowValidationVO failIntNullResult = runValidate(startNode, failIntNullMcp);
        assertFalse(failIntNullResult.isSuccess(), "integer | null 引用 string 应被拦截");
    }

    @Test
    void validate_pluginObjectInputRefString_shouldReject() {
        WorkflowFieldVO strOutput = buildField("string", null);
        strOutput.setName("text");

        WorkflowNodeVO startNode = buildStartNode(List.of(strOutput));
        WorkflowNodeVO pluginNode = buildMiddleNode("node_plugin", "Plugin",
            List.of(buildRefInput("obj_in", "object", "node_start", "text")));

        WorkflowValidationVO result = runValidate(startNode, pluginNode);
        assertFalse(result.isSuccess(), "Plugin object 入参引用 string 应继续拦截");
        assertFalse(result.getErrors().isEmpty());
    }

    @Test
    void validate_pluginUntypedArrayInputRefTypedArray_shouldPass() {
        WorkflowFieldVO objArrOutput = buildField("array", Map.of("type", "object"));
        objArrOutput.setName("items");
        WorkflowFieldVO strArrOutput = buildField("array", Map.of("type", "string"));
        strArrOutput.setName("texts");
        WorkflowFieldVO strOutput = buildField("string", null);
        strOutput.setName("query");

        WorkflowNodeVO startNode = buildStartNode(List.of(objArrOutput, strArrOutput, strOutput));

        WorkflowNodeVO passPlugin = buildMiddleNode("node_plugin", "Plugin",
            List.of(
                buildRefInput("arr_obj_in", "array", "node_start", "items"),
                buildRefInput("arr_str_in", "array", "node_start", "texts")));
        WorkflowValidationVO passResult = runValidate(startNode, passPlugin);
        assertTrue(passResult.isSuccess(), "裸 array 入参引用 array<object>/array<string> 应放行");
        assertTrue(passResult.getErrors().isEmpty());

        WorkflowNodeVO failPlugin = buildMiddleNode("node_plugin", "Plugin",
            List.of(buildRefInput("arr_in", "array", "node_start", "query")));
        WorkflowValidationVO failResult = runValidate(startNode, failPlugin);
        assertFalse(failResult.isSuccess(), "裸 array 入参引用 string 应被拦截");
        assertFalse(failResult.getErrors().isEmpty());
    }

    private WorkflowNodeVO buildStartNode(List<WorkflowFieldVO> outputs) {
        WorkflowNodeVO startNode = new WorkflowNodeVO();
        startNode.setId("node_start");
        startNode.setType("Start");
        startNode.setOutputs(outputs);
        return startNode;
    }

    private WorkflowNodeVO buildMiddleNode(String id, String type, List<WorkflowFieldVO> inputs) {
        Map<String, Object> configs = new HashMap<>();
        configs.put("id", id + "_cfg");
        configs.put("tool_id", id + "_tool");

        WorkflowNodeVO node = new WorkflowNodeVO();
        node.setId(id);
        node.setType(type);
        node.setConfigs(configs);
        node.setInputs(inputs);
        return node;
    }

    private WorkflowFieldVO buildRefInput(String name, String declaredType, String refNodeId, String refVarName) {
        Map<String, String> refMap = new HashMap<>();
        refMap.put("ref_node_id", refNodeId);
        refMap.put("ref_var_name", refVarName);
        refMap.put("source", "user");

        WorkflowFieldVOValue value = new WorkflowFieldVOValue();
        value.setType(WorkflowFieldVOValue.TypeEnum.REF);
        value.setContent(refMap);

        WorkflowFieldVO field = new WorkflowFieldVO();
        field.setName(name);
        field.setType(declaredType);
        field.setValue(value);
        return field;
    }

    private WorkflowValidationVO runValidate(WorkflowNodeVO startNode, WorkflowNodeVO middleNode) {
        WorkflowNodeVO endNode = new WorkflowNodeVO();
        endNode.setId("node_end");
        endNode.setType("End");
        endNode.setConfigs(new HashMap<>());

        WorkflowEdgeVO e1 = new WorkflowEdgeVO().setSource(startNode.getId()).setTarget(middleNode.getId());
        WorkflowEdgeVO e2 = new WorkflowEdgeVO().setSource(middleNode.getId()).setTarget(endNode.getId());

        WorkflowVO workflow = new WorkflowVO();
        workflow.setId("wf_1");
        workflow.setName("test_wf");
        workflow.setNodes(List.of(startNode, middleNode, endNode));
        workflow.setEdges(List.of(e1, e2));

        ModelServiceManager modelServiceManager = mock(ModelServiceManager.class);
        when(modelServiceManager.queryAllAvailableServiceIds(anyString(), anyString())).thenReturn(Set.of());

        IPluginBase pluginDomain = mock(IPluginBase.class);
        when(pluginDomain.validateAuth(anyString(), anyString(), anyMap())).thenReturn(true);

        IrAdapterService irAdapterService = mock(IrAdapterService.class);
        when(irAdapterService.addEdgeExceptionBranch(any(), anyMap())).thenReturn(workflow.getEdges());
        when(irAdapterService.addNodeExceptionBranch(any(), anyMap())).thenReturn(workflow.getNodes());
        when(irAdapterService.addParallelTag(anyList(), anyList(), anySet())).thenReturn(List.of());

        ReflectionTestUtils.setField(service, "maxNodeNum", 100);
        ReflectionTestUtils.setField(service, "workflowSchema",
            "{\"Start\":[],\"Plugin\":[],\"Mcp\":[],\"End\":[]}");
        ReflectionTestUtils.setField(service, "exceptionNodeTypes", List.of());
        ReflectionTestUtils.setField(service, "interactiveNodeTypes", List.of());
        ReflectionTestUtils.setField(service, "modelServiceManager", modelServiceManager);
        ReflectionTestUtils.setField(service, "pluginDomain", pluginDomain);
        ReflectionTestUtils.setField(service, "irAdapterService", irAdapterService);

        RequestContextUtils.setRequestAuthTokenAndProjectId("test-token", "proj_1");
        try {
            return service.validate("proj_1", "ws_1", workflow);
        } finally {
            RequestContextUtils.remove();
        }
    }
}

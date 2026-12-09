/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.prompt.engineering.entity.v2;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Regression tests for the optional feedback insertion position.
 *
 * <p>An omitted or explicit-null {@code insert_pos_index} must stay {@code null} on the wire so the
 * builder routes the request to whole-prompt feedback refinement. An explicit {@code 0} keeps its
 * "insert at the beginning" semantics.</p>
 */
class PromptFeedbackRequestSerializationTest {

    private ObjectMapper objectMapper;

    @BeforeEach
    void setUp() {
        objectMapper = new ObjectMapper();
    }

    @Test
    void omittedPositionStaysNullWhenSerialized() throws Exception {
        PromptFeedbackRequest request = new PromptFeedbackRequest();
        request.setPrompt("prompt");
        request.setFeedback("feedback");

        JsonNode json = objectMapper.valueToTree(request);

        assertTrue(json.has("insert_pos_index"));
        assertTrue(json.get("insert_pos_index").isNull());
    }

    @Test
    void explicitNullPositionStaysNullWhenSerialized() throws Exception {
        PromptFeedbackRequest request = new PromptFeedbackRequest();
        request.setInsert_pos_index(null);

        JsonNode json = objectMapper.valueToTree(request);

        assertTrue(json.get("insert_pos_index").isNull());
    }

    @Test
    void explicitZeroPositionKeepsInsertionSemantics() throws Exception {
        PromptFeedbackRequest request = new PromptFeedbackRequest();
        request.setInsert_pos_index(0);

        JsonNode json = objectMapper.valueToTree(request);

        assertFalse(json.get("insert_pos_index").isNull());
        assertEquals(0, json.get("insert_pos_index").asInt());
    }

    @Test
    void deserializingWithoutPositionYieldsNull() throws Exception {
        String json = "{\"prompt\":\"prompt\",\"feedback\":\"feedback\"}";

        PromptFeedbackRequest request = objectMapper.readValue(json, PromptFeedbackRequest.class);

        assertNull(request.getInsert_pos_index());
    }

    @Test
    void deserializingExplicitNullYieldsNullAndZeroYieldsZero() throws Exception {
        PromptFeedbackRequest nullRequest = objectMapper.readValue(
            "{\"insert_pos_index\":null}", PromptFeedbackRequest.class);
        PromptFeedbackRequest zeroRequest = objectMapper.readValue(
            "{\"insert_pos_index\":0}", PromptFeedbackRequest.class);

        assertNull(nullRequest.getInsert_pos_index());
        assertEquals(Integer.valueOf(0), zeroRequest.getInsert_pos_index());
    }
}

/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.dto;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

/**
 * ListResourceRelationsQo 等值性单测：crossSpaceOnly 必须参与 equals/hashCode/toString，
 * 两个仅 crossSpaceOnly 不同的请求对象不得被判等。
 */
class ListResourceRelationsQoTest {

    private ListResourceRelationsQo baseQo() {
        ListResourceRelationsQo qo = new ListResourceRelationsQo();
        qo.setResourceType("tool");
        qo.setWorkspaceId("w1");
        return qo;
    }

    @Test
    void testEqualsAndHashCode_CrossSpaceOnlyDifferentiates() {
        ListResourceRelationsQo base = baseQo();
        ListResourceRelationsQo same = baseQo();
        ListResourceRelationsQo crossSpace = baseQo();
        crossSpace.setCrossSpaceOnly(true);

        assertEquals(base, same);
        assertEquals(base.hashCode(), same.hashCode());
        assertNotEquals(base, crossSpace);
        assertNotEquals(base.hashCode(), crossSpace.hashCode());
    }

    @Test
    void testToString_ContainsCrossSpaceOnly() {
        ListResourceRelationsQo qo = baseQo();
        qo.setCrossSpaceOnly(true);
        assertTrue(qo.toString().contains("crossSpaceOnly: true"));
    }
}

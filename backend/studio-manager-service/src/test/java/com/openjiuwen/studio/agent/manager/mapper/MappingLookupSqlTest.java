/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.mapper;

import org.apache.ibatis.builder.xml.XMLMapperBuilder;
import org.apache.ibatis.mapping.MappedStatement;
import org.apache.ibatis.session.Configuration;
import org.junit.jupiter.api.Test;

import java.io.InputStream;
import java.util.Collections;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class MappingLookupSqlTest {
    @Test
    void rendersEmptyAndPopulatedAppIdLists() throws Exception {
        Configuration configuration = new Configuration();
        String resource = "mapper/MappingMapper.xml";
        try (InputStream input = getClass().getClassLoader().getResourceAsStream(resource)) {
            new XMLMapperBuilder(input, configuration, resource, configuration.getSqlFragments()).parse();
        }
        MappedStatement statement = configuration.getMappedStatement(MappingMapper.class.getName()
            + ".selectAppIdsWithMappings");
        String prefix = "select distinct app_id from t_mapping where ";
        assertEquals(prefix + "1 = 0", sql(statement, null));
        assertEquals(prefix + "1 = 0", sql(statement, List.of()));
        assertEquals(prefix + "app_id in(?,?)", sql(statement, List.of("a", "b")));
    }

    private String sql(MappedStatement statement, List<String> ids) {
        return statement.getBoundSql(Collections.singletonMap("appIds", ids)).getSql().trim()
            .replaceAll("\\s+", " ").replaceAll(" *([(),]) *", "$1");
    }
}

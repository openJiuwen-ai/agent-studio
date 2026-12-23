/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.openjiuwen.studio.agent.manager.constant.Constants;
import com.openjiuwen.studio.agent.manager.dto.ContextCompressionConfig;
import com.openjiuwen.studio.agent.manager.entity.Agent;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.utils.BaseTest;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.test.context.jdbc.Sql;
import org.springframework.transaction.annotation.Transactional;

/**
 * t_agent 上下文压缩配置列（Issue #1475）持久化回归测试。
 *
 * <p>回归背景：AgentMapper.xml 的 insert/updateByPrimaryKeySelective/Base_Column_List
 * 为显式列清单，新增列漏配会导致前端开关保存后落库丢失（重进页面状态复位）。
 */
@Transactional
public class AgentMapperTest extends BaseTest {
    @Autowired
    private AgentMapper agentMapper;

    @Sql(scripts = {"classpath:sql/agent_setup_db.sql"}, executionPhase = Sql.ExecutionPhase.BEFORE_TEST_METHOD)
    @Test
    void testContextCompressionUpdateAndSelectRoundTrip() {
        // updateByPrimaryKeySelective 写入压缩配置（前端"开启压缩"的落库路径）
        Agent update = new Agent();
        update.setAgentId(Constants.TEST_AGENT_ID);
        update.setProjectId(Constants.TEST_PROJECT_ID);
        update.setModel("test-model");
        ContextCompressionConfig compression = new ContextCompressionConfig();
        compression.setEnable(true);
        compression.setTokensThreshold(5000);
        compression.setMessagesToKeep(10);
        compression.setCompressionTargetTokens(900);
        update.setContextCompression(compression);
        assertEquals(1, agentMapper.updateByPrimaryKeySelective(update));

        // selectByPrimaryKey 读回（详情接口路径），验证列已持久化且可反序列化
        Agent loaded = agentMapper.selectByPrimaryKey(Constants.TEST_PROJECT_ID, Constants.TEST_AGENT_ID);
        assertNotNull(loaded);
        assertNotNull(loaded.getContextCompression(), "压缩配置应已落库（update 列清单回归）");
        assertEquals(Boolean.TRUE, loaded.getContextCompression().getEnable());
        assertEquals(5000, loaded.getContextCompression().getTokensThreshold());
        assertEquals(10, loaded.getContextCompression().getMessagesToKeep());
        assertEquals(900, loaded.getContextCompression().getCompressionTargetTokens());

        // 关闭压缩后回读
        Agent disable = new Agent();
        disable.setAgentId(Constants.TEST_AGENT_ID);
        disable.setProjectId(Constants.TEST_PROJECT_ID);
        disable.setModel("test-model");
        ContextCompressionConfig off = new ContextCompressionConfig();
        off.setEnable(false);
        disable.setContextCompression(off);
        assertEquals(1, agentMapper.updateByPrimaryKeySelective(disable));
        Agent reloaded = agentMapper.selectByPrimaryKey(Constants.TEST_PROJECT_ID, Constants.TEST_AGENT_ID);
        assertNotNull(reloaded.getContextCompression());
        assertEquals(Boolean.FALSE, reloaded.getContextCompression().getEnable());
    }

    @Sql(scripts = {"classpath:sql/agent_setup_db.sql"}, executionPhase = Sql.ExecutionPhase.BEFORE_TEST_METHOD)
    @Test
    void testContextCompressionInsertRoundTrip() {
        // insert 写入压缩配置（新建 Agent 携带压缩配置的落库路径）
        Agent agent = new Agent();
        agent.setAgentId("agent_compression_insert_test");
        agent.setProjectId(Constants.TEST_PROJECT_ID);
        agent.setWorkspaceId("default");
        agent.setName("compression-insert-test");
        agent.setStatus("draft");
        agent.setCreator("test_creator");
        agent.setCreatorId("test_creator_id");
        ContextCompressionConfig compression = new ContextCompressionConfig();
        compression.setEnable(true);
        compression.setTokensThreshold(8000);
        agent.setContextCompression(compression);
        assertEquals(1, agentMapper.insert(agent));

        Agent loaded = agentMapper.selectByPrimaryKey(Constants.TEST_PROJECT_ID, "agent_compression_insert_test");
        assertNotNull(loaded);
        assertNotNull(loaded.getContextCompression(), "压缩配置应随 insert 落库（insert 列清单回归）");
        assertEquals(Boolean.TRUE, loaded.getContextCompression().getEnable());
        assertEquals(8000, loaded.getContextCompression().getTokensThreshold());
    }

    @Sql(scripts = {"classpath:sql/agent_setup_db.sql"}, executionPhase = Sql.ExecutionPhase.BEFORE_TEST_METHOD)
    @Test
    void testContextCompressionNullSafeWhenNotConfigured() {
        // 老数据无压缩配置：读回 null，不报错
        Agent loaded = agentMapper.selectByPrimaryKey(Constants.TEST_PROJECT_ID, Constants.TEST_AGENT_ID);
        assertNotNull(loaded);
        assertNull(loaded.getContextCompression());
    }
}

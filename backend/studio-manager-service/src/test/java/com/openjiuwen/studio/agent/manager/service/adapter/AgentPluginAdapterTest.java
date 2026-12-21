/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.adapter;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.common.exception.AgentStudioException;
import com.openjiuwen.studio.agent.manager.entity.ReleaseVersion;
import com.openjiuwen.studio.agent.manager.entity.plugin.PluginEntity;
import com.openjiuwen.studio.agent.manager.mapper.AgentMapper;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.mapper.plugin.PluginMapper;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;
import com.openjiuwen.studio.agent.manager.service.plugin.IPluginBase;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

/**
 * AgentPluginAdapter.getToolVersion 的广场锚定口径单测（#1735 复审）：
 * 已上架插件锚定优先于传入版本、锚定悬空 fail-closed、未传版本取锚定。
 */
class AgentPluginAdapterTest {

    private PluginMapper pluginMapper;
    private ReleaseVersionMapper releaseVersionMapper;
    private IPluginBase pluginBase;
    private AgentPluginAdapter adapter;

    @BeforeEach
    void setUp() {
        pluginMapper = mock(PluginMapper.class);
        releaseVersionMapper = mock(ReleaseVersionMapper.class);
        pluginBase = mock(IPluginBase.class);
        adapter = new AgentPluginAdapter();
        ReflectionTestUtils.setField(adapter, "pluginMapper", pluginMapper);
        ReflectionTestUtils.setField(adapter, "releaseVersionMapper", releaseVersionMapper);
        ReflectionTestUtils.setField(adapter, "pluginBaseImpl", pluginBase);
        ReflectionTestUtils.setField(adapter, "agentMapper", mock(AgentMapper.class));
        ReflectionTestUtils.setField(adapter, "obsService", mock(MgObsService.class));
    }

    private PluginEntity plazaPlugin() {
        PluginEntity plugin = new PluginEntity();
        plugin.setPluginId("plugin-1");
        plugin.setPlatformPublished(1);
        plugin.setPublished(1);
        plugin.setPlazaVersionId("anchor-id");
        return plugin;
    }

    @Test
    void testGetToolVersion_PlazaPublished_OverridesPassedVersion() {
        // 已上架插件：传入版本（即使是当前最新发布版）被锚定版本覆盖，
        // 保证保存/导入路径与运行时锚定口径一致。
        when(pluginMapper.selectByPrimaryKey("plugin-1", null)).thenReturn(plazaPlugin());
        when(releaseVersionMapper.selectByAppIdAndVersionId("plugin-1", "anchor-id"))
            .thenReturn(new ReleaseVersion());

        assertEquals("anchor-id", adapter.getToolVersion("plugin-1", "latest-id"));
    }

    @Test
    void testGetToolVersion_PlazaAnchorDangling_Throws() {
        // 已上架但锚定版本已不存在：fail-closed 上抛，不持久化悬空引用。
        when(pluginMapper.selectByPrimaryKey("plugin-1", null)).thenReturn(plazaPlugin());
        when(releaseVersionMapper.selectByAppIdAndVersionId("plugin-1", "anchor-id")).thenReturn(null);

        assertThrows(AgentStudioException.class, () -> adapter.getToolVersion("plugin-1", "latest-id"));
    }

    @Test
    void testGetToolVersion_PlazaPublished_NoVersionPassed_ReturnsAnchor() {
        when(pluginMapper.selectByPrimaryKey("plugin-1", null)).thenReturn(plazaPlugin());
        when(releaseVersionMapper.selectByAppIdAndVersionId("plugin-1", "anchor-id"))
            .thenReturn(new ReleaseVersion());

        assertEquals("anchor-id", adapter.getToolVersion("plugin-1", null));
    }

    @Test
    void testGetToolVersion_NotPlazaPublished_PassthroughAndFallback() {
        // 未上架插件：传入版本原样返回；未传版本回退最新发布版。
        PluginEntity plugin = new PluginEntity();
        plugin.setPluginId("plugin-2");
        plugin.setPlatformPublished(0);
        plugin.setPublished(1);
        when(pluginMapper.selectByPrimaryKey("plugin-2", null)).thenReturn(plugin);
        when(pluginBase.getLastVersion("plugin-2")).thenReturn("last-id");

        assertEquals("v9-id", adapter.getToolVersion("plugin-2", "v9-id"));
        assertEquals("last-id", adapter.getToolVersion("plugin-2", null));
    }
}

/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.plugin;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import com.openjiuwen.studio.agent.common.dto.auth.AuthInfo;
import com.openjiuwen.studio.agent.common.dto.auth.AuthKeyInfo;
import com.openjiuwen.studio.agent.manager.dto.RequestInfo;
import com.openjiuwen.studio.agent.manager.entity.ReleaseVersion;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;
import com.openjiuwen.studio.agent.manager.mapper.ReleaseVersionMapper;
import com.openjiuwen.studio.agent.manager.obs.MgObsService;
import com.openjiuwen.studio.agent.manager.service.plugin.impl.PluginBaseImpl;

import org.junit.jupiter.api.Test;
import org.springframework.test.util.ReflectionTestUtils;

import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Supplier;

class ImportPluginLookupCacheTest {
    @Test
    void returnsIndependentSnapshotsForTheSameLookup() {
        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            ToolEntity first = ImportPluginLookupCache.lookup("project", "space", "plugin", "tool", () -> {
                ToolEntity tool = tool("tool");
                tool.setCreatedOn(new Date(1234));
                tool.setRequestInfo(new RequestInfo().setHeaders(new HashMap<>(Map.of("X-Name", "original"))));
                return tool;
            });
            first.getRequestInfo().getHeaders().put("X-Name", "changed");
            first.getCreatedOn().setTime(0);
            ToolEntity second = ImportPluginLookupCache.lookup("project", "space", "plugin", "tool", this::unexpected);
            assertEquals("original", second.getRequestInfo().getHeaders().get("X-Name"));
            assertEquals(1234L, second.getCreatedOn().getTime());
            second.getRequestInfo().getHeaders().clear();
            ToolEntity third = ImportPluginLookupCache.lookup("project", "space", "plugin", "tool", this::unexpected);
            assertEquals("original", third.getRequestInfo().getHeaders().get("X-Name"));
        }
    }

    @Test
    void isolatesAuthKeysOnTheFirstReadAndOnCacheHits() {
        ToolEntity loaded = tool("tool");
        AuthKeyInfo key = new AuthKeyInfo().setAuthKey("original");
        loaded.setAuthInfo(new AuthInfo().setAuthKeys(List.of(key)));
        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            ToolEntity first = ImportPluginLookupCache.lookupVersion("plugin", "tool", "v1", () -> loaded);
            first.getAuthInfo().getAuthKeys().get(0).setAuthKey("changed");
            assertEquals("original", key.getAuthKey());
            ToolEntity second = ImportPluginLookupCache.lookupVersion("plugin", "tool", "v1", this::unexpected);
            assertEquals("original", second.getAuthInfo().getAuthKeys().get(0).getAuthKey());
        }
    }

    @Test
    void keysIncludeTheProjectWorkspaceAndTool() {
        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            ImportPluginLookupCache.lookup("project", null, "plugin", "tool", () -> tool("default"));
            ImportPluginLookupCache.lookup("project", "space", "plugin", "tool", () -> tool("space"));
            ImportPluginLookupCache.lookup("project", "space", "plugin", "other-tool", () -> tool("other-tool"));
            ImportPluginLookupCache.lookup("other", "space", "plugin", "tool", () -> tool("other-project"));

            assertEquals("default", ImportPluginLookupCache.lookup("project", null, "plugin", "tool",
                this::unexpected).getToolId());
            assertEquals("space", ImportPluginLookupCache.lookup("project", "space", "plugin", "tool",
                this::unexpected).getToolId());
            assertEquals("other-tool", ImportPluginLookupCache.lookup("project", "space", "plugin", "other-tool",
                this::unexpected).getToolId());
            assertEquals("other-project", ImportPluginLookupCache.lookup("other", "space", "plugin", "tool",
                this::unexpected).getToolId());
        }
    }

    @Test
    void invalidatesAllKeysOfAChangedPluginAndClearsTheScope() {
        AtomicInteger calls = new AtomicInteger();
        Supplier<ToolEntity> load = () -> tool(String.valueOf(calls.incrementAndGet()));
        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            ImportPluginLookupCache.lookup(null, null, "plugin", "0", load);
            ImportPluginLookupCache.lookup(null, null, "plugin", "1", load);
            ImportPluginLookupCache.lookup(null, null, "other", "0", load);
            ImportPluginLookupCache.invalidate("plugin#0");
            assertEquals("4", ImportPluginLookupCache.lookup(null, null, "plugin", "0", load).getToolId());
            assertEquals("5", ImportPluginLookupCache.lookup(null, null, "plugin", "1", load).getToolId());
            assertEquals("3", ImportPluginLookupCache.lookup(null, null, "other", "0", this::unexpected).getToolId());
        }
        assertEquals("6", ImportPluginLookupCache.lookup(null, null, "plugin", "0", load).getToolId());
    }

    @Test
    void doesNotCacheMissingOrFailedLookups() {
        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            assertNull(ImportPluginLookupCache.lookup(null, null, "plugin", "0", () -> null));
            assertThrows(IllegalStateException.class, () -> ImportPluginLookupCache.lookup(null, null, "plugin", "0",
                () -> { throw new IllegalStateException("lookup failed"); }));
            assertEquals("recovered", ImportPluginLookupCache.lookup(null, null, "plugin", "0",
                () -> tool("recovered")).getToolId());
        }
    }

    @Test
    void publishedToolLookupReusesDatabaseAndStorageReadsUntilInvalidated() {
        ReleaseVersionMapper versions = mock(ReleaseVersionMapper.class);
        MgObsService storage = mock(MgObsService.class);
        PluginBaseImpl plugin = new PluginBaseImpl();
        ReflectionTestUtils.setField(plugin, "releaseVersionMapper", versions);
        ReflectionTestUtils.setField(plugin, "mgObsService", storage);
        ReleaseVersion firstVersion = new ReleaseVersion();
        firstVersion.setDslPath("plugin/v1");
        ReleaseVersion secondVersion = new ReleaseVersion();
        secondVersion.setDslPath("plugin/v2");
        when(versions.selectByAppIdAndVersionId("plugin", "v1")).thenReturn(firstVersion);
        when(versions.selectByAppIdAndVersionId("plugin", "v2")).thenReturn(secondVersion);
        when(storage.downloadObsFile("plugin/v1")).thenReturn("""
            {"tool_id":"plugin#0","input_schema":"{}","request_info":{"headers":{"X-Name":"original"}}}
            """);
        when(storage.downloadObsFile("plugin/v2")).thenReturn("""
            {"tool_id":"plugin#0","input_schema":"{ }"}
            """);

        try (ImportPluginLookupCache cache = ImportPluginLookupCache.open(true)) {
            ImportPluginLookupCache.lookup(null, null, "plugin", "0", () -> tool("current"));
            ToolEntity first = plugin.getToolEntityByVersion("plugin", "v1");
            first.getRequestInfo().getHeaders().clear();
            ToolEntity cached = plugin.getToolEntityByVersion("plugin#0", "v1");
            assertEquals("original", cached.getRequestInfo().getHeaders().get("X-Name"));
            assertEquals("{ }", plugin.getToolEntityByVersion("plugin#0", "v2").getInputSchema());
            assertEquals("{}", plugin.getToolEntityByVersion("plugin#0", "v1").getInputSchema());
            verify(versions).selectByAppIdAndVersionId("plugin", "v1");
            verify(storage).downloadObsFile("plugin/v1");

            ImportPluginLookupCache.invalidate("plugin#0");
            plugin.getToolEntityByVersion("plugin#0", "v1");
            plugin.getToolEntityByVersion("plugin#0", "v2");
            assertEquals("updated", ImportPluginLookupCache.lookup(null, null, "plugin", "0",
                () -> tool("updated")).getToolId());
        }
        verify(versions, times(2)).selectByAppIdAndVersionId("plugin", "v1");
        verify(versions, times(2)).selectByAppIdAndVersionId("plugin", "v2");
        verify(storage, times(2)).downloadObsFile("plugin/v1");
        verify(storage, times(2)).downloadObsFile("plugin/v2");
    }

    private ToolEntity unexpected() {
        throw new AssertionError("expected a cache hit");
    }

    private static ToolEntity tool(String toolId) {
        ToolEntity result = new ToolEntity();
        result.setToolId(toolId);
        return result;
    }
}

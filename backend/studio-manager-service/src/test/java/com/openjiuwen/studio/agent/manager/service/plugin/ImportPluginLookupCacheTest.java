/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.plugin;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import com.openjiuwen.studio.agent.manager.dto.RequestInfo;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;

import org.junit.jupiter.api.Test;

import java.util.Date;
import java.util.HashMap;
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

    private ToolEntity unexpected() {
        throw new AssertionError("expected a cache hit");
    }

    private static ToolEntity tool(String toolId) {
        ToolEntity result = new ToolEntity();
        result.setToolId(toolId);
        return result;
    }
}

/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service.plugin;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.openjiuwen.studio.agent.manager.entity.ToolEntity;

import lombok.extern.slf4j.Slf4j;

import java.util.HashMap;
import java.util.Map;
import java.util.Objects;
import java.util.function.Supplier;

/**
 * Reuses successful plugin lookups during a synchronous import.
 */
@Slf4j
public final class ImportPluginLookupCache implements AutoCloseable {
    private static final int MAX_ENTRIES = 512;

    private static final ObjectMapper SNAPSHOT_MAPPER = new ObjectMapper();

    private static final ThreadLocal<ImportPluginLookupCache> CURRENT = new ThreadLocal<>();

    private final ImportPluginLookupCache previous;

    private final Map<Key, JsonNode> tools = new HashMap<>();

    private long hits;

    private long loads;

    private ImportPluginLookupCache(ImportPluginLookupCache previous) {
        this.previous = previous;
    }

    public static ImportPluginLookupCache open(boolean enabled) {
        if (!enabled) {
            return null;
        }
        ImportPluginLookupCache scope = new ImportPluginLookupCache(CURRENT.get());
        CURRENT.set(scope);
        return scope;
    }

    public static ToolEntity lookup(String projectId, String workspaceId, String pluginId, String toolId,
        Supplier<ToolEntity> loader) {
        ImportPluginLookupCache scope = CURRENT.get();
        if (scope == null) {
            return loader.get();
        }
        return scope.get(new Key(projectId, workspaceId, pluginId, toolId), loader);
    }

    private ToolEntity get(Key key, Supplier<ToolEntity> loader) {
        JsonNode snapshot = tools.get(key);
        if (snapshot != null) {
            try {
                ToolEntity copy = SNAPSHOT_MAPPER.convertValue(snapshot, ToolEntity.class);
                hits++;
                return copy;
            } catch (IllegalArgumentException e) {
                tools.remove(key);
            }
        }
        loads++;
        ToolEntity tool = loader.get();
        if (tool != null && tools.size() < MAX_ENTRIES) {
            try {
                tools.put(key, SNAPSHOT_MAPPER.valueToTree(tool));
            } catch (IllegalArgumentException e) {
                log.debug("Plugin lookup result could not be cached");
            }
        }
        return tool;
    }

    public static void invalidate(String toolId) {
        ImportPluginLookupCache current = CURRENT.get();
        if (current == null || toolId == null) {
            return;
        }
        int separator = toolId.indexOf('#');
        String pluginId = separator < 0 ? toolId : toolId.substring(0, separator);
        for (ImportPluginLookupCache scope = current; scope != null; scope = scope.previous) {
            scope.tools.keySet().removeIf(key -> Objects.equals(key.pluginId(), pluginId));
        }
    }

    @Override
    public void close() {
        if (previous == null) {
            CURRENT.remove();
        } else {
            CURRENT.set(previous);
        }
        log.info("Import plugin lookup cache: hits={}, loads={}", hits, loads);
    }

    private record Key(String projectId, String workspaceId, String pluginId, String toolId) {
    }
}

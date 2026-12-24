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
import java.util.concurrent.TimeUnit;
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

    private final LookupStats currentTool = new LookupStats();

    private final LookupStats versionedTool = new LookupStats();

    private final ReadStats versionQueries = new ReadStats();

    private final ReadStats versionDownloads = new ReadStats();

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
        return scope.get(new Key(projectId, workspaceId, pluginId, toolId, null), scope.currentTool, loader);
    }

    public static ToolEntity lookupVersion(String pluginId, String toolId, String versionId,
        Supplier<ToolEntity> loader) {
        ImportPluginLookupCache scope = CURRENT.get();
        if (scope == null || versionId == null) {
            return loader.get();
        }
        return scope.get(new Key(null, null, pluginId, toolId, versionId), scope.versionedTool, loader);
    }

    public static <T> T readVersionRecord(Supplier<T> reader) {
        ImportPluginLookupCache scope = CURRENT.get();
        return scope == null ? reader.get() : scope.versionQueries.measure(reader);
    }

    public static <T> T readVersionDsl(Supplier<T> reader) {
        ImportPluginLookupCache scope = CURRENT.get();
        return scope == null ? reader.get() : scope.versionDownloads.measure(reader);
    }

    private ToolEntity get(Key key, LookupStats stats, Supplier<ToolEntity> loader) {
        JsonNode snapshot = tools.get(key);
        if (snapshot != null) {
            try {
                ToolEntity copy = SNAPSHOT_MAPPER.convertValue(snapshot, ToolEntity.class);
                stats.hits++;
                return copy;
            } catch (IllegalArgumentException e) {
                tools.remove(key);
            }
        }
        stats.loads++;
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
        log.info("Import plugin lookup cache: hits={}, loads={}, versionHits={}, versionLoads={}, "
                + "versionQueries={}, versionQueryMs={}, versionDownloads={}, versionDownloadMs={}",
            currentTool.hits, currentTool.loads, versionedTool.hits, versionedTool.loads,
            versionQueries.count, TimeUnit.NANOSECONDS.toMillis(versionQueries.elapsedNanos),
            versionDownloads.count, TimeUnit.NANOSECONDS.toMillis(versionDownloads.elapsedNanos));
    }

    private record Key(String projectId, String workspaceId, String pluginId, String toolId, String versionId) {
    }

    private static final class LookupStats {
        private long hits;

        private long loads;
    }

    private static final class ReadStats {
        private long count;

        private long elapsedNanos;

        private <T> T measure(Supplier<T> reader) {
            count++;
            long started = System.nanoTime();
            try {
                return reader.get();
            } finally {
                elapsedNanos += System.nanoTime() - started;
            }
        }
    }
}

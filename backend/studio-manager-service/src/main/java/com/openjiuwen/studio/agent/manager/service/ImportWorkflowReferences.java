/*
 * Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
 */
package com.openjiuwen.studio.agent.manager.service;

import com.google.common.collect.Lists;
import com.openjiuwen.studio.agent.manager.entity.ShareResourceEntity;
import com.openjiuwen.studio.agent.manager.mapper.MappingMapper;

import lombok.extern.slf4j.Slf4j;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.function.Supplier;

@Slf4j
final class ImportWorkflowReferences implements AutoCloseable {
    private static final int MAX_SHARE_LOOKUPS = 512;

    private static final int DRAFT_CHECK_BATCH_SIZE = 500;

    private static final ThreadLocal<ImportWorkflowReferences> CURRENT = new ThreadLocal<>();

    private final ImportWorkflowReferences previous;

    private final Map<String, Optional<ShareResourceEntity>> sharedResources = new HashMap<>();

    private final Set<String> newWorkflowCandidates = new HashSet<>();

    private final Set<String> emptyDrafts = new HashSet<>();

    private long shareHits;

    private long shareReads;

    private long draftChecks;

    private long cleanDrafts;

    private ImportWorkflowReferences(ImportWorkflowReferences previous) {
        this.previous = previous;
    }

    static ImportWorkflowReferences open() {
        ImportWorkflowReferences scope = new ImportWorkflowReferences(CURRENT.get());
        CURRENT.set(scope);
        return scope;
    }

    static ShareResourceEntity findSharedResource(String resourceId, Supplier<ShareResourceEntity> query) {
        ImportWorkflowReferences scope = CURRENT.get();
        if (scope == null) {
            return query.get();
        }
        Optional<ShareResourceEntity> cached = scope.sharedResources.get(resourceId);
        if (cached != null) {
            scope.shareHits++;
            return cached.orElse(null);
        }
        scope.shareReads++;
        ShareResourceEntity resource = query.get();
        if (scope.sharedResources.size() < MAX_SHARE_LOOKUPS) {
            scope.sharedResources.put(resourceId, Optional.ofNullable(resource));
        }
        return resource;
    }

    static void invalidateSharedResource(String resourceId) {
        for (ImportWorkflowReferences scope = CURRENT.get(); scope != null; scope = scope.previous) {
            scope.sharedResources.remove(resourceId);
        }
    }

    static void markNewWorkflow(String workflowId) {
        ImportWorkflowReferences scope = CURRENT.get();
        if (scope != null) {
            scope.newWorkflowCandidates.add(workflowId);
        }
    }

    static void checkNewWorkflowMappings(MappingMapper mappingMapper) {
        ImportWorkflowReferences scope = CURRENT.get();
        if (scope == null) {
            return;
        }
        scope.emptyDrafts.clear();
        for (var ids : Lists.partition(new ArrayList<>(scope.newWorkflowCandidates), DRAFT_CHECK_BATCH_SIZE)) {
            scope.draftChecks++;
            scope.emptyDrafts.addAll(ids);
            scope.emptyDrafts.removeAll(mappingMapper.selectAppIdsWithMappings(ids));
        }
        scope.newWorkflowCandidates.clear();
    }

    static void requireDraftCleanup(String workflowId) {
        ImportWorkflowReferences scope = CURRENT.get();
        if (scope != null) {
            scope.emptyDrafts.remove(workflowId);
        }
    }

    static boolean consumeEmptyDraft(String workflowId) {
        ImportWorkflowReferences scope = CURRENT.get();
        if (scope == null || !scope.emptyDrafts.remove(workflowId)) {
            return false;
        }
        scope.cleanDrafts++;
        return true;
    }

    @Override
    public void close() {
        if (previous == null) {
            CURRENT.remove();
        } else {
            CURRENT.set(previous);
        }
        log.info("Workflow import references: shareHits={}, shareReads={}, draftChecks={}, cleanDrafts={}",
            shareHits, shareReads, draftChecks, cleanDrafts);
    }
}

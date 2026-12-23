# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Parallel outcome routing when an IF default rejoins the error path."""

from copy import deepcopy

import pytest

from jiuwen.serve.controllers.execution.ir_parallel_utils import (
    build_parallel_join_plan,
    collect_parallel_join_nodes,
    plan_parallel_outcomes,
)


def _edge(src, dst, branch=None, *, fork=None, join=None):
    source = {"componentId": src}
    target = {"componentId": dst}
    if branch:
        source["branchId"] = src + branch
    if fork:
        source["parallelBranchId"] = fork
    if join:
        target["parallelBranchId"] = join
    return {"source": source, "target": target}


def _edges(arm="-if", group="g", failure="fallback"):
    return [
        _edge("fork", "qa", "-if", fork="g"),
        _edge("fork", "lookup", arm, fork=group),
        _edge("qa", "left"),
        _edge("lookup", "right", "@@branch_0"),
        _edge("lookup", "fallback", "@@branch_1", join="g"),
        _edge("left", "check", "@@branch_0", join="g"),
        _edge("left", "fallback", "@@branch_1", join="g"),
        _edge("right", "check", "@@branch_0", join="g"),
        _edge("right", failure, "@@branch_1", join="g"),
        _edge("check", "fallback", "-default", join="g"),
        _edge("fallback", "fork", "-if"),
    ]


def test_default_after_outcome_does_not_wait_for_two_lanes_again():
    edges = _edges() + [
        _edge("start", "a", fork="ordinary"),
        _edge("start", "b", fork="ordinary"),
        _edge("a", "fork", join="ordinary"),
        _edge("b", "fork", join="ordinary"),
    ]
    original = deepcopy(edges)
    joins, remaining = plan_parallel_outcomes(edges, set())
    assert edges == original
    (join,) = joins
    assert (join.success, join.failure) == ("check", "fallback")
    assert set(join.lanes) == {("left",), ("lookup", "right")}
    assert set(build_parallel_join_plan(remaining).joins) == {("ordinary", "fork")}
    assert collect_parallel_join_nodes(remaining) == {"fork"}


@pytest.mark.parametrize(
    "edges, loop_body",
    [
        pytest.param(_edges(arm="-default"), set(), id="exclusive-arms"),
        pytest.param(_edges(group="other"), set(), id="different-groups"),
        pytest.param(_edges(failure="other"), set(), id="different-fallbacks"),
        pytest.param(_edges() + [_edge("other", "right")], set(), id="shared-lane"),
        pytest.param(_edges() + [_edge("other", "check")], set(), id="uncovered-input"),
        pytest.param(_edges(), {"left", "right"}, id="loop-body"),
    ],
)
def test_unmanaged_edges_keep_original_plan(edges, loop_body):
    original = deepcopy(edges)
    assert plan_parallel_outcomes(edges, loop_body) == ([], original)

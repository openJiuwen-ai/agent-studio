# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access
"""Verify barrier CNF grouping distinguishes co-executing predecessors from
mutually-exclusive ones.

Regression tests for the production incident where a conditional branch's
paths re-converged before a parallel fork, making every lane reachable from
ALL branch conditions. The nested-branch patch (len(co) >= 1) classified the
6 co-executing lane-done nodes as mutually exclusive and merged them into a
single OR-group. BarrierChannel then re-armed after consume() on each late
lane arrival, re-running the join/LLM/End once per lane (End activated 8
times, hundreds of stream chunks discarded).

Correct semantics:
- predecessor reachable from ALL conditions of every involved branch
  (co-executing, always runs) -> standalone AND-group.
- predecessor reachable from only SOME conditions (mutually exclusive
  alternative) -> merged OR-group (preserves the nested-branch deadlock fix).
"""
import asyncio
from types import SimpleNamespace

import pytest

from openjiuwen.core.graph.graph import PregelGraph
from openjiuwen.core.graph.pregel.channels import BarrierChannel
from openjiuwen.core.graph.pregel.base import BarrierMessage
from openjiuwen.core.workflow.components.flow.branch_router import BranchRouter

from jiuwen.extension.patches.parallel_branch_grouping_patch import (
    apply_parallel_branch_grouping_patch,
)
from jiuwen.extension.patches import nested_branch_barrier_patch as nested_patch
from jiuwen.extension.patches.nested_branch_barrier_patch import (
    _compute_scc,
    apply_nested_branch_barrier_patch,
)

apply_parallel_branch_grouping_patch()
apply_nested_branch_barrier_patch()


@pytest.fixture(autouse=True)
def _ensure_event_loop():
    """PregelGraph.__init__ creates asyncio.Future, requiring a running loop."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield
    loop.close()
    asyncio.set_event_loop(None)


class _FakeExec:
    def __call__(self, **kw):
        pass

    @staticmethod
    def component_type():
        return "fake"


def _make_graph(node_ids, *, wait_for_all_ids=()):
    g = PregelGraph()
    for nid in node_ids:
        g.add_node(nid, _FakeExec(), wait_for_all=nid in wait_for_all_ids)
    return g


def _groups_as_sets(resolved):
    return sorted((frozenset(grp) for grp in resolved), key=lambda s: sorted(s))


@pytest.mark.parametrize("branch_count", [2, 4])
@pytest.mark.parametrize("first_sender", ["safe", "rag"])
def test_serial_diamond_branches_wait_for_both_paths(branch_count, first_sender):
    """Upstream and downstream conditions share parallel targets in a DAG.

    Each branch routes directly to safe/rag or to the next branch (the last
    routes through an example node). Both paths always execute. A downstream
    branch reachable from an upstream target must not be mistaken for a loop.
    """
    branches = [f"branch{i}" for i in range(branch_count)]
    g = _make_graph(
        branches + ["example", "safe", "rag", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    for i, branch in enumerate(branches):
        fallback = branches[i + 1] if i + 1 < branch_count else "example"
        router = BranchRouter()
        router.add_branch("hit", ["safe", "rag"], branch_id=f"{branch}-if")
        router.add_branch("True", [fallback], branch_id=f"{branch}-default")
        g.add_conditional_edges(branch, router)
        g.register_branch_targets(branch, {"safe", "rag", fallback})
    g.add_edge("example", "safe")
    g.add_edge("example", "rag")
    g.add_edge("safe", "JOIN")
    g.add_edge("rag", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"safe"}, {"rag"}])
    # The resolver may retain a redundant OR-group alongside the singleton
    # latches. Both singletons must be present to enforce the AND semantics.
    groups = _groups_as_sets(resolved)
    assert frozenset({"rag"}) in groups
    assert frozenset({"safe"}) in groups

    barrier = BarrierChannel("JOIN", expected_groups=resolved)
    barrier.accept(BarrierMessage(sender=first_sender, target=barrier.key))
    assert not barrier.is_ready(), "join fired before both parallel paths finished"
    second_sender = "rag" if first_sender == "safe" else "safe"
    barrier.accept(BarrierMessage(sender=second_sender, target=barrier.key))
    assert barrier.is_ready()
    barrier.consume()
    barrier.accept(BarrierMessage(sender=second_sender, target=barrier.key))
    assert not barrier.is_ready(), "late arrival re-armed the barrier"


@pytest.mark.parametrize("self_loop", [False, True])
def test_cycle_guard_preserves_exclusive_paths(self_loop):
    """A self-loop or multi-node SCC must not introduce singleton latches."""
    g = _make_graph(
        ["branch", "p", "q", "JOIN"], wait_for_all_ids={"JOIN"}
    )
    router = BranchRouter()
    router.add_branch("hit", ["p"], branch_id="branch-if")
    router.add_branch("True", ["q"], branch_id="branch-default")
    g.add_conditional_edges("branch", router)
    g.register_branch_targets("branch", {"p", "q"})
    g.add_edge("branch" if self_loop else "p", "branch")
    g.add_edge("p", "JOIN")
    g.add_edge("q", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"p"}, {"q"}])
    assert _groups_as_sets(resolved) == [frozenset({"p", "q"})]
    for sender in ("p", "q"):
        barrier = BarrierChannel("JOIN", expected_groups=resolved)
        barrier.accept(BarrierMessage(sender=sender, target=barrier.key))
        assert barrier.is_ready(), f"exclusive path {sender} deadlocked"


def test_scc_separates_serial_nodes_cycles_and_terminal_targets():
    """Only mutually reachable nodes share a component, including target-only nodes."""
    comp = _compute_scc({
        "upstream": ["a"],
        "a": ["b"],
        "b": ["a", "terminal"],
        "self": ["self"],
        "isolated": [],
    })
    assert set(comp) == {"upstream", "a", "b", "terminal", "self", "isolated"}
    assert comp["a"] == comp["b"]
    assert len({comp[n] for n in ("upstream", "a", "terminal", "self", "isolated")}) == 5


@pytest.mark.parametrize("co", [set(), {("branch", "if")}, {("unknown", "if")}])
def test_non_coexecuting_predecessors_skip_scc(co, monkeypatch):
    """Failed condition coverage needs neither adjacency construction nor SCC."""
    def unexpected_scc(_adj):
        pytest.fail("SCC computed without a co-executing candidate")

    monkeypatch.setattr(nested_patch, "_compute_scc", unexpected_scc)
    graph = SimpleNamespace()
    assert not nested_patch._always_executes(graph, co, {"branch": {"if", "else"}})
    assert not hasattr(graph, "_adj_cache")
    assert not hasattr(graph, "_cyclic_nodes_cache")


def test_cyclic_nodes_include_only_actual_cycle_members():
    graph = SimpleNamespace(_adj_cache={
        "upstream": ["a"], "a": ["b"], "b": ["a", "terminal"],
        "self": ["self"], "isolated": [],
    })
    assert nested_patch._get_cyclic_nodes(graph) == {"a", "b", "self"}


@pytest.mark.parametrize("with_cycle", [False, True])
def test_cycle_cache_reused_across_candidates_and_barriers(with_cycle, monkeypatch):
    """Both empty DAG results and nonempty cycle results are computed only once."""
    graph = _make_graph(
        ["branch", "p", "q", "JOIN1", "JOIN2"],
        wait_for_all_ids={"JOIN1", "JOIN2"},
    )
    router = BranchRouter()
    router.add_branch("hit", ["p", "q"], branch_id="branch-if")
    router.add_branch("True", ["p", "q"], branch_id="branch-default")
    graph.add_conditional_edges("branch", router)
    graph.register_branch_targets("branch", {"p", "q"})
    if with_cycle:
        graph.add_edge("p", "branch")
    for target in ("JOIN1", "JOIN2"):
        graph.add_edge("p", target)
        graph.add_edge("q", target)

    calls = 0
    original = nested_patch._compute_scc

    def counted_scc(adj):
        nonlocal calls
        calls += 1
        return original(adj)

    monkeypatch.setattr(nested_patch, "_compute_scc", counted_scc)
    for target in ("JOIN1", "JOIN2"):
        resolved = graph._resolve_barrier_groups(target, [{"p"}, {"q"}])
        groups = _groups_as_sets(resolved)
        if with_cycle:
            assert groups == [frozenset({"p", "q"})]
        else:
            assert frozenset({"p"}) in groups
            assert frozenset({"q"}) in groups
    assert calls == 1
    assert graph._cyclic_nodes_cache == ({"branch", "p"} if with_cycle else set())


def test_coexecuting_lanes_stay_and_groups():
    """Customer topology: branch paths re-converge before the fork.

    判断(if->变量赋值 / default->大模型) -> 合流 -> fork -> 6 lanes -> join.
    Every lane-done is reachable from BOTH conditions, so all of them always
    execute; they must stay as 6 standalone AND-groups, not one OR-group.
    """
    g = _make_graph(
        ["判断", "变量赋值", "大模型", "合流", "拼接token"]
        + [f"lane{i}" for i in range(1, 7)]
        + [f"done{i}" for i in range(1, 7)]
        + ["JOIN", "合并代码", "END"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("is_empty(ctx)", ["变量赋值"], branch_id="判断-if")
    r.add_branch("True", ["大模型"], branch_id="判断-default")
    g.add_conditional_edges("判断", r)
    g.register_branch_targets("判断", {"变量赋值", "大模型"})
    g.add_edge("变量赋值", "合流")
    g.add_edge("大模型", "合流")
    g.add_edge("合流", "拼接token")
    for i in range(1, 7):
        g.add_edge("拼接token", f"lane{i}")
        g.add_edge(f"lane{i}", f"done{i}")
        g.add_edge(f"done{i}", "JOIN")
    g.add_edge("JOIN", "合并代码")
    g.add_edge("合并代码", "END")

    sources = [{f"done{i}"} for i in range(1, 7)]
    resolved = g._resolve_barrier_groups("JOIN", sources)

    # Every lane-done must own a singleton AND-group (one-shot latch). A pure
    # OR-group would re-arm the barrier on each late lane and re-run the join.
    groups = _groups_as_sets(resolved)
    for i in range(1, 7):
        assert frozenset({f"done{i}"}) in groups

    # End-to-end barrier semantics: only ready after ALL 6 senders arrive,
    # and exactly once across the whole run.
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    fire_count = 0
    for i in range(1, 7):
        barrier.accept(BarrierMessage(sender=f"done{i}", target=barrier.key))
        if barrier.is_ready():
            fire_count += 1
            barrier.consume()
        if i < 6:
            assert fire_count == 0, f"barrier fired after only {i} senders"
    assert fire_count == 1


def test_exclusive_conditions_still_merge_or(monkeypatch):
    """Original nested-branch deadlock scenario must be preserved.

    Branch A routes if/elif to the same target T1 (reaching p1) and default
    to T2 (reaching p2). p1 is owned by 2 of 3 conditions (not all) -> still
    a mutually-exclusive alternative; p1 and p2 merge into one OR-group so
    whichever path executes satisfies the barrier (no deadlock).
    """
    def unexpected_scc(_adj):
        pytest.fail("exclusive predecessors must not trigger SCC computation")

    monkeypatch.setattr(nested_patch, "_compute_scc", unexpected_scc)
    g = _make_graph(
        ["branchA", "T1", "T2", "p1", "p2", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond1", ["T1"], branch_id="A-if")
    r.add_branch("cond2", ["T1"], branch_id="A-elif")
    r.add_branch("True", ["T2"], branch_id="A-default")
    g.add_conditional_edges("branchA", r)
    g.register_branch_targets("branchA", {"T1", "T2"})
    g.add_edge("T1", "p1")
    g.add_edge("T2", "p2")
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"p1"}, {"p2"}])
    assert _groups_as_sets(resolved) == [frozenset({"p1", "p2"})]

    # Either path alone satisfies the OR-group.
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier.accept(BarrierMessage(sender="p1", target=barrier.key))
    assert barrier.is_ready()


def test_mixed_coexecuting_and_exclusive():
    """Co-executing lane AND exclusive alternatives in the same join.

    done_always is reachable from all conditions (paths converge before it);
    p1/p2 are condition-exclusive. Result: {done_always} standalone AND-group
    + {p1, p2} OR-group.
    """
    g = _make_graph(
        ["branchA", "T1", "T2", "合流", "fork", "done_always", "p1", "p2", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond1", ["T1"], branch_id="A-if")
    r.add_branch("True", ["T2"], branch_id="A-default")
    g.add_conditional_edges("branchA", r)
    g.register_branch_targets("branchA", {"T1", "T2"})
    # both paths converge before the fork -> done_always always executes
    g.add_edge("T1", "合流")
    g.add_edge("T2", "合流")
    g.add_edge("合流", "fork")
    g.add_edge("fork", "done_always")
    g.add_edge("done_always", "JOIN")
    # exclusive alternatives branch after the fork
    r2 = BranchRouter()
    r2.add_branch("cond_x", ["p1"], branch_id="B-if")
    r2.add_branch("True", ["p2"], branch_id="B-default")
    g.add_conditional_edges("fork", r2)
    g.register_branch_targets("fork", {"p1", "p2"})
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"done_always"}, {"p1"}, {"p2"}]
    )
    groups = _groups_as_sets(resolved)
    # done_always is co-executing and its OR-group still has ≥2 exclusive
    # siblings after removal -> it is split out as a standalone AND-group
    # (NOT a latch) so the OR-group is not redundantly covered in CNF.
    assert frozenset({"done_always"}) in groups
    # p1/p2 stay mutually exclusive inside their own OR-group (done_always
    # removed from it to avoid the join firing on done_always alone before
    # the exclusive siblings finish their stream output).
    assert frozenset({"p1", "p2"}) in groups

    def _fires(arrivals):
        b = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
        n = 0
        for s in arrivals:
            b.accept(BarrierMessage(sender=s, target=b.key))
            if b.is_ready():
                n += 1
                b.consume()
        return n

    # done_always alone must NOT fire (exclusive sibling still pending)...
    assert _fires(["done_always"]) == 0
    # ...both exclusive paths must fire the join exactly once (no deadlock)...
    assert _fires(["done_always", "p1"]) == 1
    assert _fires(["done_always", "p2"]) == 1
    # ...and a late sibling arriving after the join fired must not re-arm it.
    assert _fires(["done_always", "p1", "p2"]) == 1


def test_single_condition_parallel_targets_coexecute():
    """Same condition routing to multiple parallel targets (grouping-patch
    scenario, issue2 "输出不完整"): both targets co-execute when the if-path
    is taken, so each must stay in its own AND-group -- merging them into one
    OR-group would let the join re-run when the second sibling arrives.
    """
    g = _make_graph(
        ["branchA", "llm_1", "llm_2", "dead_end", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond1", ["llm_1", "llm_2"], branch_id="A-if")
    r.add_branch("True", ["dead_end"], branch_id="A-default")
    g.add_conditional_edges("branchA", r)
    g.register_branch_targets("branchA", {"llm_1", "llm_2", "dead_end"})
    g.add_edge("llm_1", "JOIN")
    g.add_edge("llm_2", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"llm_1"}, {"llm_2"}])
    assert _groups_as_sets(resolved) == [
        frozenset({"llm_1"}),
        frozenset({"llm_2"}),
    ]

    # Ready only after BOTH co-executing siblings arrive, exactly once.
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier.accept(BarrierMessage(sender="llm_1", target=barrier.key))
    assert not barrier.is_ready()
    barrier.accept(BarrierMessage(sender="llm_2", target=barrier.key))
    assert barrier.is_ready()


def test_coexecuting_with_exclusive_sibling_no_deadlock():
    """Regression (review case C): co-executing predecessor must NOT be
    removed from the OR-group when an exclusive sibling depends on it.

    Topology: 判断 if->T1 / default->T2; T1 and T2 converge into merge->p1
    (p1 reachable from BOTH conditions -> co-executing); T2 also routes to
    p2 (default-only -> exclusive). p1 and p2 both feed JOIN.

    A previous fix candidate pulled p1 out of the OR-group into a standalone
    AND-group, degenerating p2 into a single-member AND-group: on the if-path
    p2 never executes, JOIN never becomes ready -> deadlock.

    Correct grouping keeps {p1, p2} as an OR-group (exclusive alternatives
    may trigger the join alone) AND appends singleton {p1} as a one-shot
    latch (a late p2 on the default path cannot re-arm the barrier alone).
    """
    g = _make_graph(
        ["判断", "T1", "T2", "merge", "p1", "p2", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("ctx_empty", ["T1"], branch_id="判断-if")
    r.add_branch("True", ["T2"], branch_id="判断-default")
    g.add_conditional_edges("判断", r)
    g.register_branch_targets("判断", {"T1", "T2"})
    g.add_edge("T1", "merge")
    g.add_edge("T2", "merge")
    g.add_edge("merge", "p1")
    g.add_edge("T2", "p2")
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"p1"}, {"p2"}])
    groups = _groups_as_sets(resolved)
    # Exclusive siblings must remain OR-merged (if-path fires via p1 alone).
    assert frozenset({"p1", "p2"}) in groups
    # Co-executing p1 gets the singleton latch (blocks p2-only re-arming).
    assert frozenset({"p1"}) in groups

    # if-path: only p1 executes -> JOIN must become ready (no deadlock).
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier.accept(BarrierMessage(sender="p1", target=barrier.key))
    assert barrier.is_ready(), "if-path deadlock: p2-only AND-group never satisfied"

    # default-path: p1 then late p2 -> fires once, p2 alone cannot re-arm.
    barrier2 = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier2.accept(BarrierMessage(sender="p1", target=barrier2.key))
    assert barrier2.is_ready()
    barrier2.consume()
    barrier2.accept(BarrierMessage(sender="p2", target=barrier2.key))
    assert not barrier2.is_ready(), "late exclusive sibling re-armed the barrier"


def test_coexecuting_not_latched_when_exclusives_remain():
    """Regression (review issue 1): co-executing predecessor must NOT get a
    latch when its OR-group still has ≥2 exclusive siblings after removal.

    A latch would redundantly cover the OR-group in CNF, firing the join on
    the co-executing predecessor's arrival alone, before exclusive siblings
    finish streaming (truncating their output). The co-executing predecessor
    must be split out as a standalone AND-group (no latch) instead.

    Topology: branchA if->T1 / default->T2 (both reach 合流->fork);
    fork->done_always (co-executing) AND fork->p1/p2 (exclusive via branchB).
    done_always + p1 + p2 all feed JOIN. Expected groups:
    [{done_always} AND] + [{p1,p2} OR] — join waits for done_always AND one
    exclusive, never fires on done_always alone.
    """
    g = _make_graph(
        ["branchA", "T1", "T2", "合流", "fork", "done_always", "p1", "p2", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond1", ["T1"], branch_id="A-if")
    r.add_branch("True", ["T2"], branch_id="A-default")
    g.add_conditional_edges("branchA", r)
    g.register_branch_targets("branchA", {"T1", "T2"})
    g.add_edge("T1", "合流")
    g.add_edge("T2", "合流")
    g.add_edge("合流", "fork")
    g.add_edge("fork", "done_always")
    g.add_edge("done_always", "JOIN")
    r2 = BranchRouter()
    r2.add_branch("cond_x", ["p1"], branch_id="B-if")
    r2.add_branch("True", ["p2"], branch_id="B-default")
    g.add_conditional_edges("fork", r2)
    g.register_branch_targets("fork", {"p1", "p2"})
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"done_always"}, {"p1"}, {"p2"}]
    )
    groups = _groups_as_sets(resolved)
    assert frozenset({"done_always"}) in groups
    assert frozenset({"p1", "p2"}) in groups
    # done_always must NOT be latched into the OR-group.
    assert frozenset({"done_always", "p1", "p2"}) not in groups

    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier.accept(BarrierMessage(sender="done_always", target=barrier.key))
    assert not barrier.is_ready(), (
        "join fired on done_always alone — latch redundantly covered the "
        "OR-group, truncating exclusive siblings' stream output"
    )


def test_cycle_topology_no_spurious_coexec_latch():
    """Regression (review issue 2): cycle topology must not misclassify
    exclusive predecessors as co-executing via loop-polluted reachability.

    branchA is on a loop (node_if -> branchA, node_def -> branchA). p is
    reachable only via the if-path, q only via the default-path. Without
    the cycle guard, _forward_reachable from node_def traverses the loop
    back to branchA then along the if-edge to node_if -> p, making p look
    reachable from ALL conditions -> spurious latch {p} (and {q}) appended.
    Single-path execution then deadlocks (the other latch never satisfied).

    Expected: [{p, q}] single OR-group; either path alone fires the join.
    """
    g = _make_graph(
        ["branchA", "node_if", "node_def", "p", "q", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("c1", ["node_if"], branch_id="A-if")
    r.add_branch("True", ["node_def"], branch_id="A-default")
    g.add_conditional_edges("branchA", r)
    g.register_branch_targets("branchA", {"node_if", "node_def"})
    g.add_edge("node_if", "p")
    g.add_edge("p", "JOIN")
    g.add_edge("node_def", "q")
    g.add_edge("q", "JOIN")
    g.add_edge("node_if", "branchA")  # cycle back
    g.add_edge("node_def", "branchA")  # cycle back

    resolved = g._resolve_barrier_groups("JOIN", [{"p"}, {"q"}])
    groups = _groups_as_sets(resolved)
    assert groups == [frozenset({"p", "q"})], (
        f"cycle polluted reachability -> spurious latches: {groups}"
    )

    # Either single path must satisfy the OR-group (no deadlock).
    for sender in ("p", "q"):
        barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
        barrier.accept(BarrierMessage(sender=sender, target=barrier.key))
        assert barrier.is_ready(), f"single-path {sender} deadlocked"


@pytest.mark.parametrize("prefixed", [False, True])
def test_nested_branch_full_coverage_keeps_and_groups(prefixed):
    """Regression (customer "基金汇聚"): an inner branch sits inside one
    parallel lane and EVERY condition of it reaches that lane's done node.

    Topology: fork if->codeA / codeB1 (two lanes), default->END. Lane B:
    codeB1 -> bhost (inner branch) if->domain / default->agg, both converge
    into doneB. doneA and doneB feed JOIN.

    doneB is owned by the inner branch's if AND default. Hoisting that
    ownership to the root inflated the root's condition count to 2, merging
    doneA and doneB into one OR-group: the join fired as soon as the faster
    lane (doneA) arrived, before agg (变量聚合) ran. Both predecessors only
    run on the root's if-path, so they must stay separate AND-groups.
    Unique per-branch condition ids (prefixed) do not avoid the merge.
    """
    suffix = "bhost-" if prefixed else ""
    g = _make_graph(
        ["fork", "codeA", "doneA", "codeB1", "bhost", "domain", "agg",
         "doneB", "JOIN", "END"],
        wait_for_all_ids={"JOIN"},
    )
    outer = BranchRouter()
    outer.add_branch("has_fund", ["codeA", "codeB1"], branch_id="fork-if")
    outer.add_branch("True", ["END"], branch_id="fork-default")
    g.add_conditional_edges("fork", outer)
    g.register_branch_targets("fork", {"codeA", "codeB1", "END"})
    inner = BranchRouter()
    inner.add_branch("host_flag", ["domain"], branch_id=f"{suffix}if")
    inner.add_branch("True", ["agg"], branch_id=f"{suffix}default")
    g.add_conditional_edges("bhost", inner)
    g.register_branch_targets("bhost", {"domain", "agg"})
    g.add_edge("codeA", "doneA")
    g.add_edge("codeB1", "bhost")
    g.add_edge("domain", "agg")
    g.add_edge("agg", "doneB")
    g.add_edge("doneA", "JOIN")
    g.add_edge("doneB", "JOIN")

    resolved = g._resolve_barrier_groups("JOIN", [{"doneA"}, {"doneB"}])
    assert _groups_as_sets(resolved) == [frozenset({"doneA"}), frozenset({"doneB"})]

    # Ready only after BOTH lanes arrive: the faster lane must not fire the
    # join while lane B is still inside its inner branch.
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    barrier.accept(BarrierMessage(sender="doneA", target=barrier.key))
    assert not barrier.is_ready(), "join fired before lane B finished"
    barrier.accept(BarrierMessage(sender="doneB", target=barrier.key))
    assert barrier.is_ready()


def test_cyclic_nested_branch_is_not_pruned():
    """Regression (PR review): the nested branch itself sits on a cycle.

    Topology: fork if->T1 / default->T2, both -> merge -> bhost. bhost
    if->domain->doneB, default->agg->doneX. Back edge domain->bhost makes
    doneX reachable from bhost's if-path as well, although only the default
    path executes it. doneB and doneX are mutually exclusive.

    The cycle-polluted ownership must NOT be pruned. Otherwise the cyclic
    bhost disappears from doneX's ownership, _always_executes no longer sees
    a branch on a cycle, doneX is taken for a co-executing predecessor and
    gets a singleton latch: the join then never fires on the if-path.
    """
    g = _make_graph(
        ["fork", "T1", "T2", "merge", "bhost", "domain", "agg",
         "doneB", "doneX", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    root = BranchRouter()
    root.add_branch("True", ["T1"], branch_id="fork-if")
    root.add_branch("False", ["T2"], branch_id="fork-default")
    g.add_conditional_edges("fork", root)
    g.register_branch_targets("fork", {"T1", "T2"})
    inner = BranchRouter()
    inner.add_branch("True", ["domain"], branch_id="bhost-if")
    inner.add_branch("False", ["agg"], branch_id="bhost-default")
    g.add_conditional_edges("bhost", inner)
    g.register_branch_targets("bhost", {"domain", "agg"})
    for src, tgt in [("T1", "merge"), ("T2", "merge"), ("merge", "bhost"),
                     ("domain", "doneB"), ("agg", "doneX"),
                     ("domain", "bhost"),  # Loop back edge into the branch
                     ("doneB", "JOIN"), ("doneX", "JOIN")]:
        g.add_edge(src, tgt)

    resolved = g._resolve_barrier_groups("JOIN", [{"doneB"}, {"doneX"}])
    assert _groups_as_sets(resolved) == [frozenset({"doneB", "doneX"})]

    # Either exclusive path alone must satisfy the barrier (no latch).
    for sender in ("doneB", "doneX"):
        barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
        barrier.accept(BarrierMessage(sender=sender, target=barrier.key))
        assert barrier.is_ready(), f"single-path {sender} deadlocked"


def _add_router(g, branch_node, routes):
    """Add a branch router; ``routes`` is ``{cond: target | [targets]}`` and
    condition ids are prefixed with the branch node id (platform style)."""
    router = BranchRouter()
    targets = set()
    for cond, tgt in routes.items():
        if isinstance(tgt, str):
            tgt = [tgt]
        router.add_branch("True", tgt, branch_id=f"{branch_node}-{cond}")
        targets.update(tgt)
    g.add_conditional_edges(branch_node, router)
    g.register_branch_targets(branch_node, targets)


def _fire_count(resolved, arrivals):
    """Feed ``arrivals`` to a fresh barrier; return how often it became ready."""
    barrier = BarrierChannel("JOIN", expected_groups=[set(grp) for grp in resolved])
    count = 0
    for sender in arrivals:
        barrier.accept(BarrierMessage(sender=sender, target=barrier.key))
        if barrier.is_ready():
            count += 1
            barrier.consume()
    return count


def _fork_two_lanes_graph(lane_a_nodes, lane_b_nodes):
    """start -> fork; fork if -> startA / startB, default -> END; both lanes
    end in doneA / doneB, which feed JOIN."""
    g = _make_graph(
        ["start", "fork", "startA", "startB", "doneA", "doneB", "JOIN", "END"]
        + lane_a_nodes
        + lane_b_nodes,
        wait_for_all_ids={"JOIN"},
    )
    _add_router(g, "fork", {"if": ["startA", "startB"], "default": "END"})
    g.add_edge("start", "fork")
    g.add_edge("doneA", "JOIN")
    g.add_edge("doneB", "JOIN")
    g.add_edge("JOIN", "END")
    return g


def test_stacked_upstream_branches_do_not_merge_parallel_lanes():
    """Regression (customer "基金汇聚", online workflow): several branch nodes
    are stacked on the path INTO a parallel fork, and the lanes only run on
    their "if" paths.

    判断_1 -> 判断 -> 判断_是否登录 -> 判断_唤起登录 -> fork, every default
    -> END. Lane A: 判断_日报接口 (default leaves the block) -> 判断_host
    (if/default both reach 变量聚合_host) -> doneA. Lane B has no branch.

    Both lane-done nodes are reachable from the "if" condition of EVERY
    stacked branch. Hoisting those conditions to the common root (判断_1)
    made the root own five conditions, so doneA and doneB were merged into
    one OR-group and the join fired as soon as lane B finished, while lane A
    was still running (the join then read an empty 变量聚合_host).

    The stacked branches are passed one after the other on the same path:
    their conditions do not make the lanes exclusive, so doneA and doneB
    must stay separate AND-groups.
    """
    lane_a = ["判断_日报接口", "判断_host", "获取域名", "变量聚合_host", "问答"]
    g = _fork_two_lanes_graph(lane_a, ["获取私募持仓收益", "代码"])
    stacked = ["判断_1", "判断", "判断_是否登录", "判断_唤起登录"]
    g.add_edge("start", "判断_1")
    _add_router(g, stacked[-1], {"if": "fork", "default": "END"})
    for outer, inner in zip(stacked, stacked[1:]):
        g.add_node(outer, _FakeExec())
        _add_router(g, outer, {"if": inner, "default": "END"})
    _add_router(g, "判断_日报接口", {"if": "判断_host", "default": "问答"})
    _add_router(g, "判断_host", {"if": "变量聚合_host", "default": "获取域名"})
    for src, tgt in [
        ("startA", "判断_日报接口"),
        ("获取域名", "变量聚合_host"),
        ("变量聚合_host", "doneA"),
        ("问答", "END"),
        ("startB", "获取私募持仓收益"),
        ("获取私募持仓收益", "代码"),
        ("代码", "doneB"),
    ]:
        g.add_edge(src, tgt)

    resolved = g._resolve_barrier_groups("JOIN", [{"doneA"}, {"doneB"}])
    assert _groups_as_sets(resolved) == [
        frozenset({"doneA"}),
        frozenset({"doneB"}),
    ]

    # Lane B (no inner branch) finishes first: the join must keep waiting
    # until lane A's 变量聚合_host ran.
    assert _fire_count(resolved, ["doneB"]) == 0
    assert _fire_count(resolved, ["doneB", "doneA"]) == 1
    assert _fire_count(resolved, ["doneA", "doneB"]) == 1


def test_coexecuting_lane_stays_and_with_inner_exclusive_alternatives():
    """fork if -> codeA (plain lane -> doneA) and -> H (inner branch:
    if -> p1 / default -> p2); doneA, p1, p2 all feed JOIN.

    doneA runs on every fork-if execution, so it is not an alternative of
    p1/p2. Only p1 and p2 (different conditions of the SAME branch H) are
    mutually exclusive: the join waits for doneA AND one of p1/p2.
    """
    g = _fork_two_lanes_graph(["codeA"], ["H", "p1", "p2"])
    g.add_edge("startA", "codeA")
    g.add_edge("codeA", "doneA")
    g.add_edge("startB", "H")
    _add_router(g, "H", {"if": "p1", "default": "p2"})
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"doneA"}, {"p1"}, {"p2"}]
    )
    assert set(_groups_as_sets(resolved)) == {
        frozenset({"doneA"}),
        frozenset({"p1", "p2"}),
    }

    assert _fire_count(resolved, ["doneA"]) == 0, "join fired before p1/p2 finished"
    assert _fire_count(resolved, ["doneA", "p1"]) == 1
    assert _fire_count(resolved, ["doneA", "p2"]) == 1
    assert _fire_count(resolved, ["p1", "doneA", "p2"]) == 1


def test_sibling_inner_branches_form_separate_or_groups():
    """fork if -> N1, N2, codeA; N1: if -> X / default -> Y;
    N2: if -> Z / default -> W; codeA -> doneA.

    X/Y are exclusive (same branch N1) and Z/W are exclusive (N2), but N1
    and N2 both execute, so {X, Y} and {Z, W} must be two OR-groups AND-ed
    with {doneA} -- not one OR-group that fires on the first arrival.
    """
    g = _fork_two_lanes_graph(["N1", "N2", "X", "Y", "Z", "W", "codeA"], [])
    g.add_edge("startA", "N1")
    g.add_edge("startA", "N2")
    g.add_edge("startA", "codeA")
    g.add_edge("codeA", "doneA")
    g.add_edge("startB", "doneB")
    _add_router(g, "N1", {"if": "X", "default": "Y"})
    _add_router(g, "N2", {"if": "Z", "default": "W"})
    for node in ("X", "Y", "Z", "W"):
        g.add_edge(node, "JOIN")

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"doneA"}, {"X"}, {"Y"}, {"Z"}, {"W"}]
    )
    assert set(_groups_as_sets(resolved)) == {
        frozenset({"X", "Y"}),
        frozenset({"Z", "W"}),
        frozenset({"doneA"}),
    }

    assert _fire_count(resolved, ["doneA", "X"]) == 0
    assert _fire_count(resolved, ["doneA", "X", "Z"]) == 1
    assert _fire_count(resolved, ["W", "Y", "doneA"]) == 1


def test_lane_early_exit_does_not_release_join():
    """Lane B leaves the parallel block before its done node:
    startB -> bhost, default -> END; only bhost-if -> codeB -> doneB.

    doneB is reachable from fork-if and bhost-if, doneA from fork-if only.
    No branch node separates doneA from doneB, so the join keeps waiting for
    both lanes. On the bhost-default path the early-exit edge bypasses the
    join, which must not run with lane B's output missing.
    """
    g = _fork_two_lanes_graph(["codeA"], ["bhost", "codeB"])
    g.add_edge("startA", "codeA")
    g.add_edge("codeA", "doneA")
    g.add_edge("startB", "bhost")
    _add_router(g, "bhost", {"if": "codeB", "default": "END"})
    g.add_edge("codeB", "doneB")

    resolved = g._resolve_barrier_groups("JOIN", [{"doneA"}, {"doneB"}])
    assert _groups_as_sets(resolved) == [
        frozenset({"doneA"}),
        frozenset({"doneB"}),
    ]
    assert _fire_count(resolved, ["doneA"]) == 0, "lane B never finished"
    assert _fire_count(resolved, ["doneA", "doneB"]) == 1


def test_convergence_node_keeps_or_membership():
    """Regression (GitCode issue 1840, 循环回归): one branch condition goes
    straight to a convergence node (the loop ``_loop_exit``), the other goes
    to business end nodes that feed the convergence node too.

    branch-direct -> loop_exit; branch-default -> T1, T2
    T1 -> loop_exit; T2 -> loop_exit
    T1 / T2 / loop_exit -> ROUND_END (wait_for_all)

    loop_exit is reachable from every condition, so it looks like a
    co-executing sibling. It is not: it is downstream of T1/T2 and arrives
    alone on the direct path. Moving it out of the OR-group left
    [{T1}, {T2}, {loop_exit}]: on the direct path ROUND_END never became
    ready, the break check was skipped and the loop never exited. It must
    keep its OR membership plus a singleton latch.
    """
    g = _make_graph(
        ["branch", "loop_exit", "T1", "T2", "ROUND_END"],
        wait_for_all_ids={"ROUND_END"},
    )
    _add_router(g, "branch", {"direct": "loop_exit", "default": ["T1", "T2"]})
    for src, tgt in [
        ("T1", "loop_exit"),
        ("T2", "loop_exit"),
        ("loop_exit", "ROUND_END"),
        ("T1", "ROUND_END"),
        ("T2", "ROUND_END"),
    ]:
        g.add_edge(src, tgt)

    resolved = g._resolve_barrier_groups(
        "ROUND_END", [{"loop_exit"}, {"T1"}, {"T2"}]
    )
    # default 桶 {T1, T2} 是共行前驱（合取），与 direct 桶 {loop_exit} 取或后
    # 转成 CNF：(loop_exit ∨ T1) ∧ (loop_exit ∨ T2)，loop_exit 另加单例闩锁。
    assert _groups_as_sets(resolved) == [
        frozenset({"loop_exit", "T1"}),
        frozenset({"loop_exit", "T2"}),
        frozenset({"loop_exit"}),
    ]

    # Direct-to-exit path: loop_exit alone releases ROUND_END.
    assert _fire_count(resolved, ["loop_exit"]) == 1, "direct exit path deadlocked"
    # Business path: late business end nodes must not re-arm the barrier.
    assert _fire_count(resolved, ["T1", "T2", "loop_exit"]) == 1
    # loop_exit is a plain node: it fires as soon as the first business end
    # node arrives, so an early loop_exit releases ROUND_END before the
    # remaining business end nodes. This is the pre-regression behaviour.
    assert _fire_count(resolved, ["loop_exit", "T1", "T2"]) == 1
    assert _fire_count(resolved, ["T1", "loop_exit", "T2"]) == 1


def test_coexecuting_chain_is_not_a_convergence_node():
    """Review follow-up to the convergence-node rule.

    Same as ``test_coexecuting_not_latched_when_exclusives_remain``, but the
    co-executing predecessor is a two-level chain:

    fork -> done_a -> done_b; done_a / done_b -> JOIN; p1 / p2 -> JOIN

    done_b is downstream of done_a, yet the exclusive siblings p1 / p2 of its
    OR-group are not upstream of done_b. It is not a convergence node: with a
    latch done_b alone would satisfy the OR-group and JOIN would fire before
    p1 / p2 arrive. Expected: the same groups as without the rule.
    """
    g = _make_graph(
        ["branchA", "T1", "T2", "合流", "fork", "done_a", "done_b", "p1", "p2", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    _add_router(g, "branchA", {"if": "T1", "default": "T2"})
    _add_router(g, "fork", {"if": "p1", "default": "p2"})
    for src, tgt in [
        ("T1", "合流"),
        ("T2", "合流"),
        ("合流", "fork"),
        ("fork", "done_a"),
        ("done_a", "done_b"),
        ("done_a", "JOIN"),
        ("done_b", "JOIN"),
        ("p1", "JOIN"),
        ("p2", "JOIN"),
    ]:
        g.add_edge(src, tgt)

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"done_a"}, {"done_b"}, {"p1"}, {"p2"}]
    )
    assert _groups_as_sets(resolved) == [
        frozenset({"done_a"}),
        frozenset({"done_b"}),
        frozenset({"p1", "p2"}),
    ]
    assert _fire_count(resolved, ["done_a", "done_b"]) == 0, "fired before p1/p2"
    assert _fire_count(resolved, ["done_a", "done_b", "p1"]) == 1


def test_convergence_reachability_ignores_cycles_and_barrier():
    """Review follow-up: reachability through a cycle or through the barrier
    must not make a predecessor look like a convergence node.

    fork -> p AND fork -> branch(if -> p1, s1 / default -> p2, s2);
    p1 / p2 -> X; X -> Y -> p -> X (cycle); p1 / s1 / p2 / s2 / p -> JOIN.

    p reaches the OR-group members p1 / p2 only through the back edge of the
    cycle, so p can arrive before them. Latching p would fire JOIN on
    ``q, p`` alone. p must stay a standalone AND-group.
    """
    g = _make_graph(
        ["q", "fork", "branch", "p", "p1", "s1", "p2", "s2", "X", "Y", "JOIN"],
        wait_for_all_ids={"JOIN"},
    )
    _add_router(g, "branch", {"if": ["p1", "s1"], "default": ["p2", "s2"]})
    for src, tgt in [
        ("q", "fork"),
        ("fork", "p"),
        ("fork", "branch"),
        ("p1", "X"),
        ("p2", "X"),
        ("X", "Y"),
        ("Y", "p"),
        ("p", "X"),
        ("q", "JOIN"),
        ("p", "JOIN"),
        ("p1", "JOIN"),
        ("s1", "JOIN"),
        ("p2", "JOIN"),
        ("s2", "JOIN"),
    ]:
        g.add_edge(src, tgt)

    resolved = g._resolve_barrier_groups(
        "JOIN", [{"q"}, {"p"}, {"p1"}, {"s1"}, {"p2"}, {"s2"}]
    )
    # if 桶 {p1, s1} 与 default 桶 {p2, s2} 各自是共行前驱（合取），桶间取或
    # 转成 CNF 后为四组笛卡尔积；p / q 各自独立成 AND-group。
    assert _groups_as_sets(resolved) == [
        frozenset({"p"}),
        frozenset({"p1", "p2"}),
        frozenset({"p1", "s2"}),
        frozenset({"p2", "s1"}),
        frozenset({"q"}),
        frozenset({"s1", "s2"}),
    ]
    assert _fire_count(resolved, ["q", "p"]) == 0, "fired before p1/p2"
    # if 路径的 p1 / s1 共行，两者都到齐才放行。
    assert _fire_count(resolved, ["q", "p", "p1"]) == 0
    assert _fire_count(resolved, ["q", "p", "p1", "s1"]) == 1


def test_condition_fanout_lanes_wait_for_each_other():
    """P0-3：分支的一个条件扇出并行车道，另一条件走单个节点，共同汇聚。

    if -> [L1, L2 -> L2b -> L2c]（两条车道），default -> X，
    {done_L1, done_L2, X} -> J。两条车道的 done 同属一个条件桶，是共行
    前驱：(d1 ∧ d2) ∨ X 转成 CNF 为 (d1 ∨ X) ∧ (d2 ∨ X)。若把 d1 / d2 与 X
    并进同一个 OR-group，每条车道到达都会重新武装并触发一次 J。
    """
    d1, d2 = "_parallel_done__pg__J__L1", "_parallel_done__pg__J__L2"
    g = _make_graph(
        ["branch", "L1", "L2", "L2b", "L2c", "X", d1, d2, "J"],
        wait_for_all_ids={"J"},
    )
    _add_router(g, "branch", {"if": ["L1", "L2"], "default": ["X"]})
    g.add_edge("L1", d1)
    g.add_edge("L2", "L2b")
    g.add_edge("L2b", "L2c")
    g.add_edge("L2c", d2)
    for src in (d1, d2, "X"):
        g.add_edge(src, "J")

    resolved = g._resolve_barrier_groups("J", [{d1}, {d2}, {"X"}])
    assert _groups_as_sets(resolved) == [
        frozenset({"X", d1}),
        frozenset({"X", d2}),
    ]
    # if 路径：任一车道先到都不触发，两条车道到齐只触发一次。
    assert _fire_count(resolved, [d2]) == 0
    assert _fire_count(resolved, [d1, d2]) == 1
    assert _fire_count(resolved, [d2, d1]) == 1
    # default 路径：只有 X 执行，单独到达即触发。
    assert _fire_count(resolved, ["X"]) == 1

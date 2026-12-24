# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Utilities for IR parallel-branch fork/join conversion."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
import re


@dataclass(frozen=True)
class ParallelLane:
    lane_key: str
    lane_start: str
    done_node: str
    terminals: frozenset[tuple[str, str | None]] = frozenset()


@dataclass(frozen=True)
class ParallelJoinSpec:
    parallel_id: str
    fork_source: str
    join_target: str
    lanes: tuple[ParallelLane, ...]


@dataclass
class ParallelJoinPlan:
    joins: dict[tuple[str, str], ParallelJoinSpec] = field(default_factory=dict)
    terminal_to_done: dict[tuple[str, str, str | None], str] = field(
        default_factory=dict
    )

    @property
    def done_nodes(self) -> tuple[str, ...]:
        result: list[str] = []
        for spec in self.joins.values():
            result.extend(lane.done_node for lane in spec.lanes)
        return tuple(result)

    def rewrite_target(
        self, source: str, target: str, branch_id: str | None = None
    ) -> str | None:
        return self.terminal_to_done.get((source, target, branch_id or None))


def _component_id(endpoint: dict) -> str:
    return (endpoint.get("componentId") or "").strip()


def _build_reachability_graph(
    connections: list[dict],
    node_by_id: dict[str, dict] | None,
) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = defaultdict(set)
    for connection in connections:
        source = _component_id(connection.get("source") or {})
        target = _component_id(connection.get("target") or {})
        if source and target:
            adjacency[source].add(target)

    for node_id, node in (node_by_id or {}).items():
        if (node.get("type") or "") != "jiuwen.loop":
            continue
        # Root IR represents loop internals with synthetic input/output nodes.
        # Treat the loop node as reaching its input so loop-body paths are
        # visible when filtering cyclic incoming edges.
        adjacency[node_id].add(f"{node_id}_input")

    return adjacency


def _is_reachable(adjacency: dict[str, set[str]], start: str, target: str) -> bool:
    if not start or not target:
        return False

    visited = {start}
    queue = deque(adjacency.get(start, ()))
    while queue:
        node_id = queue.popleft()
        if node_id == target:
            return True
        if node_id in visited:
            continue
        visited.add(node_id)
        queue.extend(adjacency.get(node_id, ()))
    return False


def _sanitize_node_id(value: str) -> str:
    sanitized = re.sub(r"[^0-9a-zA-Z_]+", "_", value or "")
    return sanitized.strip("_") or "unknown"


def _shortest_distance(
    adjacency: dict[str, set[str]],
    start: str,
    target: str,
    *,
    stop_nodes: set[str],
) -> int | None:
    if start == target:
        return 0
    queue = deque([(start, 0)])
    visited = {start}
    while queue:
        node_id, distance = queue.popleft()
        if node_id in stop_nodes and node_id != start:
            continue
        for next_id in adjacency.get(node_id, ()):
            if next_id == target:
                return distance + 1
            if next_id in visited:
                continue
            visited.add(next_id)
            queue.append((next_id, distance + 1))
    return None


@dataclass(frozen=True)
class ParallelOutcomeJoin:
    success: str
    failure: str
    # Each lane lists its error-capable nodes in execution order.
    lanes: tuple[tuple[str, ...], ...]


def collect_parallel_outcome_joins(connections: list[dict]) -> list[ParallelOutcomeJoin]:
    """Find linear parallel lanes with a shared success join and failure exit.

    Only combine lanes entered exclusively by the same fork arm. Stop at the
    marked success join, even if a downstream edge loops back to the fork.
    """
    forks = defaultdict(list)
    incoming = defaultdict(list)
    outgoing = defaultdict(list)
    for edge in connections:
        source = edge.get("source") or {}
        src = _component_id(source)
        dst = _component_id(edge.get("target") or {})
        if not src or not dst:
            continue
        port = source.get("branchId")
        incoming[dst].append(src)
        outgoing[src].append(edge)
        group = source.get("parallelBranchId")
        if isinstance(group, str) and group and "," not in group:
            forks[src, port, group].append(dst)

    def trace_lane(fork: str, start: str, group: str) -> tuple[str, str, tuple[str, ...]] | None:
        previous, current = fork, start
        nodes = []
        failure = None
        while incoming[current] == [previous]:
            edges = outgoing[current]
            if len(edges) == 1 and not edges[0]["source"].get("branchId"):
                target = edges[0]["target"]
            elif len(edges) == 2:
                ports = {e["source"].get("branchId"): e["target"] for e in edges}
                target = ports.get(f"{current}@@branch_0")
                error = ports.get(f"{current}@@branch_1")
                if not target or not error or error.get("parallelBranchId") != group:
                    return None
                if failure and failure != _component_id(error):
                    return None
                failure = _component_id(error)
                nodes.append(current)
            else:
                return None
            if target.get("parallelBranchId"):
                if target["parallelBranchId"] == group and nodes and nodes[-1] == current:
                    return _component_id(target), failure, tuple(nodes)
                return None
            previous, current = current, _component_id(target)
            if current == fork:
                break
        return None

    joins = []
    for (fork, _, group), starts in forks.items():
        if len(starts) < 2:
            continue
        paths = []
        for start in starts:
            path = trace_lane(fork, start, group)
            if path:
                paths.append(path)
        if len(paths) != len(starts):
            continue
        success, failure, _ = paths[0]
        if not failure or success == failure or any(p[:2] != (success, failure) for p in paths):
            continue
        lanes = tuple(p[2] for p in paths)
        if set(incoming[success]) == {lane[-1] for lane in lanes}:
            joins.append(ParallelOutcomeJoin(success, failure, lanes))
    return joins


def plan_parallel_outcomes(connections: list[dict], loop_body_ids: set[str]):
    """Keep topology for reachability but consume each managed join marker once."""
    joins = [
        join for join in collect_parallel_outcome_joins(connections)
        if not any(src in loop_body_ids for lane in join.lanes for src in lane)
    ]
    if not joins:
        return joins, connections

    # A shared failure exit can also be reached by the successful IF's default
    # arm. Counting the original error ports again would create a second AND
    # barrier there, although only one arm can be taken after the outcome gate.
    managed = set()
    for join in joins:
        for lane in join.lanes:
            managed.update(lane)
    remaining = []
    for edge in connections:
        target = edge.get("target") or {}
        if target.get("parallelBranchId") and _component_id(edge.get("source") or {}) in managed:
            edge = {**edge, "target": {**target, "parallelBranchId": ""}}
        remaining.append(edge)
    return joins, remaining


def build_parallel_join_plan(
    connections: list[dict],
    node_by_id: dict[str, dict] | None = None,
) -> ParallelJoinPlan:
    """Build a converter-side plan for parallel fork/join edge rewriting.

    The old BPMN converter treats ``source.parallelBranchId`` as a fork marker
    and ``target.parallelBranchId`` as a join marker.  This plan groups target
    incoming edges by the lane that starts at the matching fork source.
    """

    adjacency = _build_reachability_graph(connections, node_by_id)
    fork_groups: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    join_groups: dict[str, dict[str, list[tuple[str, str | None]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for connection in connections:
        source_info = connection.get("source") or {}
        target_info = connection.get("target") or {}
        source = _component_id(source_info)
        target = _component_id(target_info)
        if not source or not target:
            continue
        if source.endswith("_input") or target.endswith("_output"):
            continue
        source_parallel_id = (source_info.get("parallelBranchId") or "").strip()
        target_parallel_id = (target_info.get("parallelBranchId") or "").strip()
        branch_id = (source_info.get("branchId") or "").strip() or None
        if source_parallel_id:
            fork_groups[source_parallel_id][source].add(target)
        if target_parallel_id:
            join_groups[target_parallel_id][target].append((source, branch_id))

    plan = ParallelJoinPlan()
    for parallel_id, targets in join_groups.items():
        forks = fork_groups.get(parallel_id) or {}
        if not forks:
            continue

        for join_target, incoming_edges in targets.items():
            lane_candidates: list[tuple[str, str, list[tuple[str, str | None]]]] = []
            for fork_source, lane_starts in forks.items():
                lane_to_terminals: dict[str, list[tuple[str, str | None]]] = defaultdict(
                    list
                )
                for incoming_source, branch_id in incoming_edges:
                    best_lane: tuple[int, str] | None = None
                    for lane_start in lane_starts:
                        distance = _shortest_distance(
                            adjacency,
                            lane_start,
                            incoming_source,
                            stop_nodes={join_target},
                        )
                        if distance is None:
                            continue
                        candidate = (distance, lane_start)
                        if best_lane is None or candidate < best_lane:
                            best_lane = candidate
                    if best_lane is not None:
                        lane_to_terminals[best_lane[1]].append(
                            (incoming_source, branch_id)
                        )

                if len(lane_to_terminals) >= 2:
                    for lane_start, terminals in lane_to_terminals.items():
                        lane_candidates.append((fork_source, lane_start, terminals))

            if len(lane_candidates) < 2:
                continue

            # Prefer a single fork source when possible; mixed fork sources for one
            # join are ambiguous and should be handled by future validation.
            first_fork_source = lane_candidates[0][0]
            selected = [
                item for item in lane_candidates if item[0] == first_fork_source
            ]
            if len(selected) < 2:
                continue

            lanes: list[ParallelLane] = []
            for _, lane_start, terminals in selected:
                lane_key = _sanitize_node_id(lane_start)
                done_node = (
                    f"_parallel_done__{_sanitize_node_id(parallel_id)}"
                    f"__{_sanitize_node_id(join_target)}__{lane_key}"
                )
                terminal_set = frozenset(terminals)
                lanes.append(
                    ParallelLane(
                        lane_key=lane_key,
                        lane_start=lane_start,
                        done_node=done_node,
                        terminals=terminal_set,
                    )
                )
                for terminal_source, branch_id in terminal_set:
                    plan.terminal_to_done[
                        (terminal_source, join_target, branch_id or None)
                    ] = done_node

            plan.joins[(parallel_id, join_target)] = ParallelJoinSpec(
                parallel_id=parallel_id,
                fork_source=first_fork_source,
                join_target=join_target,
                lanes=tuple(sorted(lanes, key=lambda item: item.done_node)),
            )

    return plan


def collect_batch_lane_skip_routes(
    connections: list[dict],
    plan: ParallelJoinPlan,
    node_by_id: dict[str, dict],
    streaming_done_nodes: set[str],
) -> list[tuple[str, str, str]]:
    """Route a branch's ordinary entry through only the lanes it can start.

    An ordinary condition can reuse one or more heads of a marked parallel
    fork. Its reachable lanes still have to finish. Signal the existing
    completion nodes for the other lanes so the join can release.
    """
    adjacency = _build_reachability_graph(connections, node_by_id)
    routes: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for edge in connections:
        source = edge.get("source") or {}
        branch_id = (source.get("branchId") or "").strip()
        if branch_id and "@@" not in branch_id:
            routes[_component_id(source)][branch_id].append(edge)

    entry_nodes = {
        node_id for node_id, node in node_by_id.items() if node.get("type") == "jiuwen.start"
    }
    skip_routes = []
    for join in plan.joins.values():
        if node_by_id.get(join.fork_source, {}).get("type") != "jiuwen.branch":
            continue
        if any(lane.done_node in streaming_done_nodes for lane in join.lanes):
            continue

        lane_starts = {lane.lane_start for lane in join.lanes}
        for branch_id, edges in routes.get(join.fork_source, {}).items():
            if any((edge.get("source") or {}).get("parallelBranchId") for edge in edges):
                continue
            targets = {_component_id(edge.get("target") or {}) for edge in edges}
            if not targets or not targets < lane_starts:
                continue

            # An omitted lane may still get work from a selected head or
            # from a path that bypasses the fork altogether.
            stops = {join.fork_source, join.join_target}
            origins = targets | entry_nodes
            for lane in join.lanes:
                if lane.lane_start in targets:
                    continue
                can_complete = any(
                    _shortest_distance(adjacency, origin, terminal, stop_nodes=stops)
                    is not None
                    for origin in origins
                    for terminal, _ in lane.terminals
                )
                if not can_complete:
                    skip_routes.append((join.fork_source, lane.done_node, branch_id))
    return skip_routes


def collect_parallel_join_nodes(
    connections: list[dict],
    node_by_id: dict[str, dict] | None = None,
) -> frozenset[str]:
    """Return node IDs that join two or more parallel branches.

    IR marks branch convergence with ``parallelBranchId`` on the connection
    target.  The old BPMN converter inserts an inclusive gateway there; the
    openjiuwen workflow needs ``wait_for_all=True`` on the same nodes.
    """
    adjacency = _build_reachability_graph(connections, node_by_id)
    groups: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for connection in connections:
        source_info = connection.get("source") or {}
        target_info = connection.get("target") or {}
        source = _component_id(source_info)
        target = _component_id(target_info)
        parallel_id = (target_info.get("parallelBranchId") or "").strip()
        if not source or not target or not parallel_id:
            continue
        if source.endswith("_input") or target.endswith("_output"):
            continue
        if _is_reachable(adjacency, target, source):
            continue
        groups[target][parallel_id].add(source)

    join_nodes: set[str] = set()
    for target, parallel_groups in groups.items():
        for sources in parallel_groups.values():
            if len(sources) >= 2:
                join_nodes.add(target)
    return frozenset(join_nodes)

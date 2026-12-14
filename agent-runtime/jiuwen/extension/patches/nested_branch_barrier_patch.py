# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Fix barrier deadlock when nested branch nodes sit between a conditional
branch target and a ``wait_for_all`` node's predecessors.

Must be applied *after* ``apply_parallel_branch_grouping_patch``.
"""
# pylint: disable=protected-access

from __future__ import annotations

from collections import defaultdict, deque
from itertools import product
from typing import TYPE_CHECKING, Any

from openjiuwen.core.common.logging import workflow_logger as logger

if TYPE_CHECKING:
    from openjiuwen.core.graph.graph import PregelGraph

_NESTED_PATCH_APPLIED = False

def _compute_scc(adj: dict[str, list[str]]) -> dict[str, int]:
    visited: set[str] = set()
    order: list[str] = []
    for root in adj:
        if root in visited:
            continue
        visited.add(root)
        stack: list[tuple[str, Any]] = [(root, iter(adj.get(root, [])))]
        while stack:
            node, it = stack[-1]
            advanced = False
            for neighbor in it:
                if neighbor not in visited:
                    visited.add(neighbor)
                    stack.append((neighbor, iter(adj.get(neighbor, []))))
                    advanced = True
                    break
            if not advanced:
                order.append(node)
                stack.pop()
    radj: dict[str, list[str]] = defaultdict(list)
    for src, targets in adj.items():
        for tgt in targets:
            radj[tgt].append(src)

    comp: dict[str, int] = {}
    scc_id = 0
    for root in reversed(order):
        if root in comp:
            continue
        comp[root] = scc_id
        stack2: list[str] = [root]
        while stack2:
            node = stack2.pop()
            for neighbor in radj.get(node, []):
                if neighbor not in comp:
                    comp[neighbor] = scc_id
                    stack2.append(neighbor)
        scc_id += 1
    return comp

def _get_cyclic_nodes(self) -> set[str]:
    """按需计算并缓存环上节点（多节点 SCC 的成员及自环节点）。

    整个 compile 期间图拓扑不变，与 ``_adj_cache`` 同生命周期。
    仅缓存判环需要的集合，不保留 SCC 编号和大小；空集合也复用缓存。
    """
    cached = getattr(self, "_cyclic_nodes_cache", None)
    if cached is not None:
        return cached
    adj = getattr(self, "_adj_cache", None)
    if adj is None:
        adj = _build_adjacency_list(self)
        self._adj_cache = adj  # type: ignore[attr-defined]
    comp = _compute_scc(adj)
    sizes: dict[int, int] = defaultdict(int)
    for sid in comp.values():
        sizes[sid] += 1
    # 自环 (node -> node) 的 SCC 大小为 1，但节点确实在环上。
    # 把这类节点标记为"在环上"，避免 sizes > 1 判据漏判。
    cyclic_sccs = {sid for sid, size in sizes.items() if size > 1}
    cyclic_nodes = (
        {node for node, sid in comp.items() if sid in cyclic_sccs}
        if cyclic_sccs else set()
    )
    cyclic_nodes.update(src for src, targets in adj.items() if src in targets)
    self._cyclic_nodes_cache = cyclic_nodes  # type: ignore[attr-defined]
    return cyclic_nodes


def _build_adjacency_list(self) -> dict[str, list[str]]:
    """构建邻接表：dict[node -> [neighbors]]，覆盖所有边类型。

    覆盖三类边：
    1. 普通边 self.edges 中 src 是 str 的边
    2. list-source 边 self.edges 中 src 是 list 的边（每个子节点都映射到 tgt）
    3. 条件分支边 self.branches 中每个 router 的 _branches 的 target
    """
    adj: dict[str, list[str]] = defaultdict(list)
    # 普通边 + list-source 边
    for (src, tgt) in self.edges:
        if isinstance(tgt, str):
            if isinstance(src, str):
                adj[src].append(tgt)
            elif isinstance(src, list):
                for s in src:
                    adj[s].append(tgt)
    # 条件分支边
    for branch_node, routers in self.branches.items():
        for _name, br in routers.items():
            router = getattr(br, "condition", None)
            if router is None:
                continue
            branches = getattr(router, "_branches", None)
            if not branches:
                continue
            for b in branches:
                tgt = b.target
                if isinstance(tgt, str):
                    tgt = [tgt]
                for t in tgt or []:
                    adj[branch_node].append(t)
    return adj


def _forward_reachable_patched(self, start_node: str) -> set[str]:
    """BFS forward search: all nodes reachable from *start_node*.

    使用邻接表 O(V+E)，覆盖普通边、list-source 边、条件分支边。
    邻接表缓存在 self._adj_cache 上，整个 compile 期间图拓扑不变，可安全复用。
    结果缓存在 self._reachable_cache 上，同一 start_node 只算一次。
    """
    # 结果缓存：同一 start_node 只算一次
    result_cache = getattr(self, "_reachable_cache", None)
    if result_cache is None:
        result_cache = {}
        self._reachable_cache = result_cache  # type: ignore[attr-defined]
    if start_node in result_cache:
        return result_cache[start_node]

    # 邻接表缓存：整个 compile 期间共享
    adj = getattr(self, "_adj_cache", None)
    if adj is None:
        adj = _build_adjacency_list(self)
        self._adj_cache = adj  # type: ignore[attr-defined]

    visited: set[str] = set()
    queue: deque[str] = deque([start_node])
    while queue:
        node = queue.popleft()
        if node in visited:
            continue
        visited.add(node)
        for neighbor in adj.get(node, []):
            if neighbor not in visited:
                queue.append(neighbor)
    result_cache[start_node] = visited
    return visited


def _would_create_cycle(
    parent: dict[str, str], child: str, ancestor: str
) -> bool:
    """检查将 parent[child] = ancestor 是否会形成环。

    沿 parent 链从 ancestor 向上遍历，如果能回到 child 则会成环。
    """
    node = ancestor
    visited: set[str] = set()
    while node in parent and node not in visited:
        visited.add(node)
        node = parent[node]
        if node == child:
            return True
    return False


def _build_branch_parent_patched(self) -> dict[str, str]:
    """Map nested branch nodes to their parent branch node.

    Uses ``_forward_reachable`` to detect indirect nesting.
    赋值前检查是否会形成环（含 loop 的工作流中分支节点互相可达），
    若会成环则跳过——环拓扑中的分支不是真正的嵌套关系。
    """
    parent: dict[str, str] = {}
    nested_branch_nodes = set(self.branch_targets) | set(self.branches)
    for branch_node_id, targets in self.branch_targets.items():
        for target in targets:
            if target in nested_branch_nodes:
                if target != branch_node_id and not _would_create_cycle(
                    parent, target, branch_node_id
                ):
                    parent[target] = branch_node_id
            else:
                reachable = self._forward_reachable(target)
                for inner_bn in nested_branch_nodes:
                    # G.CTL.03：拆成 early-continue，避免单 if 布尔表达式过多
                    if inner_bn == branch_node_id or inner_bn not in reachable:
                        continue
                    if inner_bn in parent or _would_create_cycle(
                        parent, inner_bn, branch_node_id
                    ):
                        continue
                    parent[inner_bn] = branch_node_id
    return parent


def _build_condition_targets(self) -> dict[str, dict[str, set[str]]]:
    """Map ``{branch_node: {condition_id: set(targets)}}`` from branch routers."""
    out: dict[str, dict[str, set[str]]] = {}
    for branch_node, routers in self.branches.items():
        cond_map: dict[str, set[str]] = {}
        has_unidentified = False
        for _name, br in routers.items():
            router = getattr(br, "condition", None)
            if router is None:
                continue
            branches = getattr(router, "_branches", None)
            if not branches:
                continue
            for b in branches:
                cond_id = getattr(b, "branch_id", None)
                if not cond_id:
                    has_unidentified = True
                    break
                tgt = b.target
                if isinstance(tgt, str):
                    tgt = [tgt]
                cond_map.setdefault(cond_id, set()).update(tgt or [])
            if has_unidentified:
                break
        if has_unidentified or not cond_map:
            continue
        out[branch_node] = cond_map
    return out


def _always_executes(
    self,
    co: set[tuple[str, str]],
    branch_all_conds: dict[str, set[str]],
) -> bool:
    """判断前驱是否为"共行前驱"：无论涉及的分支走哪个条件，它都会执行。

    ``co`` 是该前驱可达的 ``(branch_node, cond_id)`` 集合。当 ``co`` 覆盖了
    每个涉及分支节点的**全部**条件时（典型场景：分支的多条路径在 fork 之前
    就已合流，所有并行车道对每个条件都可达），该前驱不是互斥备选，而是
    必然执行的共行前驱。

    环拓扑保护：仅在条件覆盖检查通过后按需计算环上节点。若涉及分支所在强连通分量
    含多个节点，或该节点存在自环，则判 False，回退原 OR-group 语义，
    避免环导致可达性覆盖全部条件的假象，误加闩锁造成单边路径死锁。
    DAG 中的串联分支仅有单向可达关系，不会因此触发环保护。
    同一图的多个候选和 barrier 复用环上节点集合，通过集合查询判环。
    """
    involved_branches: dict[str, set[str]] = defaultdict(set)
    for bn, cond_id in co:
        involved_branches[bn].add(cond_id)
    for bn, conds in involved_branches.items():
        all_conds = branch_all_conds.get(bn)
        if not all_conds or not all_conds <= conds:
            return False

    if not involved_branches:
        return False

    # 环拓扑保护 (SCC)：仅当 bn 所在 SCC 含多个节点或 bn 存在自环时降级。
    # DAG 中的串联分支不会因出现在上游条件目标的可达集中而被误判。
    cyclic_nodes = _get_cyclic_nodes(self)
    return involved_branches.keys().isdisjoint(cyclic_nodes)


def _classify_coexec(
    p: str,
    root_cond: dict[str, dict[str, set[str]]],
) -> str:
    """对共行前驱 p 分类：从所在 OR-group 中概念性移除后判断剩余形态。

    返回:
    - "latch": 移除后同 root 某条件仅剩 1 个成员（互斥备选退化为单元素
      AND-group）→ 必须追加单例闩锁并保留 OR 成员身份（case C）。
      p 是所在 OR-group 其余全部成员的下游（汇聚节点）时同样按 latch 处理，
      见 ``_is_convergence_pass_through``。
    - "standalone": 移除后所有条件仍剩 ≥2 成员 → 共行前驱独立成 AND-group
      并从 OR-group 中移除（意见1：避免冗余覆盖导致 join 提前触发）。
    - "noop": p 不在任何 OR-group 中（纯共行，如客户6车道的每个 done
      都是同条件多目标的共行兄弟）→ 独立成 AND-group（已被 single-condition
      分支处理，此处无需操作）。
    """
    needs_latch = False
    in_or_group = False
    for _root, cond_map in root_cond.items():
        for _cond_id, preds in cond_map.items():
            if p in preds:
                in_or_group = True
                if len(preds) == 2:
                    needs_latch = True
    if not in_or_group:
        return "noop"
    return "latch" if needs_latch else "standalone"


def _is_upstream_without_cycles(
    graph: "PregelGraph", start: str, p: str, barrier: str
) -> bool:
    """判断 p 是否为 start 的下游，路径不经过环上节点，也不经过 barrier。

    ``_forward_reachable`` 会遍历回边和条件边，经回边或经 barrier 下游的
    连线得到的可达是假可达。这里把环上节点和 barrier 当作叶子，不再向外
    扩展。
    """
    adj = getattr(graph, "_adj_cache", None)
    if adj is None:
        adj = _build_adjacency_list(graph)
        graph._adj_cache = adj  # type: ignore[attr-defined]
    cyclic_nodes = _get_cyclic_nodes(graph)
    visited: set[str] = {start}
    queue: deque[str] = deque([start])
    while queue:
        for nxt in adj.get(queue.popleft(), []):
            if nxt == p:
                return True
            if nxt in visited or nxt == barrier or nxt in cyclic_nodes:
                continue
            visited.add(nxt)
            queue.append(nxt)
    return False


def _is_convergence_pass_through(
    graph: "PregelGraph", p: str, or_groups: list[set[str]], barrier: str
) -> bool:
    """判断共行前驱 p 是否为其所在 OR-group 的汇聚节点。

    典型场景：循环的轮末节点同时等待 ``_loop_exit`` 和若干业务末端，而业务
    末端本身也连到 ``_loop_exit``；直达循环出口的条件连线只经过
    ``_loop_exit``。``_loop_exit`` 因而从各分支的全部条件可达，会被判为共行
    前驱，但它并不是与业务末端并行的兄弟节点：业务末端到达后它随后才到，
    直达出口路径上它又单独到达。若把它按 standalone 移出 OR-group，直达出口
    路径下剩余的 OR-group 永不满足，轮末节点不触发，break 判断被整体跳过。

    只要求“是任一其他前驱的下游”并不够：共行链路 ``done_a -> done_b`` 中
    ``done_b`` 也是 ``done_a`` 的下游，但同组的互斥兄弟并不是它的上游。给它
    加闩锁后，它能单独满足 OR-group，join 会在互斥分支结束前触发。因此要求
    p 所在的每个 OR-group 中，其余成员全部位于 p 的上游：这些成员到达后 p
    随后才到，直达路径上 p 又单独到达，“p 到达”足以代表该组。
    """
    owner_groups = [group for group in or_groups if p in group]
    if not owner_groups:
        return False
    for group in owner_groups:
        for q in group:
            if q != p and not _is_upstream_without_cycles(graph, q, p, barrier):
                return False
    return True


def _build_or_groups(
    cond_bucket: dict[tuple[str, str], set[str]],
    remove_preds: set[str],
    graph: "PregelGraph",
) -> list[set[str]]:
    """按分支节点组装 OR-group（互斥备选：任一到达即满足该组）。

    只有**同一分支节点**的不同条件才互斥，其条件桶之间取或。不能把 root 名下
    所有分支节点的条件桶一并合并：root 下还会 hoist 上下游串联的其他分支节点
    的条件（一条路径上依次经过），这些条件对前驱没有区分度、并不互斥，按 root
    合并会把共行的前驱（如并行车道的 done 节点）变成"任一到达即放行"，导致
    汇聚节点提前触发。
    每个条件桶是该条件命中时都会执行的共行前驱（合取），桶之间取或即 DNF
    ``(d1 ∧ d2) ∨ X``；BarrierChannel 需要 CNF，故对各条件桶做笛卡尔积得到
    ``(d1 ∨ X) ∧ (d2 ∨ X)``。若直接对所有桶求并集，同一条件下的共行车道会退化
    为"任一到达即放行"：汇聚在第一条车道完成时触发，后续车道到达时再次武装。
    内容相同的条件桶（如 if/elif 路由到同一目标）先去重，再参与笛卡尔积。
    环上的分支节点退回并集语义：回边会让前驱从该分支的全部条件"可达"，
    条件桶内容不可信，按合取处理会互锁（与 ``_always_executes`` 的环保护一致）。
    判环按需进行：只有某个桶含多个成员（需要区分合取/并集）时才计算环上节点，
    各桶均为单元素时笛卡尔积与并集等价，纯互斥前驱不触发 SCC。
    嵌套分支与其父分支的条件桶有公共成员时并为一组，保留嵌套互斥备选的
    OR 语义（只走一条分支路径时汇聚节点才能触发）。
    """
    buckets_by_bn: dict[str, list[set[str]]] = defaultdict(list)
    for (bn, _cond_id), preds in cond_bucket.items():
        bucket = preds - remove_preds
        if bucket:
            buckets_by_bn[bn].append(bucket)
    or_groups: list[set[str]] = []
    for bn in sorted(buckets_by_bn):
        unique_buckets: list[frozenset[str]] = []
        for bucket in buckets_by_bn[bn]:
            if frozenset(bucket) not in unique_buckets:
                unique_buckets.append(frozenset(bucket))
        multi_member = any(len(bucket) >= 2 for bucket in unique_buckets)
        if not multi_member and len(unique_buckets) < 2:
            # 单个单元素桶：成员各自成 AND-group（见调用方兜底）
            continue
        if multi_member and bn in _get_cyclic_nodes(graph):
            new_groups = [set().union(*unique_buckets)]
        elif len(unique_buckets) < 2:
            # 单桶多成员且不在环上：桶内前驱共行（合取），各自成 AND-group
            continue
        else:
            seen_groups: set[frozenset[str]] = set()
            new_groups = []
            for combo in product(*unique_buckets):
                group = frozenset(combo)
                if group not in seen_groups:
                    seen_groups.add(group)
                    new_groups.append(set(group))
        # 跨组合并只针对其他分支节点（嵌套分支与其父分支）的组；同一分支节点
        # 笛卡尔积得到的各组之间不能合并，否则经公共的 default 前驱又并回并集。
        absorbed: set[int] = set()
        merged_groups: list[set[str]] = []
        for group in new_groups:
            merged = set(group)
            for idx, existing in enumerate(or_groups):
                if existing & merged:
                    merged |= existing
                    absorbed.add(idx)
            merged_groups.append(merged)
        or_groups = [
            g for idx, g in enumerate(or_groups) if idx not in absorbed
        ]
        for merged in merged_groups:
            if merged not in or_groups:
                or_groups.append(merged)
    return or_groups


def _resolve_barrier_groups_nested_patched(
    self, target_id: str, source_list: list[set[str]]
) -> list[set[str]]:
    """CNF OR-group resolution with nested-branch awareness.

    Fixes:
    - Uses patched ``_forward_reachable`` (traverses conditional edges).
    - Allows ``len(co) >= 1`` instead of ``== 1`` for ownership classification.
    - Uses patched ``_build_branch_parent`` (detects indirect nesting).
    - Co-executing predecessors (reachable from ALL conditions of every
      involved branch) are identified; a singleton AND-group latch is appended
      ONLY when removing the predecessor would degenerate its OR-group's
      exclusive siblings into a single-member AND-group (case C). When
      exclusive siblings remain ≥2 after removal, no latch is added—the
      OR-group already guarantees exclusive alternatives can trigger the join
      alone, and a latch would redundantly cover the OR-group in CNF, firing
      the join on the co-executing predecessor's arrival before exclusive
      siblings finish (truncating their stream output).
    - Cycle topology guard: if an involved branch node belongs to an SCC
      with multiple nodes or has a self-loop, the predecessor is classified
      as exclusive (OR-group only), avoiding spurious latches that deadlock
      single-path executions. Serial branches in a DAG do not trigger this
      guard merely because they are reachable from upstream condition targets.
    - Nested-branch pruning: a predecessor reachable from ALL conditions of a
      nested branch runs whichever condition is taken, so its ownership of
      that branch's conditions is dropped before hoisting. Otherwise the
      root's condition count is inflated and co-executing predecessors merge
      into one OR-group, letting the join fire after only one lane finished.
      Root branches keep their ownership (case C latch semantics unchanged),
      and a nested branch on a cycle keeps its ownership too: a back edge can
      make a predecessor look reachable from every condition while only one
      path runs it, and pruning would bypass the cycle guard in
      ``_always_executes`` (latch on an exclusive predecessor => deadlock).
    - OR-group scope: only condition buckets of the SAME branch node are
      merged (see ``_build_or_groups``). The root also owns conditions of
      serially stacked branch nodes lying on one path; they do not
      distinguish the predecessors, so merging by root turned co-executing
      lane-done nodes into one OR-group and the join fired after the first
      lane finished.
    """
    if not self.branch_targets or not source_list:
        return source_list

    cond_targets = _build_condition_targets(self)

    all_predecessors: set[str] = set()
    for g in source_list:
        all_predecessors |= g

    reachable_cond: dict[tuple[str, str, str], set[str]] = {}
    for bn, cond_map in cond_targets.items():
        for cond_id, targets in cond_map.items():
            for t in targets:
                reachable_cond[(bn, cond_id, t)] = self._forward_reachable(t)

    reachable_legacy: dict[tuple[str, str], set[str]] = {}
    for bn, targets in self.branch_targets.items():
        if bn in cond_targets:
            continue
        for t in targets:
            reachable_legacy[(bn, t)] = self._forward_reachable(t)

    cond_owned: dict[str, set[tuple[str, str]]] = defaultdict(set)
    legacy_owned: dict[str, set[str]] = defaultdict(set)
    for p in all_predecessors:
        for (bn, cond_id, t), nodes in reachable_cond.items():
            if p in nodes:
                cond_owned[p].add((bn, cond_id))
        for (bn, t), nodes in reachable_legacy.items():
            if p in nodes:
                legacy_owned[p].add(bn)

    branch_all_conds: dict[str, set[str]] = {
        bn: set(cond_map.keys()) for bn, cond_map in cond_targets.items()
    }
    # 嵌套分支剪枝：前驱若被某个嵌套分支的全部条件覆盖，说明无论该分支走哪个
    # 条件前驱都会执行，该分支的条件对前驱没有区分度。若保留，hoist 到 root 后
    # 会使 root 名下的条件数虚增为多个（与条件名是否重名无关），进而把本应
    # 各自成 AND-group 的共行前驱误合并为 OR-group。
    # 仅剪枝嵌套分支（根分支保持不变，兼容 case C 闩锁语义），且剪枝后必须仍有归属。
    # 环上的嵌套分支不参与剪枝：回边会让前驱看起来从该分支的全部条件可达，实际
    # 只有一条路径会执行它。剪掉归属后 _always_executes 看不到环上的分支，环保护
    # 失效，互斥前驱会被误判为共行前驱并追加闩锁，导致 join 永不触发。
    branch_parent = _build_branch_parent_patched(self)
    cyclic_nodes: set[str] | None = None  # 仅在出现剪枝候选时按需计算
    for p in all_predecessors:
        co = cond_owned.get(p, set())
        conds_by_bn: dict[str, set[str]] = defaultdict(set)
        for bn, cond_id in co:
            conds_by_bn[bn].add(cond_id)
        pruned: set[str] = set()
        for bn, conds in conds_by_bn.items():
            # G.EXP.04：判断条件较多，用显式循环代替推导式
            if self._branch_root(bn, branch_parent) == bn:
                continue
            if not branch_all_conds.get(bn, set()) <= conds:
                continue
            pruned.add(bn)
        if not pruned:
            continue
        if cyclic_nodes is None:
            cyclic_nodes = _get_cyclic_nodes(self)
        pruned -= cyclic_nodes
        if not pruned:
            continue
        keep = {(bn, cond_id) for bn, cond_id in co if bn not in pruned}
        if keep:
            cond_owned[p] = keep
    # Level 2 fix: len(co) >= 1 (not just == 1)
    cond_bucket: dict[tuple[str, str], set[str]] = defaultdict(set)
    cond_preds: set[str] = set()
    legacy_bucket: dict[str, set[str]] = defaultdict(set)
    standalone: list[set[str]] = []
    coexec_candidates: set[str] = set()  # 共行前驱候选，待 root_cond 合并后分类
    for p in all_predecessors:
        co = cond_owned.get(p, set())
        lo = legacy_owned.get(p, set())
        if co and not lo:
            if _always_executes(self, co, branch_all_conds):
                coexec_candidates.add(p)
            cond_preds.add(p)
            for (bn, cond_id) in co:
                cond_bucket[(bn, cond_id)].add(p)
        elif lo and not co:
            for bn in lo:
                legacy_bucket[bn].add(p)
        else:
            standalone.append({p})

    # Level 3 fix: hoist nested branches to root via reachability.
    # root_cond 只用于共行前驱分类；OR-group 的合并范围见 _build_or_groups。
    root_cond: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for (bn, cond_id), preds in cond_bucket.items():
        root = self._branch_root(bn, branch_parent)
        root_cond[root][cond_id] |= preds
    root_legacy: dict[str, set[str]] = defaultdict(set)
    for bn, preds in legacy_bucket.items():
        root = self._branch_root(bn, branch_parent)
        root_legacy[root] |= preds

    # 分类共行前驱：决定从 OR-group 移除 / 追加闩锁 / 不操作
    latch_preds: set[str] = set()      # 保留 OR 成员 + 追加单例闩锁
    remove_preds: set[str] = set()    # 从 OR-group 移除，独立成 AND-group
    # 未移除任何前驱时的 OR-group：判断共行前驱是否为其所在组的汇聚节点
    or_groups = _build_or_groups(cond_bucket, set(), self)
    for p in coexec_candidates:
        kind = _classify_coexec(p, root_cond)
        # 汇聚节点（所在 OR-group 其余成员的下游，如循环的 _loop_exit）不是
        # 并行的共行兄弟：保留 OR 成员身份，否则直达汇聚节点的路径下
        # OR-group 永不满足。
        if kind == "standalone" and _is_convergence_pass_through(
            self, p, or_groups, target_id
        ):
            kind = "latch"
        if kind == "latch":
            latch_preds.add(p)
        elif kind == "standalone":
            remove_preds.add(p)

    result: list[set[str]] = []
    in_or_group: set[str] = set()
    for group in _build_or_groups(cond_bucket, remove_preds, self):
        result.append(group)
        in_or_group |= group
    # 未落入任何 OR-group 的条件前驱（含共行兄弟）：各自成 AND-group
    for p in sorted(cond_preds - in_or_group - remove_preds):
        result.append({p})
    for _root, preds in root_legacy.items():
        if preds:
            result.append(preds)
    for s in standalone:
        result.append(s)
    # 共行前驱独立 AND-group（意见1：移出 OR-group 避免冗余覆盖提前触发）
    for p in remove_preds:
        result.append({p})
    # 共行前驱单例闩锁（case C：保留 OR 成员 + 追加闩锁防迟到重武装）
    for p in latch_preds:
        singleton = {p}
        if singleton not in result:
            result.append(singleton)
    return result if result else source_list


def _branch_root_patched(
    branch_node_id: str, branch_parent: dict[str, str]
) -> str:
    """带环检测的 _branch_root，防止 parent dict 含环时死循环。

    原始 _branch_root 假设 parent 是一棵树（无环），但含 loop 的
    工作流中 _build_branch_parent_patched 可能产生环（已被 B 方案
    源头修复），此为兜底防护。
    """
    root = branch_node_id
    visited: set[str] = set()
    while root in branch_parent and root not in visited:
        visited.add(root)
        root = branch_parent[root]
    return root


_original_forward_reachable: Any = None
_original_resolve_barrier_groups: Any = None
_original_build_branch_parent: Any = None
_original_branch_root: Any = None


def apply_nested_branch_barrier_patch() -> bool:
    """Monkey-patch ``PregelGraph`` for nested-branch barrier fix.

    Must be called *after* ``apply_parallel_branch_grouping_patch``.
    """
    global _NESTED_PATCH_APPLIED
    global _original_forward_reachable, _original_resolve_barrier_groups
    global _original_build_branch_parent, _original_branch_root

    if _NESTED_PATCH_APPLIED:
        return False

    from openjiuwen.core.graph.graph import PregelGraph

    _original_forward_reachable = PregelGraph._forward_reachable
    _original_resolve_barrier_groups = PregelGraph._resolve_barrier_groups
    _original_build_branch_parent = PregelGraph._build_branch_parent
    _original_branch_root = PregelGraph._branch_root

    PregelGraph._forward_reachable = _forward_reachable_patched  # type: ignore[assignment]
    PregelGraph._resolve_barrier_groups = _resolve_barrier_groups_nested_patched  # type: ignore[assignment]
    PregelGraph._build_branch_parent = _build_branch_parent_patched  # type: ignore[assignment]
    PregelGraph._branch_root = staticmethod(_branch_root_patched)  # type: ignore[assignment]

    _NESTED_PATCH_APPLIED = True
    logger.info("nested_branch_barrier_patch applied")
    return True

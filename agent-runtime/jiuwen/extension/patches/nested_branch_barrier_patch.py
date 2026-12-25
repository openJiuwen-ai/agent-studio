# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.
"""Fix barrier deadlock when nested branch nodes sit between a conditional
branch target and a ``wait_for_all`` node's predecessors.

Must be applied *after* ``apply_parallel_branch_grouping_patch``.
"""
# pylint: disable=protected-access

from __future__ import annotations

import asyncio
import inspect
import itertools
import threading

from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.common.logging import workflow_logger as logger
from openjiuwen.core.graph.pregel.base import BarrierMessage
from openjiuwen.core.graph.pregel.channels import BarrierChannel
from openjiuwen.core.workflow.components.component import WorkflowComponent

if TYPE_CHECKING:
    from openjiuwen.core.graph.graph import PregelGraph

_NESTED_PATCH_APPLIED = False

_COND_REPORTER_PREFIX = "_cond_reporter__"

# 嵌套菱形笛卡尔配对允许生成的 CNF 子句数上限。DNF→CNF 的全组合展开子句数
# 为 ∏|route|，在深层级联嵌套（n 个桶、每桶多前驱）上会指数膨胀；超过上限
# 时告警并回退到 base 的单 AND 组（宁可放弃配对升级，也不拖垮编译期）。
_MAX_DIAMOND_CNF_GROUPS = 256


def _bug_fix_log(msg: str, *args) -> None:
    """诊断日志（grep '[bug-fix]'）：定位条件感知动态 barrier 的构建情况。

    用 INFO 级（workflow_logger 是 LazyLogger，经 LogManager 代理，DEBUG 级不经
    标准 logging.propagate 传播，caplog 捕获不到；INFO 级可被 caplog 捕获用于
    端到端回归断言）。生产可经日志后端配置将 workflow logger 调到 WARNING 过滤
    本诊断日志（消息带 [bug-fix] 前缀，便于精确过滤）。
    """
    try:
        logger.info("[bug-fix] " + msg, *args)
    except Exception:
        # 日志失败不得影响编译/执行主路径；best-effort，故意吞不向上抛。
        pass


def _sanitize_barrier_id(value: str) -> str:
    # 无碰撞 ASCII 清洗：仅保留 ASCII 字母数字 [0-9a-zA-Z]，其余字符（含
    # 下划线、中文、全角、emoji）映射为 "_" + hex + "_"（带终止符转义，如
    # 下划线→ _5f_，全角"，"→ _ff0c_，emoji→ _1f600_，中文"路"→ _8def_）。
    # ch.isalnum() 对中文/全角也返回 True，会原样携带非 ASCII（节点 id 若用于
    # checkpoint 键/路径/追踪可能出问题），故用 ch.isascii() and ch.isalnum()
    # 真正落实"仅 ASCII 字母数字保留"。
    # 终止符 "_" 使转义序列有明确边界，任何多字符序列不歧义；转义序列首尾是
    # "_"，字段分隔符 "__" 不会出现在单个转义序列内部（hex 不含 "_"），故
    # join-a 与 join_a 清洗后不同，不碰撞（碰撞时第二个 reporter 不 add_node/
    # add_edge 但 reporter_to_cond 已建映射 → 该条件播报永不达 join → 死锁）。
    s = value or ""
    out = []
    for ch in s:
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append(f"_{ord(ch):x}_")
    result = "".join(out)
    return result or "unknown"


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


def _build_regular_adjacency_list(self) -> dict[str, list[str]]:
    """构建仅含普通边（不含条件分支边）的邻接表。"""
    regular: dict[str, list[str]] = defaultdict(list)
    for (src, tgt) in self.edges:
        if not isinstance(tgt, str):
            continue
        if isinstance(src, str):
            regular[src].append(tgt)
        elif isinstance(src, list):
            for s in src:
                regular[s].append(tgt)
    return regular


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


def _forward_reachable_bounded(
    self, start_node: str, stop_at: str | None = None
) -> set[str]:
    """前向 BFS，可穿越条件分支边，但在 ``stop_at`` 节点处停止扩展。

    判定前驱属于哪条互斥臂时，只关心它"能否到达汇聚点 stop_at"，绝不能
    越过汇聚点继续向下——否则一条臂的前驱会经由汇聚点"污染"到另一条臂
    的可达集合（嵌套菱形里 B-default 的 DD 会经汇聚点 X 变得从 B-if 也
    可达，从而抹掉互斥签名）。
    """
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
        if stop_at is not None and node == stop_at:
            continue
        for neighbor in adj.get(node, []):
            if neighbor not in visited:
                queue.append(neighbor)
    return visited


def _bounded_reach_has_cycle(
    self, start_node: str, stop_at: str | None = None
) -> bool:
    """检测从 ``start_node`` 出发、在 ``stop_at`` 截断的前向区域内是否含环。

    邻接表对判定分支节点**无条件展开全部臂**。无环图里从某条件目标出发不可
    能逆流回到上游分支节点；但含 Loop 回边时，有界 BFS 会沿回边绕回某个判定
    分支，再沿其另一臂漏出，把本不可达的前驱纳入 arm_reach，污染互斥/共行
    签名（与 ``_always_executes`` / ``_build_branch_parent_patched`` 面临的
    环拓扑问题同源）。

    用迭代 DFS 的灰/黑染色判定有向回边：邻居落在 gray 集合（当前 DFS 栈上）
    即存在环。``stop_at`` 节点视为叶子不再扩展，与有界可达的截断口径一致。
    """
    adj = getattr(self, "_adj_cache", None)
    if adj is None:
        adj = _build_adjacency_list(self)
        self._adj_cache = adj  # type: ignore[attr-defined]

    gray: set[str] = {start_node}
    black: set[str] = set()
    order: list[str] = [start_node]
    indices: list[int] = [0]

    def _neighbors_of(node: str) -> list[str]:
        if stop_at is not None and node == stop_at:
            return []
        return adj.get(node, [])

    while order:
        node = order[-1]
        neighbors = _neighbors_of(node)
        index = indices[-1]
        if index < len(neighbors):
            nxt = neighbors[index]
            indices[-1] = index + 1
            if nxt in gray:
                return True
            if nxt in black:
                continue
            gray.add(nxt)
            order.append(nxt)
            indices.append(0)
        else:
            gray.discard(node)
            black.add(node)
            order.pop()
            indices.pop()
    return False


def _bounded_region_has_polluting_cycle(
    self, target_id: str, cond_targets: dict[str, dict[str, set[str]]]
) -> bool:
    """任一判定臂起点（含 legacy 分支目标）在汇聚点截断区域内可达环 => 该汇聚
    点的臂可达签名可能被 loop 回边污染，嵌套菱形配对不可信。"""
    starts: list[str] = []
    for cmap in cond_targets.values():
        for targets in cmap.values():
            starts.extend(targets)
    for bn, targets in self.branch_targets.items():
        if bn in cond_targets:
            continue
        starts.extend(targets)
    return any(
        _bounded_reach_has_cycle(self, start, target_id) for start in starts
    )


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


def _compute_route_signatures(
    self, target_id: str, source_list: list[set[str]]
) -> tuple[
    list[tuple[frozenset, list[str]]],
    list[str],
    dict[str, set[str]],
]:
    """按"有界可达路径签名"把直接前驱分桶。

    返回 ``(routes, shared, pred_multi_arm)``：

    - ``routes``：每项为 ``(signature, predecessors)``。``signature`` 是
      ``frozenset[(branch_node, arm)]``——前驱在这些判定分支上**恰好**只从
      单臂可达；同一签名的多个前驱是同一条执行路径上的 co-executing 前驱
      （需要全部完成）。
    - ``shared``：不受任何判定分支约束的前驱（必经/共享节点，签名为空集）。
    - ``pred_multi_arm``：``p -> {该前驱在其上多臂可达的判定分支}``。多臂
      可达分两种，不能一概归 shared：分支本身只存活于外层某单臂内时是良性
      的（如真菱形 lane 头 P 的两臂都到 D1，而 P 只在 B-if 臂内）；只有在
      **贯穿全部路由的外层锚点**上多臂可达，才是汇合后的共行前驱。条件4
      据此外层锚点裁决，排除共行拓扑。

    有界 BFS 在汇聚点 ``target_id`` 处截断，避免一条臂的前驱经汇聚点污染
    另一条臂的可达集合。
    """
    cond_targets = _build_condition_targets(self)

    arm_reach: list[tuple[str, str, set[str]]] = []
    # 每个「真」判定分支（带 router 条件）的各臂可达集合，用于判定一个分支
    # 节点是否被外层判定的某条单臂支配（inner branch）。
    cond_arm_reach: dict[str, list[set[str]]] = defaultdict(list)
    for bn, cmap in cond_targets.items():
        for cond_id, targets in cmap.items():
            reach: set[str] = set()
            for t in targets:
                reach |= _forward_reachable_bounded(self, t, target_id)
            arm_reach.append((bn, cond_id, reach))
            cond_arm_reach[bn].append(reach)
    for bn, targets in self.branch_targets.items():
        if bn in cond_targets:
            continue
        for t in targets:
            arm_reach.append(
                (bn, f"__target__:{t}", _forward_reachable_bounded(self, t, target_id))
            )

    # inner branch：该分支节点本身只从某个外层判定的**恰好一条臂**可达，即它
    # 被约束在该外层单臂内部。lane 头分支（真菱形的 P/Q，只存活于 B-if）是
    # inner；汇合点之后的分支（外层两臂都可达 Y，Y 再分叉）不是 inner。
    branch_node_ids = set(self.branches.keys())
    inner_branches: set[str] = set()
    for outer_arms in cond_arm_reach.values():
        if len(outer_arms) < 2:
            continue
        for bn in branch_node_ids:
            containing = sum(1 for reach in outer_arms if bn in reach)
            if containing == 1:
                inner_branches.add(bn)

    all_predecessors: set[str] = set()
    for g in source_list:
        all_predecessors |= g

    buckets: dict[frozenset, set[str]] = defaultdict(set)
    # 前驱 -> 在哪些判定分支上多臂可达（不论该分支是否 inner）。
    pred_multi_arm: dict[str, set[str]] = defaultdict(set)
    # 前驱 -> 在哪些「非 inner」判定分支上多臂可达。在非 inner 分支上多臂
    # 可达意味着它是外层多臂汇合后的共行节点（如 S/U 经汇合点 Y 对外层 X
    # 两臂都可达），必须归 shared；而在 inner 分支（lane 头 P）上多臂可达是
    # 良性的，该分支整体只活在某外层单臂内，不影响外层互斥性。
    shared_candidates: set[str] = set()
    for p in all_predecessors:
        arms_per_branch: dict[str, set[str]] = defaultdict(set)
        for bn, arm, reach in arm_reach:
            if p in reach:
                arms_per_branch[bn].add(arm)
        for bn, arms in arms_per_branch.items():
            if len(arms) >= 2:
                pred_multi_arm[p].add(bn)
                if bn not in inner_branches:
                    shared_candidates.add(p)
        signature = frozenset(
            (bn, next(iter(arms)))
            for bn, arms in arms_per_branch.items()
            if len(arms) == 1
        )
        buckets[signature].add(p)

    # 两类 shared：签名为空集（不受任何判定约束的必经节点），以及在非 inner
    # 分支上多臂可达的汇合后共行前驱（从各签名桶中剔除）。
    shared_preds = set(buckets.pop(frozenset(), set())) | shared_candidates
    routes = [
        (sig, sorted(preds - shared_candidates))
        for sig, preds in buckets.items()
        if preds - shared_candidates
    ]
    return routes, sorted(shared_preds), pred_multi_arm


def _resolve_barrier_groups_hybrid(
    self, target_id: str, source_list: list[set[str]]
) -> list[set[str]]:
    """在既有 co-exec/latch 解析之上，叠加嵌套菱形的笛卡尔配对。

    绝大多数拓扑（普通并行 fork、单判定多臂汇聚、共行前驱 latch/standalone、
    同一外层臂内的嵌套分叉、环拓扑回退等）继续走
    :func:`_resolve_barrier_groups_nested_patched` 的成熟结论；只有当下面
    **全部**条件成立时，才判定为嵌套菱形并用笛卡尔积展开，以修复"外层一臂
    内并行 lane 与另一外层互斥直达臂共享汇聚"导致的重复执行/死锁：

    1. 至少识别出 2 条非空执行路径（签名不同的前驱桶）；
    2. 其中至少一条路径含 ≥2 个 co-executing 前驱（某外层臂内部并行 fork
       的多个 lane done）；
    3. 不存在 ``shared`` 前驱——排除汇合后共行前驱、部分条件覆盖（如 2/3
       出口汇聚）、case-C latch、环污染等应由既有逻辑处理的拓扑；
    4. 至少存在**同一个判定分支节点（外层互斥锚点）**，使全部路径在该节点
       上绑定的臂构成**臂↔路径一一对应**（``len(arms) == route_count``，每条
       路径恰好一个互不相同的臂）。这条是嵌套菱形区别于"同一外层臂内的嵌套
       分叉"的关键：菱形的并行 lane 在外层分支的 if 臂、直达前驱在 default
       臂；而同臂内的嵌套分叉（如 ir13：default 臂既扇出内层分支又扇出并行
       节点）各前驱在外层分支上同属一臂，没有贯穿全部路由的互斥锚点，必须
       回退 base 按分支桶组装（ir13 为 ``[{D1, D2}, {E1}, {E2}]``，即等待
       ``(D1 或 D2) ∧ E1 ∧ E2``），不能把桶做笛卡尔配对。
       仅要求 ``len(arms) >= 2`` 并不够：若 route_count 多于锚点臂数（如外层
       if 臂内既有并行 fork 又有内层判断产生额外子路由、default 臂直达），共
       享同一外层臂的子路由彼此并不互斥，全笛卡尔积会让汇聚点被部分前驱提前
       满足——因此必须严格一一对应。

    满足时 DNF ``(routeA: p1 ∧ p2) ∨ (routeB: q)`` 展开为 CNF
    ``[{p1,q},{p2,q}]``：任一外层路径完成都恰好满足全部 OR 组一次。
    """
    base = _resolve_barrier_groups_nested_patched(self, target_id, source_list)
    if not self.branch_targets or not source_list:
        return base

    # 环拓扑保护（走读意见）：含 Loop 回边时，有界 BFS 会沿回边绕回判定分支、
    # 再沿另一臂漏出，污染 arm_reach / inner_branches / shared 的判定，可能把
    # 共行前驱误判为互斥路由（或反之），让嵌套菱形条件被错误满足并生成不安全
    # 的笛卡尔配对。检测到任一判定臂起点在汇聚点截断区域内可达环时，整体回退
    # 到 base 的成熟结论（与 _always_executes / _build_branch_parent_patched
    # 的环保护口径一致），绝不升级配对。
    if _bounded_region_has_polluting_cycle(
        self, target_id, _build_condition_targets(self)
    ):
        return base

    routes, shared, pred_multi_arm = _compute_route_signatures(
        self, target_id, source_list
    )

    # 条件 1、2、3
    if len(routes) < 2 or shared or not any(len(preds) >= 2 for _, preds in routes):
        return base

    # 条件 4：存在**同一个分支节点（外层互斥锚点）贯穿全部路径**，这些路径
    # 在该节点上绑定彼此不同的臂，且**没有任何前驱在该锚点上多臂可达**。
    #
    # 「贯穿全部路径 + 锚点对所有前驱都是干净单臂」缺一不可：
    # - 真菱形（外层 B：if 臂内部并行 fork、default 臂直达汇聚）：D1/D2 的
    #   签名都锚定 B-if，直达前驱 DD 锚定 B-default，且三者在 B 上都只单臂
    #   可达（D1 虽在 lane 头 P 的两臂可达，但 P 只存活于 B-if 内，与 B 锚
    #   点无关）—— B 是干净锚点，展开为笛卡尔配对；
    # - 同一外层臂内的内层分叉（ir13）：D1/D2/E1/E2 在外层 B 上同属
    #   B-default（单臂），内层判定 I 只出现在 D1/D2 两条路由、并不贯穿
    #   E1/E2 所在的并行桶 —— 没有贯穿全部路由的互斥锚点，回退 base；
    # - 汇合后共行前驱（外层 X 两臂先合流到 Y，Y 再分叉 S/U）：S/U 经汇合
    #   点 Y 对 X 两臂都可达（在 X 上多臂可达，记于 pred_multi_arm）。一旦
    #   X 作为贯穿各桶的锚点，就会因存在「在 X 上多臂可达」的共行前驱而不
    #   干净，判定不成立 —— 共行前驱绝不参与笛卡尔配对，交回 base 处理。
    route_count = len(routes)
    all_preds = {p for _sig, preds in routes for p in preds}
    arms_by_branch: dict[str, set[str]] = defaultdict(set)
    routes_seen_by_branch: dict[str, set[int]] = defaultdict(set)
    # branch -> arm -> 绑定到该 (branch, arm) 的路由集合。嵌套菱形要求每条
    # 路由在锚点上占用一个**互不相同**的臂（臂↔路由一一对应）；若两条路由
    # 共享同一锚点臂，它们其实同属一条外层激活路径、并不互斥，不得配对。
    arm_routes_by_branch: dict[str, dict[str, set[int]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for route_index, (signature, _preds) in enumerate(routes):
        for bn, arm in signature:
            arms_by_branch[bn].add(arm)
            routes_seen_by_branch[bn].add(route_index)
            arm_routes_by_branch[bn][arm].add(route_index)

    def _anchor_is_clean(bn: str) -> bool:
        # 锚点 bn 必须对每一个前驱都是「恰从单臂可达」：任何前驱在 bn 上多
        # 臂可达，说明它是 bn 两臂汇合后的共行节点，配对会让 wait_for_all
        # 在该前驱先到的路径上被提前满足。
        return all(bn not in pred_multi_arm.get(p, ()) for p in all_preds)

    def _arms_match_routes_one_to_one(bn: str) -> bool:
        # 锚点贯穿全部路由（上面已校验），且不同臂数恰为路由数、每个臂只被
        # 一条路由绑定——这两点合起来保证臂与路由是双射，所有路由才两两互斥。
        arm_map = arm_routes_by_branch.get(bn, {})
        return (
            len(arms_by_branch[bn]) == route_count
            and all(len(owners) == 1 for owners in arm_map.values())
        )

    is_nested_diamond = any(
        len(routes_seen_by_branch[bn]) == route_count
        and _arms_match_routes_one_to_one(bn)
        and _anchor_is_clean(bn)
        for bn in arms_by_branch
    )
    if not is_nested_diamond:
        return base

    # 规模护栏：全组合展开的子句数为各路由桶大小的乘积，深层嵌套下指数
    # 膨胀。超过上限时放弃配对，回退 base 的成熟结论，避免编译期 CPU/内存
    # 被海量 CNF 组拖垮。
    combo_count = 1
    for _sig, preds in routes:
        combo_count *= len(preds)
        if combo_count > _MAX_DIAMOND_CNF_GROUPS:
            logger.warning(
                "nested-diamond CNF expansion at target %s yields %s groups "
                "(> %s cap); fallback to base barrier groups",
                target_id,
                combo_count,
                _MAX_DIAMOND_CNF_GROUPS,
            )
            return base

    result: list[set[str]] = []
    for combo in itertools.product(*[preds for _sig, preds in routes]):
        result.append(set(combo))
    return result if result else base


def _is_upstream_without_cycles(
    graph: "PregelGraph", start: str, p: str, barrier: str
) -> bool:
    """判断 p 是否为 start 的下游，路径不经过环上节点，也不经过 barrier。

    ``_forward_reachable`` 会遍历回边和条件边，经回边或经 barrier 下游的
    连线得到的可达是假可达。这里把环上节点和 barrier 当作叶子，不再向外
    扩展。

    从分支节点扩展时只走普通边，与 ``_pred_covers`` 口径一致：条件边在
    运行时只会走其中一条臂，经下游分支未确定的条件臂得到的"可达"是假
    上游，不能据此把共行前驱判成汇聚直通并加闩锁。
    """
    adj = getattr(graph, "_adj_cache", None)
    if adj is None:
        adj = _build_adjacency_list(graph)
        graph._adj_cache = adj  # type: ignore[attr-defined]
    regular_adj = getattr(graph, "_regular_adj_cache", None)
    if regular_adj is None:
        regular_adj = _build_regular_adjacency_list(graph)
        graph._regular_adj_cache = regular_adj  # type: ignore[attr-defined]
    branch_nodes = set(graph.branches.keys())
    cyclic_nodes = _get_cyclic_nodes(graph)
    visited: set[str] = {start}
    queue: deque[str] = deque([start])
    while queue:
        node = queue.popleft()
        neighbors = (
            regular_adj.get(node, [])
            if node in branch_nodes
            else adj.get(node, [])
        )
        for nxt in neighbors:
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
) -> list[set[str]]:
    """按分支节点组装 OR-group（互斥备选：任一到达即满足该组）。

    只有**同一分支节点**的不同条件才互斥，其条件桶下的前驱合并为一个
    OR-group。不能把 root 名下所有分支节点的条件桶一并合并：root 下还会
    hoist 上下游串联的其他分支节点的条件（一条路径上依次经过），这些条件
    对前驱没有区分度、并不互斥，按 root 合并会把共行的前驱（如并行车道的
    done 节点）变成"任一到达即放行"，导致汇聚节点提前触发。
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
        buckets = buckets_by_bn[bn]
        if len(buckets) < 2:
            continue
        merged = set().union(*buckets)
        disjoint_groups: list[set[str]] = []
        for group in or_groups:
            if group & merged:
                merged |= group
            else:
                disjoint_groups.append(group)
        or_groups = disjoint_groups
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
    # A direct conditional edge bypasses that branch's regular predecessors.
    # Preserve the dev selector filter's root-level alternatives for these
    # mixed joins, or a bypassed predecessor becomes a mandatory singleton.
    mixed_roots = {
        self._branch_root(bn, branch_parent)
        for bn, targets in self.branch_targets.items() if target_id in targets
    }
    group_buckets = cond_bucket
    if mixed_roots:
        group_buckets = defaultdict(set)
        for (bn, cond_id), preds in cond_bucket.items():
            root = self._branch_root(bn, branch_parent)
            group_buckets[(root if root in mixed_roots else bn, cond_id)].update(preds)
    or_groups = _build_or_groups(group_buckets, set())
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
    for group in _build_or_groups(group_buckets, remove_preds):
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



class _ConditionReporterComponent(WorkflowComponent):
    """条件播报控制节点：分支选中某条件时触发，向 join 动态 barrier 播报。"""
    # 仅作为 _ConditionAwareBarrierChannel 的消息源，不产出业务数据。
    # compile 期动态注册（拿不到组件配置），基类默认能力 INVOKE 即可。
    # invoke 返回空 dict；播报靠 reporter→join 边触发的 BarrierRouter：
    # Vertex.call 执行完 reporter 后调 BarrierRouter.route 生成
    # BarrierMessage(sender=reporter)，故 invoke 本身只须不抛异常。
    # 返回空 dict 而非 None：reporter 作为 join 的 regular 前驱，其输出会
    # 进入 join 输入聚合；空 dict 在 dict 合并中是 no-op（不新增键），不污染
    # 聚合 join 的合并结果（None 无 dict 合并语义，可能被当缺失项）。

    def skip_trace(self) -> bool:
        return True

    async def invoke(self, inputs, session, context):
        return {}


def _plan_single_dynamic_barrier(
    self,
    join_id: str,
    preds: set[str],
    cond_targets: dict[str, dict[str, set[str]]],
    regular_adj: dict[str, set[str]],
    skip_targets: dict[str, set[str]] | None = None,
) -> dict | None:
    """判定一个 wait join 是否需要条件感知动态 barrier，返回构建 spec。

    背景（智能调阅 组装未来交通 输出丢失案例）：join 的多个前驱分别归属
    **重叠但不相同**的条件集合（如循环类前驱 ∈ {ctx-if, intent-b0, intent-b3}，
    LLM 前驱 ∈ {ctx-if, intent-b3, intent-b4}）。静态 CNF 无法表达"等待本次
    运行实际会触发的前驱"：resolver 把它们并进一个大 OR 组，BarrierChannel
    任一到达即 ready，join 提前执行；consume() 重武装后迟到前驱又再次触发。

    仅当静态 OR 语义被证明错误时才替换（组内存在可共触发的成员对）：
    - 两成员共享同一 (branch, condition) —— 该条件下必然同时触发；
    - 或成员无任何条件归属（standalone，必触发）。
    其余 join（纯互斥 if/default OR、单条件 AND 等）保持原 CNF 行为不变。
    """
    if len(preds) < 2 or join_id in preds:
        return None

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
    for p in preds:
        for (bn, cond_id, _t), nodes in reachable_cond.items():
            if p in nodes:
                cond_owned[p].add((bn, cond_id))
        # 无 branch_id 的分支（legacy）无法在运行时播报条件，保守放弃动态接管。
        if any(p in nodes for nodes in reachable_legacy.values()):
            _bug_fix_log("dyn-barrier skip: join_target=%s pred=%s legacy-owned → keep CNF",
                         join_id, p)
            return None

    owned_preds = {p for p in preds if cond_owned[p]}
    if not owned_preds:
        # 没有条件归属的前驱 → 无可播报的分支，CNF 已是正确语义。
        return None

    relevant_bns: set[str] = set()
    for p in owned_preds:
        for (bn, _cond) in cond_owned[p]:
            relevant_bns.add(bn)

    # 环拓扑保护（与 _always_executes 同判据）：相关分支落在环上时条件可达性
    # 被污染（_forward_reachable 穿越普通/条件边，环上节点可互相可达 → cond_owned
    # 归类失真 → 错误接管 join → 动态 barrier 依据错误前驱集合触发或 defer 死锁）。
    # 用 SCC 级 _get_cyclic_nodes（同 _always_executes）判环，覆盖经普通出边参与
    # 回环但自身条件目标不沿回边回到自身的分支（旧 `bn in nodes` 单点检查漏判）。
    cyclic_nodes = _get_cyclic_nodes(self)
    for bn in relevant_bns:
        if bn in cyclic_nodes:
            _bug_fix_log("dyn-barrier skip: join_target=%s branch=%s on cycle → keep CNF",
                         join_id, bn)
            return None
    # join 自身在环上（Medium 917）：consume 清空 received 后第二轮若分支不随环每轮
    # 重新执行（环外分支）→ taken 空 → closure 空 → self.name not in closure → 永久
    # 挂起（比原缺陷更严重）。回退 CNF。
    # loop body 的 round_end join 不受此判断影响：loop body 是独立子图（独立
    # PregelGraph），其 _get_cyclic_nodes 只看子图内部拓扑，loop 回边在外层图不在
    # 子图内 → round_end 在子图内不在环上 → join_id not in cyclic_nodes → 不回退。
    if join_id in cyclic_nodes:
        _bug_fix_log(
            "dyn-barrier skip: join_target=%s on cycle → keep CNF", join_id)
        return None

    # 不可播报条件保护（Medium#2 + Low 917 + High 928）：本次 join 的相关分支
    # （relevant_bns）中任一条件若其目标集为空，或全部目标被 Step 3 过滤掉
    # （skip_targets），选中该条件时 selector 返回空，_augment 不会追加该
    # reporter → 该分支条件永不播报 → 若该分支在闭包中 is_ready defer 永久阻塞
    # （死锁）。保守回退 CNF。
    # 检查范围是 relevant_bns 的**全部条件**（不只是前驱归属的相关条件 relevant_conds）：
    # is_ready 的 defer 检查 relevant_bns 中所有"在闭包内但未播报"的分支——若分支
    # 选中了不归属任何前驱的条件且该条件不可播报（空/全过滤），defer 会等该分支播报
    # 但 reporter 永不触发 → 死锁。故须对 relevant_bns 全部条件检查可播报性。
    for bn in relevant_bns:
        targets_to_skip = skip_targets.get(bn, set()) if skip_targets else set()
        for _cond_id, cond_tset in cond_targets.get(bn, {}).items():
            # 空目标集（Low 917）或全部被 Step3 过滤（Medium#2）均不可播报。
            if not cond_tset or cond_tset <= targets_to_skip:
                _bug_fix_log(
                    "dyn-barrier skip: join_target=%s branch=%s cond=%s "
                    "targets empty/filtered → keep CNF", join_id, bn, _cond_id)
                return None

    resolved = self._resolve_barrier_groups(join_id, [{p} for p in preds])
    defective = False
    for group in resolved:
        members = [p for p in group if p in preds]
        if len(members) < 2:
            continue
        for i, p1 in enumerate(members):
            for p2 in members[i + 1:]:
                shared = cond_owned[p1] & cond_owned[p2]
                always_fires = not cond_owned[p1] or not cond_owned[p2]
                if always_fires:
                    defective = True
                elif shared:
                    # 两前驱共触发判定：shared = cond_owned[p1] & cond_owned[p2] 非空，
                    # 即存在 (bn, c) 同时归属两前驱 → 该 (bn,c) 被选中时两前驱必然同时
                    # 触发 → 共触发 → 静态 OR 语义错误 → defective。
                    # 共触发只需**任一**共同分支上有共同条件（shared 非空即满足）；全部分支
                    # 互斥（shared 空）才不共触发。旧 mutex_on_all（round17）是恒真冗余：
                    # shared 非空保证 common_bns 中至少一个 bn 的条件集相交 → mutex_on_all
                    # 必 False → not mutex_on_all 恒 True → defective 恒 True，any()/all() 无
                    # 差异（Low 965）。简化为 shared 非空即 defective。
                    defective = True
                    break
            if defective:
                break
        if defective:
            break
    if not defective:
        return None

    # 保守回退保护：以下三类边界拓扑回退静态 CNF（parallel patch 已正确处理
    # standalone/互斥前驱），避免动态 barrier 的 is_ready/augment 在这些边界
    # 出错（提前就绪丢数据 / 错播 reporter / defer 死锁）。
    # P2-2: 含 standalone 前驱（不归属任何条件）的 join。parallel patch 将其
    # 独立成 AND 组（S-only 不就绪）；动态 barrier 的 is_ready 在 standalone
    # 先到、无 reporter 时会提前就绪 → join 提前执行丢数据。
    standalone_preds = {p for p in preds if not cond_owned[p]}
    if standalone_preds:
        _bug_fix_log(
            "dyn-barrier skip: join_target=%s standalone_preds=%s → keep CNF",
            join_id, sorted(standalone_preds))
        return None
    # P2-1a: 同一分支节点的条件目标集两两重叠。_make_reporter_augmented_selector
    # 用目标集求交反推条件，重叠时选中某条件会错播其他条件的 reporter。
    for bn in relevant_bns:
        cond_target_sets = [set(ts) for ts in cond_targets[bn].values()]
        for _i, _set_i in enumerate(cond_target_sets):
            for _set_j in cond_target_sets[_i + 1:]:
                if _set_i & _set_j:
                    _bug_fix_log(
                        "dyn-barrier skip: join_target=%s branch=%s "
                        "cond targets overlap → keep CNF", join_id, bn)
                    return None
    # 为所有相关分支节点的全部条件创建播报节点（包括不通往前驱的条件：
    # 选中它们时也要解除 defer，让闭包沿真实走向收敛）。
    reporter_to_cond: dict[str, tuple[str, str]] = {}
    for bn in sorted(relevant_bns):
        for cond_id in sorted(cond_targets[bn]):
            reporter = (
                f"{_COND_REPORTER_PREFIX}{_sanitize_barrier_id(join_id)}"
                f"__{_sanitize_barrier_id(bn)}__{_sanitize_barrier_id(cond_id)}"
            )
            reporter_to_cond[reporter] = (bn, cond_id)

    # id 冲突保护（Low 1693）：用户图里若已存在与生成 reporter id 同名的节点，
    # Step 1.7 的 `if reporter not in self.nodes` 会跳过 add_node/add_edge 但仍把
    # 该 id 写进 reporter_to_cond → 该条件永远不以 BarrierMessage 送达 join →
    # taken 缺该 (bn,cond) → closure 漏该臂激活的前驱 → join 提前就绪或 defer 永久
    # 等待。保守回退 CNF（不静默继续）。
    existing_nodes = getattr(self, "nodes", None) or {}
    if any(rid in existing_nodes for rid in reporter_to_cond):
        _bug_fix_log(
            "dyn-barrier skip: join_target=%s reporter id collides with existing node "
            "→ keep CNF", join_id)
        return None

    _bug_fix_log(
        "dyn-barrier plan: join_target=%s preds=%s standalone=%s "
        "reporters=%d relevant_branches=%s",
        join_id, sorted(preds),
        sorted(p for p in preds if not cond_owned[p]),
        len(reporter_to_cond), sorted(relevant_bns),
    )
    return {
        "preds": set(preds),
        "standalone_preds": {p for p in preds if not cond_owned[p]},
        "cond_targets": {
            bn: {cond: set(targets) for cond, targets in cond_targets[bn].items()}
            for bn in relevant_bns
        },
        "reporter_to_cond": reporter_to_cond,
        "relevant_bns": relevant_bns,
        "regular_adj": regular_adj,
        "wait_nodes": set(self.waits),
    }


def _plan_dynamic_condition_barriers(self, skip_targets=None) -> dict[str, dict]:
    """为所有满足条件的 wait join 规划条件感知动态 barrier。"""
    cond_targets = _build_condition_targets(self)
    if not cond_targets:
        return {}

    regular_adj: dict[str, set[str]] = defaultdict(set)
    for (src, tgt) in self.edges:
        if isinstance(tgt, str):
            if isinstance(src, str):
                regular_adj[src].add(tgt)
            elif isinstance(src, list):
                for s in src:
                    regular_adj[s].add(tgt)

    wait_sources: dict[str, set[str]] = defaultdict(set)
    for (src, tgt) in self.edges:
        if isinstance(tgt, str) and tgt in self.waits:
            if isinstance(src, str):
                wait_sources[tgt].add(src)
            elif isinstance(src, list):
                wait_sources[tgt].update(src)

    plans: dict[str, dict] = {}
    for join_id, preds in wait_sources.items():
        spec = _plan_single_dynamic_barrier(
            self, join_id, preds, cond_targets, regular_adj, skip_targets
        )
        if spec is not None:
            plans[join_id] = spec
    return plans


class _ConditionAwareBarrierChannel:
    """条件感知动态 AND barrier：等待本次运行实际触发的全部前驱完成。"""
    # 替换编译产物中对应用户 join 的 BarrierChannel（复用其 router key，
    # BarrierRouter 的消息路由不变）。语义如下：
    # - 播报节点（_ConditionReporterComponent）按 (分支节点, 条件) 播报运行时实际选中的条件；
    # - is_ready 从已播报条件出发做闭包遍历（普通边总可达；分支节点只沿
    #   已播报条件的条件边），得到本次运行真正激活的节点集合；
    # - join 就绪当且仅当：join 在闭包中（或有 standalone 前驱已到达）、
    #   所有被激活前驱均已到达、且闭包中不存在尚未播报的相关分支节点
    #   （其子树仍可能激活更多前驱，需等待其决策）。
    # 该语义对"前驱归属重叠但不相同的条件集合"的 join 是唯一正确的静态
    # 可构造形式：不同分支组合下前驱以不同子集触发，CNF 的 OR 会任一到达
    # 即触发（提前执行）并在迟到前驱上重复触发。

    def __init__(
        self,
        node_name: str,
        key: str,
        preds: set[str],
        standalone_preds: set[str],
        cond_targets: dict[str, dict[str, set[str]]],
        reporter_to_cond: dict[str, tuple[str, str]],
        relevant_bns: set[str],
        regular_adj: dict[str, set[str]],
        wait_nodes: set[str],
    ):
        self.name = node_name
        self._preds = set(preds)
        self._standalone_preds = set(standalone_preds)
        self._cond_targets = {bn: dict(cm) for bn, cm in cond_targets.items()}
        self._reporter_to_cond = dict(reporter_to_cond)
        self._relevant_bns = set(relevant_bns)
        self._regular_adj = {k: set(v) for k, v in regular_adj.items()}
        self._wait_nodes = set(wait_nodes)  # 图中所有 wait/barrier 节点
        self._router_key = key
        self.received: set[str] = set()

    @property
    def key(self) -> str:
        return self._router_key

    @property
    def node_name(self) -> str:
        return self.name

    def _taken_conditions(self) -> dict[str, set[str]]:
        taken: dict[str, set[str]] = defaultdict(set)
        for rid in self.received:
            pair = self._reporter_to_cond.get(rid)
            if pair is not None:
                taken[pair[0]].add(pair[1])
        return taken

    def _activated_closure(self, taken: dict[str, set[str]]) -> set[str]:
        # 闭包从已播报条件的目标出发，沿普通边扩展（分支节点只沿已播报条件的
        # 条件边），得到本次运行真正激活的节点集合。
        # 只在到达本 join（self.name）时停止扩展其出边：join 的出边指向 join
        # 执行后才可达的下游（如 JOIN→R→A 回边），越过 join 会把"join 执行后才
        # 可达"的前驱（如 A 经 JOIN→R→A）误纳入闭包 → required 含 A 但 A 永不可
        # 达 → 挂死（1097）。其余 wait/barrier 节点**穿过**：join 可能位于另一
        # wait 节点下游（串行汇聚），若在上游 wait 处停止，join 永不进闭包 →
        # self.name not in closure 恒真 → 永久挂起（1139）。
        # 已知局限（Medium 1131）：穿过另一 wait 节点 W2 可能纳入"仅 W2 barrier
        # 满足后才可达"的下游前驱；若 W2 barrier 未满足而闭包误纳其下游前驱，
        # required 可能含永不可达前驱。该情形需 W2 的 barrier 规格单独递归判定
        # 可满足性（本版未实现，记录为已知局限）；当前 join-after-wait（1139
        # 永久挂起）比该局限更严重，故选穿过 wait 节点。
        closure: set[str] = set()
        queue: deque[str] = deque()
        for bn, conds in taken.items():
            for cond in conds:
                for t in self._cond_targets.get(bn, {}).get(cond, ()):
                    if t not in closure:
                        queue.append(t)
        while queue:
            node = queue.popleft()
            if node in closure:
                continue
            closure.add(node)
            # 到达本 join 不再扩展其出边（join 出边指向 join 后才可达的节点）。
            if node == self.name:
                continue
            for nxt in self._regular_adj.get(node, ()):
                if nxt not in closure:
                    queue.append(nxt)
            if node in taken:
                for cond in taken[node]:
                    for t in self._cond_targets.get(node, {}).get(cond, ()):
                        if t not in closure:
                            queue.append(t)
        return closure

    def is_ready(self) -> bool:
        if not self.received:
            return False
        taken = self._taken_conditions()
        closure = self._activated_closure(taken)
        # defer：闭包中存在已激活但尚未决策的相关分支，其子树可能激活
        # 更多前驱；分支节点一旦执行必然播报（default 兜底），不会死锁。
        # 前提（Medium 1129 / Low 1117）：相关分支须有每次运行必触发的条件。
        # 已有三层防护保证该前提：(1) BranchRouter.__call__ 无分支匹配时 raise
        # （不返回空列表），故分支执行必选中某条件、必播报其 reporter；
        # (2) Low 917 guard 过滤"条件目标集为空"的分支（空目标臂 reporter 不触发）；
        # (3) Medium#2 guard 过滤"条件目标全被 Step3 过滤"的分支。三者覆盖
        # reporter 不可达的所有可静态判定情形。剩余风险：分支条件运行时均不匹配
        # 且无 default → __call__ raise（工作流失败，非 defer 死锁）。
        for bn in self._relevant_bns:
            if bn in closure and bn not in taken:
                return False
        # join 可达性：闭包到达 join，或无条件归属的前驱（必触发）已到达。
        if self.name not in closure and not (self.received & self._standalone_preds):
            return False
        required = self._standalone_preds | (self._preds & closure)
        # 没有任何前驱被激活时 barrier 保持沉默：该运行路径下 join 由
        # 条件边 TriggerMessage 直接触发（如 判断数量-default 直连 join），
        # barrier 若同时就绪会让 join 执行两次。
        if not required:
            return False
        return required <= self.received

    def accept(self, msg) -> bool:
        if isinstance(msg, BarrierMessage):
            if msg.sender not in self.received:
                self.received.add(msg.sender)
                return True
        return False

    def consume(self) -> None:
        # 清空全部 received（reporter sender 也清）。join 在环上多轮场景的 defer 重建
        # 依赖分支每轮重新执行/重新播报（loop body join 的分支在 loop body 内，每轮
        # 重新执行）。若分支不随环每轮重新执行（分支在环外、join 在环上），保留 reporter
        # 会让上一轮条件污染本轮 closure（required 含过时前驱），故不保留。
        # 该"分支在环外、join 在环上"拓扑的 defer 重建需 consume 粒度按 (bn,cond) 保留
        # 本轮条件——本版未实现，记录为已知局限（Medium 911）。
        self.received.clear()

    def snapshot(self):
        # sorted 保证 checkpoint 序列化可复现（set 迭代受 PYTHONHASHSEED 影响，
        # 同一逻辑状态不同进程/次会序列化出不同顺序；restore 还原为 set 不影响功能）。
        return sorted(self.received)

    def restore(self, snapshot) -> None:
        self.received = set(snapshot or [])


def _make_reporter_augmented_selector(
    original_selector,
    bn_cond_targets: dict[str, set[str]],
    cond_reporters: dict[str, list[str]],
):
    """包装分支 selector：选中某条件的任一目标时，同时触发该条件的播报节点。

    与 ``_make_filtered_selector`` 可叠加（本包装在最外层，先执行过滤再
    追加播报节点）。
    """
    is_async = asyncio.iscoroutinefunction(original_selector) or (
        callable(original_selector)
        and asyncio.iscoroutinefunction(original_selector.__call__)
    )

    def _augment(targets):
        if isinstance(targets, str):
            targets = [targets]
        targets = list(targets or [])
        target_set = set(targets)
        for cond_id, cond_target_set in bn_cond_targets.items():
            # 选中某条件 = selector 返回值含该条件的至少一个目标。即便 Step 3
            # 过滤把该条件全部目标滤掉，条件仍被选中，其 reporter 仍须触发
            # （否则闭包中该分支缺播报 → defer 死锁）。此处取交集判选中。
            if cond_target_set & target_set:
                for reporter in cond_reporters.get(cond_id, ()):
                    if reporter not in targets:
                        targets.append(reporter)
        return targets

    if is_async:
        async def _wrapped(*args, **kwargs):
            return _augment(await original_selector(*args, **kwargs))
    else:
        def _wrapped(*args, **kwargs):
            return _augment(original_selector(*args, **kwargs))
    # 保留内层 selector 名（与 _make_filtered_selector 叠加时，外层保留
    # _filtered 名，让断言 ``"_filtered" in sel.__name__`` 仍成立）。
    _wrapped.__name__ = getattr(
        original_selector, "__name__", "_reporter_augmented"
    )
    return _wrapped


def _make_filtered_selector(original_selector, skip_targets: set[str]):
    """Wrap a branch selector to filter out targets that have regular incoming edges.

    When a wait_for_all node has both conditional (branch) and regular incoming
    edges, the conditional edge is redundant: it fires before data is ready
    (branch nodes evaluate near-instantly, while data-producing nodes take time).
    This wrapper removes such targets from the selector's return value so the
    ConditionalRouter no longer sends TriggerMessages that bypass the barrier.
    """
    is_async = asyncio.iscoroutinefunction(original_selector) or (
        callable(original_selector)
        and asyncio.iscoroutinefunction(original_selector.__call__)
    )

    if is_async:
        async def _filtered(*args, **kwargs):
            targets = await original_selector(*args, **kwargs)
            if isinstance(targets, str):
                targets = [targets]
            return [t for t in (targets or []) if t not in skip_targets]
    else:
        def _filtered(*args, **kwargs):
            targets = original_selector(*args, **kwargs)
            if isinstance(targets, str):
                targets = [targets]
            return [t for t in (targets or []) if t not in skip_targets]

    return _filtered


_dyn_barrier_lock_creation = threading.Lock()


def _get_dyn_barrier_lock(self) -> threading.RLock:
    """获取/创建 PregelGraph 实例级的动态 barrier 编译锁（per-instance）。

    workflow_instance_cache 跨请求共享同一 PregelGraph 实例（LazyWorkflow 缓存），
    并发 compile 同一图时，A 注入的 reporter 会泄漏到 B 的 self.nodes/self.edges
    读取（reporter 是 per-compile 临时写回 self 的产物）。per-instance 锁串行化
    同图的整个 compile()（含 fresh_nodes 快照与 _compile 注入/清理），消除并发 race。
    用 RLock（可重入）：compile()→_compile 两层都持锁不死锁；直接 _compile() 调用
    也受保护。创建用模块级锁 _dyn_barrier_lock_creation 保护双检锁——裸
    getattr-then-set 两线程首次并发会各自建不同 Lock，串行化失效。
    """
    lock = getattr(self, "_dyn_barrier_lock", None)
    if lock is None:
        with _dyn_barrier_lock_creation:
            lock = getattr(self, "_dyn_barrier_lock", None)
            if lock is None:
                lock = threading.RLock()
                self._dyn_barrier_lock = lock  # type: ignore[attr-defined]
    return lock


def _compile_nested_patched(self, graph_store=None, step_callback=None, nodes=None):
    """Patched ``PregelGraph._compile`` — skip redundant conditional edges to
    multi-input join nodes.

    Problem: a join node with both conditional (branch) and regular edges is
    triggered prematurely by the conditional edge's TriggerMessage, which
    bypasses the BarrierChannel.

    Fix: for targets with both conditional and regular incoming edges,
    verify deadlock-safety **before** adding to ``self.waits``. Only safe
    targets are promoted to barrier mode and have their conditional edge
    selectors filtered.

    Safety check (Step 1.5): for each candidate target J, call
    ``_resolve_barrier_groups`` to get the CNF groups. Then:

    - **Single group**: for each branch condition c that targets J via a
      conditional edge, verify that at least one group member fires when c
      is taken (co-occurrence check). J is only reached on paths where a
      group member fires, so the group is automatically satisfied.

    - **Multiple groups**: every group must have at least one standalone
      member (not owned by any branch condition). Standalone members fire
      on ALL paths, so whenever J is reached via any group's member, all
      other groups are also satisfied. Without this, J could be reached
      via group A's member while group B has no firing member on that
      path → deadlock.

    A member P fires when condition (b_node, c_id) is taken if:
      - P is standalone (not owned by any branch condition), or
      - ALL of P's owning conditions co-occur with (b_node, c_id) — i.e. b_node is
        reachable from cond_id's targets AND from no other condition of
        the same branch node.

    Branches without ``branch_id`` are skipped (matching
    ``_build_condition_targets``) to avoid merging unidentified conditions.
    """
    with _get_dyn_barrier_lock(self):
        original_waits: set[str] = set(self.waits)

        # Step 1: Detect targets with both conditional and regular incoming edges.
        # self.edges 在每次 _compile 起始时不含 reporter：reporter 是 per-compile 临时
        # 产物（Step 1.7 注入、Step 6 清理），下次 compile 起始 self 已干净。故
        # regular_pred_map / regular_targets / source_list 等本步 self.edges 读者
        # 不会见到 reporter，无须逐个过滤。设计原则：reporter 不持久化到图实例，
        # 从根因上避免读者逐个过滤的脆弱性（详见 Step 6 清理）。
        regular_pred_map: dict[str, set[str]] = defaultdict(set)
        for (src, tgt) in self.edges:
            if isinstance(tgt, str):
                if isinstance(src, str):
                    regular_pred_map[tgt].add(src)
                elif isinstance(src, list):
                    for s in src:
                        regular_pred_map[tgt].add(s)

        mixed_targets: dict[str, set[str]] = defaultdict(set)
        for branch_node, routers in self.branches.items():
            for _name, br in routers.items():
                router = getattr(br, "condition", None)
                if router is None:
                    continue
                branches_list = getattr(router, "_branches", None)
                if not branches_list:
                    continue
                for b in branches_list:
                    tgt = b.target
                    if isinstance(tgt, str):
                        tgt = [tgt]
                    for t in tgt or []:
                        if t in regular_pred_map:
                            mixed_targets[branch_node].add(t)

        # Step 1.5: Safety check — only add to self.waits if filtering is safe.
        # _resolve_barrier_groups does not depend on self.waits (takes source_list
        # as parameter), so we can call it before _original_compile.
        cond_targets = _build_condition_targets(self)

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

        # Forward map of regular (non-conditional) edge targets per source node.
        # Used by _pred_covers BFS to avoid traversing other branch nodes'
        # conditional edges (which are non-deterministic at runtime).
        regular_targets: dict[str, set[str]] = defaultdict(set)
        for (src, tgt) in self.edges:
            if isinstance(tgt, str):
                if isinstance(src, str):
                    regular_targets[src].add(tgt)
                elif isinstance(src, list):
                    for s in src:
                        regular_targets[s].add(tgt)

        # Reverse conditional edge map: target -> set of branch nodes with
        # conditional edges to it. Used by _pred_covers to detect independent
        # incoming edges to b_node that bypass bn entirely.
        cond_pred_map: dict[str, set[str]] = defaultdict(set)
        for bn_id, routers in self.branches.items():
            for _name, br in routers.items():
                router = getattr(br, "condition", None)
                if router is None:
                    continue
                bl = getattr(router, "_branches", None)
                if not bl:
                    continue
                for b in bl:
                    tgt = b.target
                    if isinstance(tgt, str):
                        tgt = [tgt]
                    for t in tgt or []:
                        cond_pred_map[t].add(bn_id)

        branch_node_ids: set[str] = set(self.branches.keys())

        def _pred_covers(p: str, b_node: str, c_id: str, join_target: str) -> bool:
            """True if regular pred *p* fires when condition (b_node, c_id) is taken.

            A pred can be owned by multiple conditions (reachable from multiple
            branch targets). It fires when ANY owning condition co-occurs with
            (b_node, c_id) AND has a path to *p* that does not pass through
            b_node\'s other conditions\' conditional edges. The path check
            prevents false positives where ownership is transitive through a
            mutually-exclusive branch (e.g. P-default -> B -> B-if -> C, where
            C is only reachable if B takes B-if, not B-default).

            Additional safety checks:
            - BFS does not traverse OTHER branch nodes\' conditional edges
              (only regular edges), preventing false positives when the path
              passes through a downstream branch node whose specific condition
              may not be taken at runtime.
            - Co-occurrence check verifies b_node has no independent incoming
              edges that bypass bn entirely. If b_node can be reached without
              bn, it may fire without bn taking cond_id, so p is not guaranteed.
            - BFS stops expanding the join target\'s outgoing edges when
              reached. This prevents false positives in cyclic topologies where
              the join target has a back edge to p (e.g. J -> A where A is a
              regular predecessor of J). Without this, BFS would traverse
              J\'s back edge and find p, claiming coverage when p actually
              fires after J — causing a barrier deadlock.
            """
            p_conds: set[tuple[str, str]] = set()
            for (bn, cond_id, _t), reachable_nodes in reachable_cond.items():
                if p in reachable_nodes:
                    p_conds.add((bn, cond_id))
            p_legacy: set[str] = set()
            for (bn, _t), reachable_nodes in reachable_legacy.items():
                if p in reachable_nodes:
                    p_legacy.add(bn)
            if not p_conds and not p_legacy:
                return True
            if p_legacy:
                return False
            # Collect b_node other conditions' targets to exclude from BFS.
            excluded_targets: set[str] = set()
            for _name, br in self.branches.get(b_node, {}).items():
                router = getattr(br, "condition", None)
                if router is None:
                    continue
                bl = getattr(router, "_branches", None)
                if not bl:
                    continue
                for b in bl:
                    cid = getattr(b, "branch_id", None) or ""
                    if cid != c_id:
                        tgt = b.target
                        if isinstance(tgt, str):
                            tgt = [tgt]
                        excluded_targets.update(tgt or [])
            adj = getattr(self, "_adj_cache", None)
            if adj is None:
                adj = _build_adjacency_list(self)
                self._adj_cache = adj
            for (bn, cond_id) in p_conds:
                if bn == b_node:
                    if cond_id != c_id:
                        continue
                    for ct in cond_targets.get(bn, {}).get(cond_id, set()):
                        visited_b: set[str] = set()
                        queue_b: deque[str] = deque([ct])
                        while queue_b:
                            node = queue_b.popleft()
                            if node in visited_b:
                                continue
                            visited_b.add(node)
                            if node == p:
                                return True
                            if node == join_target:
                                continue
                            for neighbor in adj.get(node, []):
                                if node == b_node:
                                    if neighbor in excluded_targets:
                                        continue
                                elif node in branch_node_ids:
                                    if neighbor not in regular_targets.get(node, set()):
                                        continue
                                if neighbor not in visited_b:
                                    queue_b.append(neighbor)
                    continue
                cond_reaches = False
                other_reaches = False
                for cid, cts in cond_targets.get(bn, {}).items():
                    for ct in cts:
                        nodes = reachable_cond.get((bn, cid, ct), set())
                        if b_node in nodes:
                            if cid == cond_id:
                                cond_reaches = True
                            else:
                                other_reaches = True
                if not (cond_reaches and not other_reaches):
                    continue
                # Check for independent incoming edges to b_node that bypass
                # bn entirely. If b_node has any predecessor not reachable
                # from bn's conditions, b_node can fire without bn taking
                # cond_id, so p is not guaranteed.
                bn_all_reachable: set[str] = set()
                for cid, cts in cond_targets.get(bn, {}).items():
                    for ct in cts:
                        bn_all_reachable |= reachable_cond.get((bn, cid, ct), set())
                b_preds = (regular_pred_map.get(b_node, set())
                           | cond_pred_map.get(b_node, set()))
                if any(pr != bn and pr not in bn_all_reachable for pr in b_preds):
                    continue
                # Co-occurs. Verify p is reachable from cond_id's targets
                # without traversing b_node's other conditions' edges or
                # other branch nodes' conditional edges.
                for ct in cond_targets.get(bn, {}).get(cond_id, set()):
                    visited: set[str] = set()
                    queue: deque[str] = deque([ct])
                    while queue:
                        node = queue.popleft()
                        if node in visited:
                            continue
                        visited.add(node)
                        if node == p:
                            return True
                        if node == join_target:
                            continue
                        for neighbor in adj.get(node, []):
                            if node == b_node:
                                if neighbor in excluded_targets:
                                    continue
                            elif node in branch_node_ids:
                                if neighbor not in regular_targets.get(node, set()):
                                    continue
                            if neighbor not in visited:
                                queue.append(neighbor)
            return False

        skip_targets: dict[str, set[str]] = defaultdict(set)
        for branch_node, targets in mixed_targets.items():
            if branch_node not in cond_targets:
                continue
            bn_conds = cond_targets[branch_node]
            for t in targets:
                regular_preds = regular_pred_map.get(t, set())
                if not regular_preds:
                    continue
                targeting_conds = [
                    cid for cid, cts in bn_conds.items() if t in cts
                ]
                if not targeting_conds:
                    continue
                source_list: list[set[str]] = []
                for (src, tgt) in self.edges:
                    if tgt == t:
                        if isinstance(src, str):
                            source_list.append({src})
                        elif isinstance(src, list):
                            for s in src:
                                source_list.append({s})
                if not source_list:
                    continue
                groups = self._resolve_barrier_groups(t, source_list)

                safe = True
                # 环回边保护：若 t 可达 branch_node，则 bn->t 是环的一部分
                # （t 是循环回边目标，如 dryrun 转账"转账主控_意图识别"复合循环：
                # 环尾分支 -default-> 环首分支，环首另有 cycle_begin 常驻入边）。
                # 此时"常驻前驱必然先触发、条件边冗余"的论证只在第一圈成立——
                # 循环再次进入 t 只能靠这条条件边，过滤后第二圈起迭代失效
                # （工作流提前结束/下一轮重启）。故判不安全，不做过滤。
                if branch_node in self._forward_reachable(t):
                    safe = False
                elif len(groups) <= 1:
                    # Single group: verify co-occurrence for targeting conditions.
                    # J is only reached when a group member fires, so the group
                    # is automatically satisfied.
                    for c_id in targeting_conds:
                        for g in groups:
                            if not any(
                                _pred_covers(p, branch_node, c_id, t) for p in g
                            ):
                                safe = False
                                break
                        if not safe:
                            break
                else:
                    # Multiple CNF groups (e.g. nested-diamond cartesian pairing
                    # [{D1,DD},{D2,DD}]). The legacy "every group must contain a
                    # standalone member" contract rejects the new pairing outright
                    # (in a nested diamond every predecessor is condition-owned),
                    # silently abandoning the barrier upgrade.
                    #
                    # Per-arm group-coverage instead. For EACH arm c of branch_node
                    # count the groups that contain a predecessor guaranteed to
                    # fire on that arm (_pred_covers):
                    # - targeting arm (bears the direct conditional edge to t,
                    #   which selector filtering removes): t must still be reached
                    #   via regular preds, so EVERY group must be covered —
                    #   otherwise filtering loses t on that arm;
                    # - non-targeting arm: t can only be reached via regular preds.
                    #   Either no group fires (t simply not reached on this arm) or
                    #   EVERY group fires — a partial coverage means t is reached
                    #   while some group can never complete (e.g. arm B-if reaches
                    #   J only via a standalone pred Z, while the {C} group is
                    #   exclusive to B-default) → barrier deadlock.
                    for c_id in bn_conds:
                        covered = 0
                        for g in groups:
                            if any(
                                _pred_covers(p, branch_node, c_id, t) for p in g
                            ):
                                covered += 1
                        if c_id in targeting_conds:
                            if covered != len(groups):
                                safe = False
                                break
                        elif 0 < covered < len(groups):
                            safe = False
                            break

                if safe:
                    skip_targets[branch_node].add(t)

        # Step 1.6: Global per-target decision. A target t may have conditional
        # edges from multiple branch nodes. self.waits.add(t) is a global side
        # effect — if any branch's conditional edge to t is NOT filtered, its
        # TriggerMessage bypasses the BarrierChannel and causes premature
        # execution. Therefore, only promote t to barrier mode when ALL branch
        # nodes targeting t are safe (or t was already a barrier node).
        for t in {t for targets in mixed_targets.values() for t in targets}:
            safe_branches = {bn for bn, skip in skip_targets.items() if t in skip}
            all_safe = bool(safe_branches)
            if all_safe:
                # Verify every branch_node with a conditional edge to t is safe.
                for bn, targets in mixed_targets.items():
                    if t in targets:
                        if bn not in safe_branches:
                            all_safe = False
                            break
            if all_safe:
                self.waits.add(t)
            elif t not in original_waits:
                # Not all safe and t was not already a barrier node — do NOT
                # promote to barrier mode and do NOT filter any selector.
                for bn in list(skip_targets.keys()):
                    skip_targets[bn].discard(t)
            # else: t was already in original_waits (pre-existing barrier node).
            # Keep partial filtering — filter safe selectors, leave unsafe ones.

        # Step 1.7: Plan condition-aware dynamic barriers for wait joins whose
        # static CNF OR-group provably merges co-firing predecessors (predecessors
        # owned by overlapping-but-different branch conditions fire in run-
        # dependent subsets; CNF cannot express "wait for the subset that this run
        # actually activates" and fires the join on the first arrival, then re-
        # fires per late arrival — 智能调阅 "组装未来交通 executed after 合并相同
        # event ids, output missing a part"). Planning happens after Step 1.5/1.6
        # so those safety checks see the unmodified graph.
        dyn_plans = _plan_dynamic_condition_barriers(self, skip_targets)
        reporter_augmentation: dict[str, dict[str, list[str]]] = defaultdict(
            lambda: defaultdict(list)
        )
        dyn_cond_targets: dict[str, dict[str, set[str]]] = {}
        # injected_reporters 记录本次 compile 真正注入 self 的 reporter id（Step 6
        # 精确清理用——只删本次注入的，不删用户图里同名前缀的既有节点；兼容 tuple/list 边）。
        injected_reporters: set[str] = set()
        # Step 2-5 任一环节抛异常（如 _original_compile 编译失败）都须清理 Step 1.7
        # 注入的 reporter，否则 reporter 残留在可复用 self 上污染下次 compile 规划
        # （loop body 图每轮 compile）。故清理放 finally，异常路径也还原图实例。
        try:
            if dyn_plans:
                for join_id, spec in dyn_plans.items():
                    for reporter, (bn, cond) in spec["reporter_to_cond"].items():
                        if reporter not in self.nodes:
                            self.add_node(reporter, _ConditionReporterComponent())
                            injected_reporters.add(reporter)
                            # Reporter → join regular edge: the join is a wait node,
                            # so the reporter becomes a barrier sender. The compiled
                            # BarrierChannel is swapped for the condition-aware one
                            # in Step 4 (same router key, BarrierRouter 不变)。
                            self.add_edge(reporter, join_id)
                        # compile() 注入的 fresh_nodes 在 Step 1.7 之前建好,不含
                        # Step 1.7 动态注册的 reporter;原始 _compile 用 fresh_nodes
                        # 构建 builder.nodes,reporter 缺失会让 builder.add_edge
                        # (reporter→join) 抛 KeyError。_compile() 直接调用时
                        # nodes=None,原始 _compile 回退到 self.nodes(Step 1.7 已加
                        # reporter),无需注入。
                        if nodes is not None and reporter not in nodes:
                            from openjiuwen.core.graph.vertex import Vertex
                            src = self.nodes[reporter]
                            fresh = Vertex(reporter, getattr(src, "_executable"))
                            fresh.is_end_node = src.is_end_node
                            nodes[reporter] = fresh
                        reporter_augmentation[bn][cond].append(reporter)
                    for bn, cond_map in spec["cond_targets"].items():
                        dyn_cond_targets.setdefault(bn, {}).update(cond_map)
            # Step 2: Run original _compile (only safe targets are in self.waits).
            # core d8cd86e12（0.1.17_hotfix 线）给 PregelGraph._compile 加了 nodes
            # 形参且 compile() 以关键字传入；本补丁整体替换 _compile，签名不同步
            # 会让工作流在编译期 TypeError（表现为点执行无响应）。develop 线 core
            # 尚无该形参，探测后按需转发，两条 core 线都可加载本补丁
            # （test_nested_branch_barrier_compile_sync 钉住转发语义）。
            if "nodes" in inspect.signature(_original_compile).parameters:
                compiled = _original_compile(
                    self, graph_store=graph_store, step_callback=step_callback, nodes=nodes
                )
            else:
                compiled = _original_compile(
                    self, graph_store=graph_store, step_callback=step_callback
                )

            # Step 3: Replace ConditionalRouter selectors on safe branch nodes.
            for branch_node, targets_to_skip in skip_targets.items():
                if not targets_to_skip:
                    continue
                node = compiled.nodes.get(branch_node)
                if node is None:
                    continue
                for router in node.routers:
                    selector = getattr(router, "selector", None)
                    if selector is None:
                        continue
                    router.selector = _make_filtered_selector(
                        selector, targets_to_skip
                    )

            # Step 4: Swap the standard BarrierChannel of each planned join for the
            # condition-aware dynamic channel (same key → message routing unchanged).
            # 检测替换失败（Low 1772）：若 planned join 在 compiled.channels 中未找到
            # （另一 core 线 node_name 不存在/通道类型变化），Step1.7 注入的 reporter→join
            # 边仍留在编译产物 → 静态 CNF 把 reporter 归 standalone 单例 AND 组（永不触发）
            # → join 永久不就绪。检测到未替换则记录错误日志（无静默降级）。
            if dyn_plans:
                swapped_joins: set[str] = set()
                for idx, ch in enumerate(compiled.channels):
                    join_id = getattr(ch, "node_name", None)
                    if join_id not in dyn_plans or not isinstance(ch, BarrierChannel):
                        continue
                    spec = dyn_plans[join_id]
                    compiled.channels[idx] = _ConditionAwareBarrierChannel(
                        node_name=join_id,
                        key=ch.key,
                        preds=spec["preds"],
                        standalone_preds=spec["standalone_preds"],
                        cond_targets=spec["cond_targets"],
                        reporter_to_cond=spec["reporter_to_cond"],
                        relevant_bns=spec["relevant_bns"],
                        regular_adj=spec["regular_adj"],
                        wait_nodes=spec["wait_nodes"],
                    )
                    swapped_joins.add(join_id)
                    _bug_fix_log("dyn-barrier applied: join_target=%s channel swapped",
                                 join_id)
                unplanned = set(dyn_plans) - swapped_joins
                if unplanned:
                    # fail-fast：编译期已确知 reporter 链路不完整（通道没换成条件感知
                    # 通道），返回必然挂死的编译产物比编译失败更难定位（Warning）。
                    raise build_error(
                        StatusCode.WORKFLOW_COMPILE_ERROR,
                        reason="dyn-barrier planned joins not swapped: "
                               f"{sorted(unplanned)} — reporter→join edges left, "
                               "static CNF would deadlock")

            # Step 5: Augment branch selectors so taking a condition also triggers
            # its reporter nodes. Applied after Step 3's filtered selectors so both
            # wrappers compose (filter first, then append reporters).
            for bn, cond_reporters in reporter_augmentation.items():
                node = compiled.nodes.get(bn)
                if node is None:
                    # fail-fast：分支节点取不到（另一 core 线 compiled.nodes 键名/裁剪
                    # 策略不同）→ reporter 永不触发 → defer 永久阻塞。编译失败比运行期
                    # 挂死更易定位（Warning）。
                    raise build_error(
                        StatusCode.WORKFLOW_COMPILE_ERROR,
                        reason=f"dyn-barrier branch {bn} not in compiled.nodes — "
                               "reporters will never fire, defer would deadlock")
                bn_cond_targets = dyn_cond_targets.get(bn, {})
                for router in node.routers:
                    selector = getattr(router, "selector", None)
                    if selector is None:
                        continue
                    router.selector = _make_reporter_augmented_selector(
                        selector, bn_cond_targets, dict(cond_reporters)
                    )
        finally:
            # Step 6: Clean up injected reporter nodes/edges from the reusable
            # graph. reporters 是 per-compile 产物：compiled Pregel 已持其 fresh
            # vertex + 通道 + 选择器增强（步骤 4/5），图实例 self 不须保留。放
            # finally 保证异常路径也还原——否则 Step 2-5 抛异常时 reporter 残留
            # 在 self 上，下次 compile（loop body 图每轮 compile）漏进 wait_sources
            # / source_list / regular_pred_map 等 reader → 污染、死锁。
            # 精确清理（Medium 1772）：只删本次注入的 injected_reporters，不删用户图
            # 里同名前缀的既有节点（旧版按前缀批量删会误删用户节点、Step1.7 的
            # if reporter not in self.nodes 也会误判已注入而跳过 add_edge）。兼容
            # tuple/list 两种边形态（self.edges 条目 src 可能是 str 或 list[str]）。
            self_nodes = getattr(self, "nodes", None)
            if isinstance(self_nodes, dict):
                for rid in injected_reporters:
                    self_nodes.pop(rid, None)
            self_edges = getattr(self, "edges", None)
            if isinstance(self_edges, list) and injected_reporters:
                kept_edges = []
                for _edge in self_edges:
                    # 统一按 _edge[0] 取 src（tuple/list 都支持索引），避免 list-source
                    # 扇出边 [[a,b], tgt] 时 `_edge[0] if isinstance(tuple) else _edge`
                    # 把整条边当 src → any(s in injected_reporters for s in [a,b] 的 s)
                    # → s 是 str 正常，但 src 是 list[[a,b],tgt] 时 s=[a,b] → in set 抛
                    # TypeError: unhashable type 'list'（Medium 1829）。
                    try:
                        src = _edge[0]
                    except (TypeError, IndexError):
                        kept_edges.append(_edge)
                        continue
                    if isinstance(src, str):
                        if src in injected_reporters:
                            continue
                    elif isinstance(src, list):
                        if any(isinstance(s, str) and s in injected_reporters
                               for s in src):
                            continue
                    kept_edges.append(_edge)
                self.edges = kept_edges
            if hasattr(self, "_structure_cache"):
                self._structure_cache = None  # type: ignore[attr-defined]

        return compiled


def _compile_with_reporter_init(self, session, **kwargs):
    """Patched ``PregelGraph.compile`` — initialize reporter vertices.

    ``_compile_nested_patched`` registers ``_cond_reporter__*`` nodes during
    ``_compile``, i.e. AFTER the original ``compile`` loop that calls
    ``node.init(session)`` on every node. ``Vertex.call`` raises "node is not
    initialized" without it, so initialize the reporters here (on every
    compile call, matching the init of the other nodes).

    Step 1.7 把 reporter 注册到 self.nodes，并在 compile() 路径下把其 fresh
    vertex 注入 nodes 参数（两个独立动作）；原始 _compile 用 nodes 构建
    builder，故 compiled Pregel 里 reporter 的 PregelNode.func 就是该 fresh
    vertex（执行对象）。图实例 self.nodes 上的 reporter Vertex 仅是 build 期壳，
    init 它不影响执行；须对 compiled Pregel 里每个 reporter 的 fresh vertex
    补 init（与 builder / StreamActor 引用的同一对象），kwargs 随 compile()
    透传，否则 Vertex.call 报未初始化。

    并发安全（High 1630）：锁覆盖整个 compile()（含原 compile 的 fresh_nodes
    快照 self.nodes.items() 与 _compile 的 reporter 注入/清理）。原 compile
    (graph.py:270-275) 遍历 self.nodes 建 fresh_nodes——若另一线程的 _compile
    正在注入/清理 reporter 到 self.nodes，会 Runtime 并发修改或快照进 reporter。
    锁放最外层（本函数），串行化同图 compile 的整个生命周期。
    """
    with _get_dyn_barrier_lock(self):
        compiled = _original_compile_entry(self, session, **kwargs)
        pregel = getattr(compiled, "_pregel", None)
        # 签名对等：原 compile(self, session, **kwargs)（graph.py:258，无 *args），
        # 原 compile 对每个 fresh vertex 调 fresh.init(session, **kwargs)（graph.py:274）。
        # 本函数签名 (self, session, **kwargs) 与原 compile 一致（未收窄），透传
        # **kwargs 给 Vertex.init 与原 compile 对普通节点的做法一致（Vertex.init
        # 接 session + **kwargs，graph.py:274 / vertex.py:90）。
        # compile() 可能返回不含 _pregel 的对象（缓存/降级/不同 core 线）。reporter
        # 节点仅由 _compile_nested_patched 注入到 self → 经 _compile → 进入 compiled
        # 的 _pregel.nodes；不含 _pregel 的返回对象不持有 reporter，无 reporter 须
        # init，也不会执行 reporter（无可执行节点），直接返回不抛 AttributeError。
        if pregel is None:
            return compiled
        # 只对**本次注入的 reporter**（func 的 _executable 是 _ConditionReporterComponent）
        # 补 init，不按前缀匹配——用户图里可能有同名前缀的普通节点（已由原 compile
        # 循环 init 过），按前缀匹配会重复 init（用户组件若 init 有副作用则双跑，Low 1854）。
        for _node_id, pnode in pregel.nodes.items():
            _exec = getattr(pnode.func, "_executable", None)
            if isinstance(_exec, _ConditionReporterComponent):
                pnode.func.init(session, **kwargs)
        return compiled


_original_forward_reachable: Any = None
_original_compile: Any = None
_original_compile_entry: Any = None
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
    global _original_compile, _original_compile_entry

    if _NESTED_PATCH_APPLIED:
        return False

    from openjiuwen.core.graph.graph import PregelGraph

    _original_forward_reachable = PregelGraph._forward_reachable
    _original_resolve_barrier_groups = PregelGraph._resolve_barrier_groups
    _original_build_branch_parent = PregelGraph._build_branch_parent
    _original_branch_root = PregelGraph._branch_root
    _original_compile = PregelGraph._compile
    _original_compile_entry = PregelGraph.compile

    PregelGraph._forward_reachable = _forward_reachable_patched  # type: ignore[assignment]
    PregelGraph._resolve_barrier_groups = _resolve_barrier_groups_hybrid  # type: ignore[assignment]
    PregelGraph._build_branch_parent = _build_branch_parent_patched  # type: ignore[assignment]
    PregelGraph._branch_root = staticmethod(_branch_root_patched)  # type: ignore[assignment]
    PregelGraph._compile = _compile_nested_patched  # type: ignore[assignment]
    PregelGraph.compile = _compile_with_reporter_init  # type: ignore[assignment]

    _NESTED_PATCH_APPLIED = True
    logger.info("nested_branch_barrier_patch applied")
    return True

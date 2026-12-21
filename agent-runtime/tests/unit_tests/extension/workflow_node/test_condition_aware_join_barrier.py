# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# pylint: disable=protected-access
"""Verify the condition-aware dynamic barrier for joins whose predecessors
belong to overlapping-but-different branch conditions.

Regression tests for the production incident (应急指挥调度--智能调阅):
``合并相同事件ids`` joins three loop-lane predecessors
(owned by {ctx-if, intent-b0, intent-b3}) and ``组装未来交通影响分析``
(owned by {ctx-if, intent-b3, intent-b4}). Neither side covers ALL
target-reaching conditions of the intent branch, so the static CNF resolver
merged them into one OR-group: the join fired as soon as the fastest loop
completed (before 组装未来交通), consumed empty inputs, and re-fired per late
arrival — the final output missed the 组装未来交通 part.

Correct semantics: fire ONCE after every predecessor that the current run
actually activates. The patch announces runtime branch outcomes via
``_cond_reporter__*`` control nodes and replaces the join's BarrierChannel
with ``_ConditionAwareBarrierChannel``:
- ctx-if run        → wait for {3 loops, 组装未来交通};
- intent-b0 run     → wait for {3 loops} only;
- intent-b4 run     → wait for {组装未来交通} only;
- branch path that activates no predecessor → barrier stays silent (the
  conditional edge's TriggerMessage fires the join instead).
"""
import asyncio

import pytest

from openjiuwen.core.graph.graph import PregelGraph
from openjiuwen.core.graph.pregel.base import BarrierMessage
from openjiuwen.core.graph.pregel.channels import BarrierChannel
from openjiuwen.core.workflow.components.flow.branch_router import BranchRouter

from jiuwen.extension.patches.parallel_branch_grouping_patch import (
    apply_parallel_branch_grouping_patch,
)
from jiuwen.extension.patches.nested_branch_barrier_patch import (
    _ConditionAwareBarrierChannel,
    _COND_REPORTER_PREFIX,
    _sanitize_barrier_id,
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


def _build_overlapping_topology():
    """最小复现智能调阅拓扑:前驱归属重叠但不相同的条件集合。"""
    # 判断(ctx): if → 当前事件(cur); default → 意图识别(intent)
    # intent: b0 → L2; b3 → L3, F2; b4 → F3; b1 → dead_end
    # cur → L1, F1                    # ctx-if 激活 loops + F 两条链
    # L1/L2/L3 (循环 lane 终端) → JOIN
    # F1/F2/F3 → F(组装未来交通) → JOIN
    # JOIN (wait_for_all) → END
    # 前驱归属(_forward_reachable 穿透 intent 全部分支,含过近似):
    # - L1: {(ctx, if)}
    # - L2: {(ctx, default), (intent, b0)}
    # - L3: {(ctx, default), (intent, b3)}
    # - F : {(ctx, if), (ctx, default), (intent, b3), (intent, b4)}
    # 静态 CNF 把四个前驱并进一个大 OR 组 → 任一到达即触发(缺陷)。
    g = _make_graph(
        ["ctx", "cur", "intent", "L1", "L2", "L3", "F1", "F2", "F3",
         "F", "JOIN", "END", "dead_end"],
        wait_for_all_ids={"JOIN"},
    )
    r_ctx = BranchRouter()
    r_ctx.add_branch("ctx_if()", ["cur"], branch_id="ctx-if")
    r_ctx.add_branch("True", ["intent"], branch_id="ctx-default")
    g.add_conditional_edges("ctx", r_ctx)
    g.register_branch_targets("ctx", {"cur", "intent"})

    r_intent = BranchRouter()
    r_intent.add_branch("b0()", ["L2"], branch_id="intent-b0")
    r_intent.add_branch("b3()", ["L3", "F2"], branch_id="intent-b3")
    r_intent.add_branch("b4()", ["F3"], branch_id="intent-b4")
    r_intent.add_branch("True", ["dead_end"], branch_id="intent-b1")
    g.add_conditional_edges("intent", r_intent)
    g.register_branch_targets(
        "intent", {"L2", "L3", "F2", "F3", "dead_end"}
    )

    g.add_edge("cur", "L1")
    g.add_edge("cur", "F1")
    g.add_edge("L1", "JOIN")
    g.add_edge("L2", "JOIN")
    g.add_edge("L3", "JOIN")
    g.add_edge("F1", "F")
    g.add_edge("F2", "F")
    g.add_edge("F3", "F")
    g.add_edge("F", "JOIN")
    g.add_edge("JOIN", "END")
    return g


def _find_dyn_channel(compiled):
    dyn = [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ]
    assert len(dyn) == 1, "expected exactly one condition-aware channel"
    return dyn[0]


def _join_dyn_channel(compiled):
    # JOIN 的条件感知通道（提取多条件筛选，规避 G.EXP.04 多子句推导式）。
    out = []
    for ch in compiled.channels:
        if not isinstance(ch, _ConditionAwareBarrierChannel):
            continue
        if ch.node_name == "JOIN":
            out.append(ch)
    return out


def _join_std_channel(compiled):
    # JOIN 的标准 BarrierChannel（非条件感知），提取多条件筛选规避 G.EXP.04。
    out = []
    for ch in compiled.channels:
        if not isinstance(ch, BarrierChannel):
            continue
        if isinstance(ch, _ConditionAwareBarrierChannel):
            continue
        if ch.node_name == "JOIN":
            out.append(ch)
    return out


def _reporter_id(g, join, bn, cond):
    # 与生产 reporter id 构造一致：bn/cond 经 _sanitize_barrier_id（带终止符转义，
    # - → _2d_，_ → _5f_），故 cond 参数须用生产 branch_id 原值（连字符 ctx-if）。
    # reporter id 是确定性的（join/bn/cond 拼接），无须扫 g.nodes（编译后
    # reporter 已从图实例清理，只在 compiled Pregel 里）。
    return (
        f"{_COND_REPORTER_PREFIX}{_sanitize_barrier_id(join)}"
        f"__{_sanitize_barrier_id(bn)}__{_sanitize_barrier_id(cond)}"
    )


def _accept(ch, sender):
    assert ch.accept(BarrierMessage(sender=sender, target=ch.key))


def test_join_gets_condition_aware_channel_and_reporters():
    """compile 后：JOIN 的 BarrierChannel 被替换，reporter 节点在 compiled Pregel。"""
    g = _build_overlapping_topology()
    compiled = g._compile()

    dyn = _find_dyn_channel(compiled)
    assert dyn.node_name == "JOIN"
    # reporter 是 per-compile 产物：编译后从图实例 self 清理，只在 compiled
    # Pregel 里（fresh vertex + 通道 + 选择器增强）。图实例 self 须干净，
    # 下次 compile 从干净图起步（review round 1-4 持久化污染根因）。
    reporters = [n for n in compiled.nodes if n.startswith("_cond_reporter__")]
    assert reporters, "reporter nodes must be in the compiled Pregel"
    # 图实例 reporter 已清理（不持久）
    assert not [n for n in g.nodes if n.startswith("_cond_reporter__")], (
        "graph instance must be clean of reporters after compile (ephemeral)")
    # compiled Pregel 的 channel 里 JOIN 已被替换为条件感知通道
    assert any(
        isinstance(ch, _ConditionAwareBarrierChannel) and ch.node_name == "JOIN"
        for ch in compiled.channels
    )


def test_static_cnf_still_merges_overlapping_preds_into_or_group():
    """缺陷仍存在于静态 resolver 输出中（这是动态 barrier 的触发前提）。"""
    g = _build_overlapping_topology()
    resolved = g._resolve_barrier_groups(
        "JOIN", [{"L1"}, {"L2"}, {"L3"}, {"F"}]
    )
    big_or = [grp for grp in resolved if len(grp) >= 2]
    assert any({"L1", "F"} <= grp or {"L2", "F"} <= grp for grp in big_or)


def test_ctx_if_run_waits_for_all_activated_preds():
    """ctx-if 运行：3 个循环 lane 与 F 都激活，任一先到不得触发。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    r_ctx_if = _reporter_id(g, "JOIN", "ctx", "ctx-if")
    _accept(ch, r_ctx_if)

    _accept(ch, "L1")
    assert not ch.is_ready(), "F not arrived yet — must not fire (bug symptom)"
    _accept(ch, "L2")
    _accept(ch, "L3")
    assert not ch.is_ready(), "F still pending — join must keep waiting"
    _accept(ch, "F")
    assert ch.is_ready(), "all activated predecessors arrived — fire once"


def test_intent_b0_run_waits_for_loops_only():
    """intent-b0 运行：只有 L2 激活，F 永不触发，barrier 不得死等 F。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b0"))
    _accept(ch, "L2")
    assert ch.is_ready(), "L2 is the only activated predecessor"


def test_intent_b4_run_waits_for_f_only():
    """intent-b4 运行：只有 F 激活，loops 永不触发。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b4"))
    _accept(ch, "F")
    assert ch.is_ready(), "F is the only activated predecessor"


def test_dead_branch_run_never_ready():
    """intent-b1 运行（无前驱激活）：JOIN 不在闭包中，barrier 永不就绪。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b1"))
    assert not ch.is_ready()


def test_unreported_relevant_branch_defers_readiness():
    """闭包中相关分支尚未播报（intent 未决策）时 defer，即使 L2 已到达。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, "L2")
    assert not ch.is_ready(), "intent still pending — defer"
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b0"))
    assert ch.is_ready()


def test_no_activated_pred_keeps_barrier_silent():
    """条件直连 join 且无前驱激活时 barrier 沉默（由 TriggerMessage 触发）。"""
    g = _build_overlapping_topology()
    # 追加 判断数量 风格分支：default 直连 JOIN（激活不了任何前驱）
    g.add_node("counter", _FakeExec())
    g.add_node("L4", _FakeExec())
    r_counter = BranchRouter()
    r_counter.add_branch("cnt()", ["L4"], branch_id="counter-if")
    r_counter.add_branch("True", ["JOIN"], branch_id="counter-default")
    g.add_conditional_edges("counter", r_counter)
    g.register_branch_targets("counter", {"L4", "JOIN"})
    g.add_edge("L4", "JOIN")
    compiled = g._compile()
    dyn = [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel) and ch.node_name == "JOIN"
    ]
    assert dyn, "JOIN must still be dynamically managed"
    ch = dyn[0]

    _accept(ch, _reporter_id(g, "JOIN", "counter", "counter-default"))
    assert not ch.is_ready(), (
        "no predecessor activated — barrier must stay silent so the join "
        "fires exactly once via the conditional TriggerMessage"
    )


def test_mutually_exclusive_or_join_keeps_standard_cnf():
    """纯互斥 if/default OR join 不受影响：保持标准 BarrierChannel。"""
    g = _make_graph(
        ["guard", "p1", "p2", "JOIN", "END"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond()", ["p1"], branch_id="guard-if")
    r.add_branch("True", ["p2"], branch_id="guard-default")
    g.add_conditional_edges("guard", r)
    g.register_branch_targets("guard", {"p1", "p2"})
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")
    g.add_edge("JOIN", "END")

    compiled = g._compile()
    join_barrier_channels = [
        ch for ch in compiled.channels
        if ch.node_name == "JOIN" and isinstance(ch, BarrierChannel)
    ]
    assert join_barrier_channels
    assert not [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ]
    assert not [n for n in g.nodes if n.startswith("_cond_reporter__")]


def test_standalone_plus_exclusive_join_keeps_standard_cnf():
    """always 前驱 + 互斥前驱的 join 已由 CNF 正确处理，不动态接管。"""
    g = _make_graph(
        ["start_node", "guard", "always_pred", "p1", "p2", "JOIN", "END"],
        wait_for_all_ids={"JOIN"},
    )
    r = BranchRouter()
    r.add_branch("cond()", ["p1"], branch_id="guard-if")
    r.add_branch("True", ["p2"], branch_id="guard-default")
    g.add_conditional_edges("guard", r)
    g.register_branch_targets("guard", {"p1", "p2"})
    g.add_edge("start_node", "always_pred")
    g.add_edge("always_pred", "JOIN")
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")
    g.add_edge("JOIN", "END")

    compiled = g._compile()
    join_barrier_channels = [
        ch for ch in compiled.channels
        if ch.node_name == "JOIN" and isinstance(ch, BarrierChannel)
    ]
    assert join_barrier_channels
    assert not [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ]


def test_consume_rearms_and_late_irrelevant_pred_does_not_refire():
    """触发一次后重武装；迟到且未被激活的前驱不会再次触发。"""
    g = _build_overlapping_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b0"))
    _accept(ch, "L2")
    assert ch.is_ready()
    ch.consume()

    _accept(ch, "F")
    assert not ch.is_ready(), (
        "F is not activated in the b0 run — its arrival must not re-fire "
        "the join (old OR-group re-armed and executed twice)"
    )


def _build_nested_guard_topology():
    """嵌套 guard 早退拓扑:outer-default→inner_guard,inner-default→early_end 不到 JOIN。"""
    # p1/p2 经 fork 都必到 JOIN(两条到 JOIN 的路径都激活 p1+p2)。
    # 静态 CNF 误把 p1/p2 合并成单 OR 组 [{p1,p2}](hybrid 静态分组的缺陷),
    # 动态 barrier 接管后 is_ready 应保持 AND 语义(等两个都到)。
    g = _make_graph(
        [
            "outer_guard", "outer_if", "inner_guard",
            "inner_if", "early_end", "fork", "p1", "p2", "JOIN",
        ],
        wait_for_all_ids={"JOIN"},
    )
    outer = BranchRouter()
    outer.add_branch("cond_outer()", ["outer_if"], branch_id="outer-if")
    outer.add_branch("True", ["inner_guard"], branch_id="outer-default")
    g.add_conditional_edges("outer_guard", outer)
    g.register_branch_targets("outer_guard", {"outer_if", "inner_guard"})

    inner = BranchRouter()
    inner.add_branch("cond_inner()", ["inner_if"], branch_id="inner-if")
    inner.add_branch("True", ["early_end"], branch_id="inner-default")
    g.add_conditional_edges("inner_guard", inner)
    g.register_branch_targets("inner_guard", {"inner_if", "early_end"})

    g.add_edge("outer_if", "fork")
    g.add_edge("inner_if", "fork")
    g.add_edge("fork", "p1")
    g.add_edge("fork", "p2")
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")
    return g


def test_nested_guard_outer_if_path_waits_for_both_siblings():
    """outer-if 路径：p1/p2 都激活，p1 单到不触发，p1+p2 到才触发（AND 语义）。"""
    g = _build_nested_guard_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "outer_guard", "outer-if"))
    _accept(ch, "p1")
    assert not ch.is_ready(), "outer-if: p1 alone must NOT fire (AND, not OR)"
    _accept(ch, "p2")
    assert ch.is_ready(), "outer-if: p1+p2 both arrived — fire once"


def test_nested_guard_inner_if_path_waits_for_both_siblings():
    """outer-default + inner-if 路径：p1/p2 仍都激活，保持 AND（等两个）。"""
    g = _build_nested_guard_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "outer_guard", "outer-default"))
    _accept(ch, _reporter_id(g, "JOIN", "inner_guard", "inner-if"))
    _accept(ch, "p1")
    assert not ch.is_ready(), "outer-default+inner-if: p1 alone must NOT fire"
    _accept(ch, "p2")
    assert ch.is_ready(), "outer-default+inner-if: p1+p2 both arrived — fire once"


def test_nested_guard_inner_default_early_exit_keeps_barrier_silent():
    """outer-default + inner-default（早退 early_end）：无前驱激活，barrier 沉默。"""
    g = _build_nested_guard_topology()
    compiled = g._compile()
    ch = _find_dyn_channel(compiled)

    _accept(ch, _reporter_id(g, "JOIN", "outer_guard", "outer-default"))
    _accept(ch, _reporter_id(g, "JOIN", "inner_guard", "inner-default"))
    assert not ch.is_ready(), (
        "inner-default early-exit activates no predecessor — barrier must "
        "stay silent (join not reached on this path)"
    )


class _MockState:
    def commit(self):
        pass


class _MockCheckpointer:
    @staticmethod
    def graph_store():
        return None


class _MockSession:
    @staticmethod
    def state():
        return _MockState()

    @staticmethod
    def checkpointer():
        return _MockCheckpointer()


def test_compile_path_reporters_registered_and_initialized(monkeypatch):
    """compile() 生产路径:reporter 进 compiled 且被 init(覆盖 _compile() 绕过的链路点)。"""
    # 基线全用 g._compile()(nodes=None→用 self.nodes),绕过 compile() 注入的
    # fresh_nodes;本测试走真实 compile(),钉住 reporter 注入 fresh_nodes、channel
    # swap、reporter fresh vertex init 三个链路点。
    # FakeExec 非 WorkflowComponent 无法走真实 init；monkeypatch 记录被 init 的
    # Vertex **实例**（不只记 node_id 字符串），断言被 init 的 Vertex 就是 compiled
    # Pregel 里该 reporter 的 PregelNode.func（同一对象），而非仅 id 字符串匹配——
    # 否则 init 落到错误 Vertex 实例（如 build 期壳 vertex）时仅比对 id 发现不了。
    from openjiuwen.core.graph.vertex import Vertex
    inited_vertices = []
    monkeypatch.setattr(
        Vertex, "init",
        lambda self, session, **kw: inited_vertices.append(self) or True,
    )
    g = _build_overlapping_topology()
    compiled = g.compile(_MockSession())
    pregel = compiled._pregel  # pylint: disable=protected-access
    dyn = [ch for ch in pregel.channels if isinstance(ch, _ConditionAwareBarrierChannel)]
    reporters = [n for n in pregel.nodes if n.startswith(_COND_REPORTER_PREFIX)]
    assert dyn, "compile() path: JOIN must get condition-aware channel"
    assert reporters, "compile() path: reporters must be in compiled"
    # 每个 reporter 的 PregelNode.func（执行对象 Vertex）须恰好被 init 一次，
    # 且被 init 的就是 pregel 里那个（同一对象身份），非 build 期壳 vertex。
    for rid in reporters:
        exec_vertex = pregel.nodes[rid].func
        assert exec_vertex in inited_vertices, (
            f"reporter {rid}'s exec vertex (PregelNode.func) must be init")


def test_compile_init_kwargs_forwarded_uniformly(monkeypatch):
    """reporter 的 Vertex.init 收到的 kwargs 须与其他节点一致（1750）。"""
    # 传入真实 kwargs（context）——空 kwargs 时 key_sets={frozenset()} 恒真，
    # 无法发现实现把 kwargs 丢掉（如 pnode.func.init(session) 不传 kwargs）。
    # 传 context 并断言所有 init（含 reporter）收到的 kw 含同一 context。
    from openjiuwen.core.graph.vertex import Vertex
    seen = []

    def _record_init(self, session, **kw):
        seen.append(kw)
        return True

    monkeypatch.setattr(Vertex, "init", _record_init)
    g = _build_overlapping_topology()
    marker = object()
    compiled = g.compile(_MockSession(), context=marker)
    pregel = compiled._pregel  # pylint: disable=protected-access
    reporters = [n for n in pregel.nodes if n.startswith(_COND_REPORTER_PREFIX)]
    assert reporters, "reporters must be in compiled"
    # seen 非空（防 compile 不调 Vertex.init 时测试空转通过）+ 条数 >= reporter 数
    assert seen, "Vertex.init must be called (seen empty = compile skipped init)"
    assert len(seen) >= len(reporters), (
        f"init calls ({len(seen)}) must cover all reporters ({len(reporters)})")
    # 所有 init 调用（含 reporter + 普通节点）的 kwargs 须含同一 context（marker）
    # —— 与原 compile 对所有节点透传同一 kwargs 一致，无收窄/丢弃。
    assert all(kw.get("context") is marker for kw in seen), (
        f"all Vertex.init calls must receive uniform context kwargs: {seen}")


def test_loop_multi_round_ready_consume_reready():
    """循环场景:播报→ready→consume→换条件再播报→ready,验证 consume 后状态干净。"""
    g = _build_overlapping_topology()
    ch = _find_dyn_channel(g._compile())
    # 第1轮:intent-b0(仅 L2 激活)
    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b0"))
    _accept(ch, "L2")
    assert ch.is_ready(), "round 1 (intent-b0) ready"
    ch.consume()
    # 第2轮:intent-b4(仅 F 激活),验证 consume 未泄漏上轮 reporter/前驱
    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b4"))
    assert not ch.is_ready(), "round 2: F not arrived yet"
    _accept(ch, "F")
    assert ch.is_ready(), "round 2 (intent-b4) ready after consume"


def test_restore_preserves_received_across_resume():
    """snapshot/restore 跨 resume 保持 received,恢复后可继续就绪。"""
    g = _build_overlapping_topology()
    ch = _find_dyn_channel(g._compile())
    _accept(ch, _reporter_id(g, "JOIN", "ctx", "ctx-default"))
    snap = ch.snapshot()
    ch.consume()
    assert not ch.is_ready(), "consumed — not ready"
    ch.restore(snap)
    _accept(ch, _reporter_id(g, "JOIN", "intent", "intent-b0"))
    _accept(ch, "L2")
    assert ch.is_ready(), "restored state must allow ready"


def test_duplicate_barrier_message_idempotent():
    """重复 BarrierMessage(同 sender)不重复加,received 保持单元素。"""
    g = _build_overlapping_topology()
    ch = _find_dyn_channel(g._compile())
    reporter = _reporter_id(g, "JOIN", "ctx", "ctx-default")
    assert ch.accept(BarrierMessage(sender=reporter, target=ch.key))
    assert not ch.accept(BarrierMessage(sender=reporter, target=ch.key))
    assert len(ch.received) == 1


def test_standalone_pred_join_keeps_static_cnf():
    """含 standalone 前驱的 defective join 回退静态 CNF（P2-2）。"""
    # parallel patch 已将 standalone 独立成 AND 组（S-only 不就绪）；
    # 动态 barrier 的 is_ready 在 standalone 先到、无 reporter 时会提前就绪
    # → join 提前执行丢数据，故含 standalone 前驱时保守回退静态 CNF。
    g = _build_overlapping_topology()
    g.add_node("S", _FakeExec())
    g.add_edge("ctx", "S")
    g.add_edge("S", "JOIN")
    compiled = g._compile()
    assert _join_std_channel(compiled), (
        "standalone+defective join should keep standard BarrierChannel")
    assert not _join_dyn_channel(compiled)
    assert not [n for n in g.nodes if n.startswith(_COND_REPORTER_PREFIX)]


def _build_overlapping_with_dup_cond_targets():
    """defective join(L1/F 共触发) + intent b3/b4 条件目标重叠(L3)。"""
    g = _make_graph(
        ["ctx", "cur", "intent", "L1", "L2", "L3", "F1", "F2", "F3",
         "F", "JOIN", "END", "dead_end"],
        wait_for_all_ids={"JOIN"},
    )
    r_ctx = BranchRouter()
    r_ctx.add_branch("ctx_if()", ["cur"], branch_id="ctx-if")
    r_ctx.add_branch("True", ["intent"], branch_id="ctx-default")
    g.add_conditional_edges("ctx", r_ctx)
    g.register_branch_targets("ctx", {"cur", "intent"})
    r_intent = BranchRouter()
    r_intent.add_branch("b0()", ["L2"], branch_id="intent-b0")
    r_intent.add_branch("b3()", ["L3", "F2"], branch_id="intent-b3")
    r_intent.add_branch("b4()", ["L3", "F3"], branch_id="intent-b4")
    r_intent.add_branch("True", ["dead_end"], branch_id="intent-b1")
    g.add_conditional_edges("intent", r_intent)
    g.register_branch_targets("intent", {"L2", "L3", "F2", "F3", "dead_end"})
    g.add_edge("cur", "L1")
    g.add_edge("cur", "F1")
    g.add_edge("L1", "JOIN")
    g.add_edge("L2", "JOIN")
    g.add_edge("L3", "JOIN")
    g.add_edge("F1", "F")
    g.add_edge("F2", "F")
    g.add_edge("F3", "F")
    g.add_edge("F", "JOIN")
    g.add_edge("JOIN", "END")
    return g


def test_overlapping_cond_targets_keeps_static_cnf():
    """defective join + 条件目标重叠 → 回退静态 CNF（P2-1a）。"""
    # _make_reporter_augmented_selector 用目标集求交反推条件，重叠时
    # 选中某条件会错播其他条件的 reporter；保守回退静态 CNF。
    g = _build_overlapping_with_dup_cond_targets()
    compiled = g._compile()
    assert not _join_dyn_channel(compiled), (
        "overlapping cond targets should skip dynamic takeover (P2-1a)")
    assert _join_std_channel(compiled)


def test_repeated_compile_keeps_takeover_and_no_deadlock():
    """同图反复 compile 不污染规划（Medium）：reporter 不被当作 join 前驱。"""
    # loop body 图被每轮 compile 一次；reporter 持久写回 self.edges 后，
    # 若计入 wait_sources 当 join 前驱，会归入 standalone_preds 致死锁。
    # 修复（round4 根因）：reporter 改 per-compile 临时——编译后从 self.nodes/
    # self.edges 清除，下次 compile 从干净图起步（reader 不必逐个过滤 reporter）。
    g = _build_overlapping_topology()
    g._compile()
    compiled = g._compile()
    # 图实例 reporter 已清理（不持久），下次 compile 从干净图起步
    assert not [n for n in g.nodes if n.startswith(_COND_REPORTER_PREFIX)], (
        "graph instance must be clean of reporters after compile (ephemeral)")
    assert not [s for (s, _t) in g.edges
                if isinstance(s, str) and s.startswith(_COND_REPORTER_PREFIX)], (
        "graph instance edges must be clean of reporters after compile")
    dyn = _join_dyn_channel(compiled)
    assert dyn, "2nd compile must still take over (graph clean → not polluted)"
    ch = dyn[0]
    assert not [
        p for p in ch._preds if p.startswith(_COND_REPORTER_PREFIX)
    ], "reporters must not be counted as join predecessors"
    # ctx-if run: only ctx-if reporter + activated preds arrive → not deadlocked
    rid = _reporter_id(g, "JOIN", "ctx", "ctx-if")
    for s in [rid, "L1", "L2", "L3", "F"]:
        ch.accept(BarrierMessage(sender=s, target=ch.key))
    assert ch.is_ready(), "2nd-compile ctx-if run must not deadlock"


def test_sanitized_reporter_ids_do_not_collide():
    """仅清洗字符不同的 join id 不碰撞（Low）：join-a 与 join_a 可区分。"""
    a = _sanitize_barrier_id("join-a")
    b = _sanitize_barrier_id("join_a")
    assert a != b, f"join-a and join_a must not collide: {a!r}"
    # 下划线转义不与字段分隔符 __ 冲突（分隔符不出现在转义字段内）
    assert "__" not in _sanitize_barrier_id("join-a")
    assert "__" not in _sanitize_barrier_id("join_a")


def test_sanitized_reporter_ids_no_termination_ambiguity():
    """带终止符转义消除多字节字符定长歧义（Low 58）。"""
    # 旧 :04x 对 ord>0xFFFF 非定长（emoji 0x1F600 → _1f600 5 位），可能与
    # 多字符序列歧义。带终止符转义 _{hex}_ 有明确边界，任何多字符序列不歧义。
    # 转义字段内不出现 __（字段分隔符），分隔符与转义不冲突。
    emoji = _sanitize_barrier_id("\U0001f600")     # 0x1F600 → _1f600_
    assert emoji == "_1f600_"
    assert "__" not in emoji
    # 不同码位清洗后不同（无碰撞）
    assert _sanitize_barrier_id("a-b") != _sanitize_barrier_id("a_b")
    assert _sanitize_barrier_id("a-b") != _sanitize_barrier_id("a.b")
    # 转义字段内不含 __（分隔符不混淆）
    for sample in ["join-a", "join_a", "a-b_c.d", "\U0001f600", "，"]:
        assert "__" not in _sanitize_barrier_id(sample)


def test_empty_or_filtered_cond_target_keeps_static_cnf():
    """相关分支某条件目标集为空或全被 Step3 过滤 → 回退静态 CNF。

    合并 Medium#2（目标全被 Step3 过滤）+ Low 917（目标集空）guard：
    `not cond_tset or cond_tset <= targets_to_skip`。reporter 不可达则不接管。
    本测试钉住空目标集情形（Low 917）；Medium#2 的"全过滤"分支同 guard 覆盖。
    无 standalone 前驱：JOIN 前驱全是条件归属，走到被测 guard（不被 P2-2 先拦截）。
    """
    # 空 target 臂的 reporter 永不触发（_augment 无目标可交）→ defer 死锁。
    g = _make_graph(
        ["ctx", "intent", "L2", "L3", "JOIN", "END", "dead_end"],
        wait_for_all_ids={"JOIN"},
    )
    r_ctx = BranchRouter()
    r_ctx.add_branch("ctx_if()", [], branch_id="ctx-if")  # 空目标臂
    r_ctx.add_branch("True", ["intent"], branch_id="ctx-default")
    g.add_conditional_edges("ctx", r_ctx)
    g.register_branch_targets("ctx", {"intent"})
    r_intent = BranchRouter()
    r_intent.add_branch("b0()", ["L2"], branch_id="intent-b0")
    r_intent.add_branch("b3()", ["L3"], branch_id="intent-b3")
    r_intent.add_branch("True", ["dead_end"], branch_id="intent-b1")
    g.add_conditional_edges("intent", r_intent)
    g.register_branch_targets("intent", {"L2", "L3", "dead_end"})
    g.add_edge("L2", "JOIN")
    g.add_edge("L3", "JOIN")
    g.add_edge("JOIN", "END")
    compiled = g._compile()
    assert not _join_dyn_channel(compiled), (
        "empty/filtered cond target should skip dynamic takeover (Medium#2 + Low 917)")
    assert _join_std_channel(compiled)


def test_defective_join_with_standalone_pred_keeps_cnf():
    """defective join + 真实 standalone 前驱 → 回退静态 CNF（High 1074 不可达性）。

    is_ready 允许 standalone 前驱到达替代 closure 到达 join，理论上会提前执行；
    但 P2-2 guard（含 standalone 前驱 → 回退 CNF）使此类 join 不被接管，
    is_ready 在该路径上不被执行 → 1074 不可达。本测试钉住该不可达性：
    含 standalone 前驱的 defective join 走静态 CNF（不接管），无提前执行风险。
    """
    g = _build_overlapping_topology()
    g.add_node("S", _FakeExec())
    g.add_edge("ctx", "S")
    g.add_edge("S", "JOIN")  # S 是真实 standalone 前驱（不归属任何条件）
    compiled = g._compile()
    assert not _join_dyn_channel(compiled), (
        "defective join + standalone pred should keep static CNF (P2-2 guard)")
    assert _join_std_channel(compiled), (
        "JOIN must use standard BarrierChannel (not condition-aware)")



def test_compile_exception_cleans_reporters_from_graph():
    """Step 2-5 抛异常时 finally 也清理 reporter（Medium 1718）。"""
    # 模拟 _original_compile 抛异常：Step 1.7 已注入 reporter 到 self，
    # 若 finally 不清理，reporter 残留在 self 污染下次 compile。验证 finally 还原。
    import jiuwen.extension.patches.nested_branch_barrier_patch as P
    g = _build_overlapping_topology()
    orig = P._original_compile

    def _boom(self, *a, **kw):
        raise RuntimeError("simulated compile failure")

    P._original_compile = _boom
    try:
        raised = False
        try:
            g._compile()
        except RuntimeError:
            raised = True
        assert raised, "simulated _original_compile failure should propagate"
        rep_nodes = [n for n in g.nodes if n.startswith(_COND_REPORTER_PREFIX)]
        rep_edges = [s for (s, _t) in g.edges
                     if isinstance(s, str) and s.startswith(_COND_REPORTER_PREFIX)]
        assert not rep_nodes, (
            "finally must clean reporters from self.nodes on exception (Medium 1718)")
        assert not rep_edges, (
            "finally must clean reporters from self.edges on exception (Medium 1718)")
    finally:
        P._original_compile = orig


def test_cyclic_topology_branch_keeps_static_cnf():
    """环上相关分支 → 回退静态 CNF（Medium 901，SCC 级判环）。"""
    # bn → (if:C,F)/(default:D)；C,F,D → JOIN；JOIN→E→A→bn 构成环。
    # bn 在环上 → 条件可达性被污染 → SCC 级判环回退静态 CNF。
    g = PregelGraph()
    for nid in ["A", "bn", "C", "D", "F", "JOIN", "E"]:
        g.add_node(nid, _FakeExec(), wait_for_all=(nid == "JOIN"))
    r = BranchRouter()
    r.add_branch("cond()", ["C", "F"], branch_id="bn-if")
    r.add_branch("True", ["D"], branch_id="bn-default")
    g.add_conditional_edges("bn", r)
    g.register_branch_targets("bn", {"C", "D", "F"})
    g.add_edge("A", "bn")
    g.add_edge("C", "JOIN")
    g.add_edge("D", "JOIN")
    g.add_edge("F", "JOIN")
    g.add_edge("JOIN", "E")
    g.add_edge("E", "A")  # 环：JOIN→E→A→bn
    compiled = g._compile()
    assert not _join_dyn_channel(compiled), (
        "cyclic branch should skip dynamic takeover (Medium 901)")
    assert _join_std_channel(compiled)


def test_concurrent_compile_no_reporter_leak():
    """并发 compile 同图实例 → 生产代码内部 RLock 串行化（High 1630）。

    验证生产代码 _compile_nested_patched/_compile_with_reporter_init 内部的
    per-instance RLock 真实存在并串行化 compile（而非测试侧持锁掩盖）：
    monkeypatch _original_compile 包裹计数器，断言并发峰值 == 1（同一时刻最多
    1 个线程在 _original_compile 内）——若内部 RLock 缺失/失效，峰值 > 1。
    不在测试侧持 _get_dyn_barrier_lock（否则串行化由测试提供，无法区分生产有锁/无锁）。
    """
    import threading
    import jiuwen.extension.patches.nested_branch_barrier_patch as P
    g = _build_overlapping_topology()
    _compile_errors = []
    _concurrent = {"count": 0, "peak": 0}
    _conc_lock = threading.Lock()
    _orig = P._original_compile

    def _counting_compile(self, *a, **kw):
        with _conc_lock:
            _concurrent["count"] += 1
            _concurrent["peak"] = max(_concurrent["peak"], _concurrent["count"])
        try:
            # 微延迟让无锁时线程必重叠（_original_compile 本身很快，不加延迟
            # 线程可能恰好不重叠 → peak==1 无法区分有锁/无锁）。
            import time
            time.sleep(0.01)
            return _orig(self, *a, **kw)
        finally:
            with _conc_lock:
                _concurrent["count"] -= 1

    P._original_compile = _counting_compile

    def _compile_once():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            g._compile()
        except Exception as exc:
            _compile_errors.append(exc)
        finally:
            loop.close()
            asyncio.set_event_loop(None)

    try:
        threads = [threading.Thread(target=_compile_once) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        P._original_compile = _orig
    assert not _compile_errors, (
        f"concurrent _compile must all succeed (RLock serializes): errors={_compile_errors}")
    # 内部 RLock 串行化 → _original_compile 并发峰值 == 1（若 RLock 缺失/失效则 > 1）
    assert _concurrent["peak"] == 1, (
        f"production RLock must serialize compile (peak concurrent _original_compile "
        f"calls must be 1): peak={_concurrent['peak']}")
    # 编译后图实例干净（reporter 清理）
    assert not [n for n in g.nodes if n.startswith(_COND_REPORTER_PREFIX)], (
        "graph instance must be clean after concurrent compiles")


def test_co_fire_on_dominating_branch_is_defective():
    """共同分支支配（同条件必共触发）+ 另一分支互斥 → 仍 defective（Medium 957）。

    p1,p2 共同分支 A（a1→p1,p2 同条件=共触发）+ B（b1→p1,b2→p2 互斥）。
    旧 any() 判互斥→defective=False 漏判；改 all() 后 A 共触发→defective=True。
    """
    g = _make_graph(
        ["A", "B", "p1", "p2", "JOIN", "END"],
        wait_for_all_ids={"JOIN"},
    )
    r_a = BranchRouter()
    r_a.add_branch("a1()", ["p1", "p2"], branch_id="A-a1")
    r_a.add_branch("True", ["END"], branch_id="A-default")
    g.add_conditional_edges("A", r_a)
    g.register_branch_targets("A", {"p1", "p2", "END"})
    r_b = BranchRouter()
    r_b.add_branch("b1()", ["p1"], branch_id="B-b1")
    r_b.add_branch("True", ["p2"], branch_id="B-b2")
    g.add_conditional_edges("B", r_b)
    g.register_branch_targets("B", {"p1", "p2"})
    g.add_edge("A", "B")
    g.add_edge("p1", "JOIN")
    g.add_edge("p2", "JOIN")
    g.add_edge("JOIN", "END")
    compiled = g._compile()
    assert _join_dyn_channel(compiled), (
        "dominating co-fire branch → defective → dynamic takeover (Medium 957)")


def test_sanitized_id_escapes_non_ascii_alnum():
    """非 ASCII 字母数字（中文/全角）转义为 _{hex}_，不原样保留（Low 62）。"""
    # ch.isalnum() 对中文/全角返回 True 会原样保留（节点 id 用于 checkpoint
    # 键/路径/追踪可能出问题）；用 ch.isascii() and ch.isalnum() 真正仅保留 ASCII。
    assert _sanitize_barrier_id("路") == "_8def_"
    assert _sanitize_barrier_id("join路") == "join_8def_"
    # ASCII 字母数字仍原样保留
    assert _sanitize_barrier_id("join123") == "join123"
    assert _sanitize_barrier_id("JOIN") == "JOIN"


def test_snapshot_is_sorted_for_reproducible_checkpoint():
    """snapshot 返回 sorted，checkpoint 可复现（Low 1191）。"""
    g = _build_overlapping_topology()
    ch = _find_dyn_channel(g._compile())
    # 接受多个 reporter（无序），snapshot 须排序
    for rid in [_reporter_id(g, "JOIN", "ctx", "ctx-default"),
                _reporter_id(g, "JOIN", "intent", "intent-b0"),
                _reporter_id(g, "JOIN", "intent", "intent-b3")]:
        ch.accept(BarrierMessage(sender=rid, target=ch.key))
    snap = ch.snapshot()
    assert snap == sorted(snap), (
        f"snapshot must be sorted for reproducible checkpoint: {snap}")
    # restore 还原为 set，功能不变
    ch.consume()
    ch.restore(snap)
    assert ch.received == set(snap)


def test_reporter_id_collision_with_user_node_keeps_static_cnf():
    """reporter id 与用户图既有节点同名 → 回退静态 CNF（Low 1693）。"""
    # 用户图里已有节点恰好与生成的 reporter id 同名 → Step1.7 跳过 add_node/add_edge
    # 但 reporter_to_cond 仍建映射 → 该条件永远不以 BarrierMessage 送达 → 死锁。
    # 修复：id 冲突时保守回退 CNF。构造同名用户节点验证回退。
    g = _build_overlapping_topology()
    # 预置一个与某 reporter id 同名的用户节点
    colliding = _reporter_id(g, "JOIN", "ctx", "ctx-if")
    g.add_node(colliding, _FakeExec())
    compiled = g._compile()
    assert not _join_dyn_channel(compiled), (
        "reporter id colliding with user node should skip (Low 1693)")
    assert _join_std_channel(compiled)


def test_list_source_edge_cleanup_no_typeerror():
    """list-source 扇出边清理不抛 TypeError（Medium 1829）。

    self.edges 含 [[a,b], tgt] 形态（list-source 扇出边）；旧版
    `_edge[0] if isinstance(tuple) else _edge` 把整条边当 src →
    any(s in injected_reporters for s in [a,b] 的 s=[a,b]) → TypeError。
    """
    g = _build_overlapping_topology()
    # 临时插入一条 list-source 扇出边，模拟该边形态
    g.edges.append([["cur", "intent"], "JOIN"])
    # compile 须不抛 TypeError（finally 清理 list-source 边安全）
    compiled = g._compile()
    assert _join_dyn_channel(compiled), "dynamic takeover should still work"
    # 图实例干净（reporter 清理，list-source 边保留或被 reporter 过滤不炸）
    assert not [n for n in g.nodes if n.startswith(_COND_REPORTER_PREFIX)]

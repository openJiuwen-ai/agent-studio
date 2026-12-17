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


def _reporter_id(g, join, bn, cond):
    # 与生产 reporter id 构造一致：bn/cond 经 _sanitize_barrier_id（不可逆，
    # - → _2d，_ → _5f），故 cond 参数须用生产 branch_id 原值（连字符 ctx-if）。
    prefix = (
        f"{_COND_REPORTER_PREFIX}{_sanitize_barrier_id(join)}"
        f"__{_sanitize_barrier_id(bn)}__{_sanitize_barrier_id(cond)}"
    )
    for nid in g.nodes:
        if nid == prefix or nid.startswith(prefix):
            return nid
    raise AssertionError(f"reporter not found for ({bn}, {cond})")


def _accept(ch, sender):
    assert ch.accept(BarrierMessage(sender=sender, target=ch.key))


def test_join_gets_condition_aware_channel_and_reporters():
    """compile 后：JOIN 的 BarrierChannel 被替换，reporter 节点已注册。"""
    g = _build_overlapping_topology()
    compiled = g._compile()

    dyn = _find_dyn_channel(compiled)
    assert dyn.node_name == "JOIN"
    reporters = [n for n in g.nodes if n.startswith("_cond_reporter__")]
    assert reporters, "reporter nodes must be registered on the graph"

    # 关闭包使用的 join 边仍然存在（reporter → JOIN）
    assert any(
        src.startswith("_cond_reporter__") and tgt == "JOIN"
        for (src, tgt) in g.edges
        if isinstance(src, str)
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
    # FakeExec 非 WorkflowComponent 无法走真实 init；monkeypatch 仅记录 init
    # 被调，验证 reporter fresh vertex 进入 init 流程（非验证 init 成功）。
    from openjiuwen.core.graph.vertex import Vertex
    inits = []
    monkeypatch.setattr(
        Vertex, "init",
        lambda self, session, **kw: inits.append(self._node_id) or True,
    )
    g = _build_overlapping_topology()
    compiled = g.compile(_MockSession())
    pregel = compiled._pregel  # pylint: disable=protected-access
    dyn = [ch for ch in pregel.channels
           if isinstance(ch, _ConditionAwareBarrierChannel)]
    reporters = [n for n in pregel.nodes
                 if n.startswith(_COND_REPORTER_PREFIX)]
    assert dyn, "compile() path: JOIN must get condition-aware channel"
    assert reporters, "compile() path: reporters must be in compiled"
    assert all(r in inits for r in reporters), "reporter fresh vertex must be init"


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
    join_std = [
        ch for ch in compiled.channels
        if isinstance(ch, BarrierChannel)
        and not isinstance(ch, _ConditionAwareBarrierChannel)
        and ch.node_name == "JOIN"
    ]
    assert join_std, "standalone+defective join should keep standard BarrierChannel"
    assert not [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ]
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
    assert not [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ], "overlapping cond targets should skip dynamic takeover (P2-1a)"
    assert [
        ch for ch in compiled.channels
        if isinstance(ch, BarrierChannel)
        and not isinstance(ch, _ConditionAwareBarrierChannel)
        and ch.node_name == "JOIN"
    ]


def test_repeated_compile_keeps_takeover_and_no_deadlock():
    """同图反复 compile 不污染规划（Medium）：reporter 不被当作 join 前驱。"""
    # loop body 图被每轮 compile 一次；reporter 持久写回 self.edges 后，
    # 若计入 wait_sources 当 join 前驱，会归入 standalone_preds 致死锁。
    # 修复：规划时从 wait_sources 剔除 reporter 前驱 → 反复 compile 规划一致。
    g = _build_overlapping_topology()
    g._compile()
    compiled = g._compile()
    dyn = [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
        and ch.node_name == "JOIN"
    ]
    assert dyn, "2nd compile must still take over (reporters not counted as preds)"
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


def _build_overlapping_with_waitnode_cond_target():
    """defective join + 某分支条件目标全是 wait 节点（被 Step3 过滤）。

    在 _build_overlapping_topology 基础上，把 ctx-if 的目标 cur 改成 JOIN
    （wait 节点）→ Step3 过滤掉 cur → ctx-if 的 reporter 永不触发。
    """
    g = _make_graph(
        ["ctx", "cur", "intent", "L1", "L2", "L3", "F1", "F2", "F3",
         "F", "JOIN", "END", "dead_end"],
        wait_for_all_ids={"JOIN"},
    )
    r_ctx = BranchRouter()
    # ctx-if 直接指向 JOIN（wait 节点，会被 Step3 过滤）
    r_ctx.add_branch("ctx_if()", ["JOIN"], branch_id="ctx-if")
    r_ctx.add_branch("True", ["intent"], branch_id="ctx-default")
    g.add_conditional_edges("ctx", r_ctx)
    g.register_branch_targets("ctx", {"JOIN", "intent"})
    r_intent = BranchRouter()
    r_intent.add_branch("b0()", ["L2"], branch_id="intent-b0")
    r_intent.add_branch("b3()", ["L3", "F2"], branch_id="intent-b3")
    r_intent.add_branch("b4()", ["F3"], branch_id="intent-b4")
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


def test_waitnode_cond_target_keeps_static_cnf():
    """相关分支条件目标全被 Step3 过滤 → 回退静态 CNF（Medium#2）。"""
    # ctx-if 目标 JOIN（wait 节点）被 Step3 过滤 → ctx-if reporter 永不触发；
    # 若接管，is_ready 会 defer 等 ctx-if 播报 → 死锁。保守回退静态 CNF。
    g = _build_overlapping_with_waitnode_cond_target()
    compiled = g._compile()
    assert not [
        ch for ch in compiled.channels
        if isinstance(ch, _ConditionAwareBarrierChannel)
    ], "wait-node cond target should skip dynamic takeover (Medium#2)"


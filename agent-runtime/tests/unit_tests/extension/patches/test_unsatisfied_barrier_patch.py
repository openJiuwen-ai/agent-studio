# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""unsatisfied_barrier_patch 单测：孤儿车道哨兵识别与步循环包装。"""
# pylint: disable=protected-access
import types

import openjiuwen.core.workflow  # noqa: F401  # 打断 openjiuwen 循环 import
import pytest

from openjiuwen.core.graph.pregel.base import BarrierMessage
from openjiuwen.core.graph.pregel.channels import BarrierChannel, ChannelManager
from openjiuwen.core.graph.pregel.constants import NS
from openjiuwen.core.graph.pregel.engine import PregelLoop

from jiuwen.extension.patches import unsatisfied_barrier_patch as patch
from jiuwen.extension.patches.unsatisfied_barrier_patch import (
    apply_unsatisfied_barrier_patch,
    find_orphan_lane_done_barriers,
)


def _manager(name: str, groups: list[set[str]], arrived: list[str]) -> ChannelManager:
    channel = BarrierChannel(len(groups), groups)
    channel.name = name
    for sender in arrived:
        channel.accept(BarrierMessage(sender=sender, target=name))
    return ChannelManager([channel])


def test_partial_barrier_holding_lane_done_is_reported():
    manager = _manager("J", [{"_parallel_done__pg__J__T1"}, {"_parallel_done__pg__J__T2"}], ["_parallel_done__pg__J__T2"])
    stalls = find_orphan_lane_done_barriers(manager)
    assert stalls == [{
        "node": "J",
        "arrived_lane_done": ["_parallel_done__pg__J__T2"],
        "unsatisfied_groups": [["_parallel_done__pg__J__T1"]],
        "received": ["_parallel_done__pg__J__T2"],
    }]


def test_satisfied_or_sentinel_free_barriers_are_ignored():
    ready = _manager("J", [{"_parallel_done__pg__J__T1"}, {"b"}], ["_parallel_done__pg__J__T1", "b"])
    assert find_orphan_lane_done_barriers(ready) == []
    # 普通分支节点部分到达：不属于并行汇聚场景，不报错
    plain = _manager("J", [{"a"}, {"b"}], ["a"])
    assert find_orphan_lane_done_barriers(plain) == []
    empty = _manager("J", [{"a"}, {"b"}], [])
    assert find_orphan_lane_done_barriers(empty) == []


@pytest.mark.asyncio
async def test_graph_end_with_orphan_lane_done_raises(monkeypatch):
    apply_unsatisfied_barrier_patch()
    assert apply_unsatisfied_barrier_patch() is False
    assert PregelLoop._run_step is patch._run_step_with_orphan_check

    async def finished(self):
        return False

    monkeypatch.setattr(patch, "_original_run_step", finished)
    stalled = types.SimpleNamespace(
        manager=_manager("J", [{"_parallel_done__pg__J__T1"}, {"_parallel_done__pg__J__T2"}], ["_parallel_done__pg__J__T2"]),
        config={NS: "wf"},
    )
    with pytest.raises(Exception, match="parallel join node 'J' never triggered"):
        await PregelLoop._run_step(stalled)

    clean = types.SimpleNamespace(manager=_manager("J", [{"a"}, {"b"}], []), config={NS: "wf"})
    assert await PregelLoop._run_step(clean) is False

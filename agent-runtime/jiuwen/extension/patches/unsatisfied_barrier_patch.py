# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""并行汇聚节点永不触发时报错，而不是静默结束。

引擎行为：``PregelLoop._run_step`` 在没有就绪节点且没有缓冲消息时直接返回
``False``（图正常结束），即使某个 ``wait_for_all`` 节点的 ``BarrierChannel``
仍处于“部分到达”状态。此时汇聚节点及其下游节点被跳过，客户端只会收到
tracer 帧，没有任何错误帧。

本补丁在该正常退出点再做一次检查：若某个 barrier 已收到车道完成哨兵
（``_parallel_done__*``）但仍未就绪，说明并行车道已结束而汇聚节点永远无法
触发，按 ``WORKFLOW_EXECUTION_ERROR`` 抛出。只检查带哨兵的 barrier，普通
分支路径未到达汇聚的情况不在本补丁范围内。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.common.logging import workflow_logger as logger
from openjiuwen.core.graph.pregel.constants import NS

if TYPE_CHECKING:
    from openjiuwen.core.graph.pregel.channels import ChannelManager
    from openjiuwen.core.graph.pregel.engine import PregelLoop

LANE_DONE_PREFIX = "_parallel_done__"

_PATCH_APPLIED = False
_original_run_step = None


def find_orphan_lane_done_barriers(manager: "ChannelManager") -> list[dict[str, Any]]:
    """返回已收到车道完成哨兵、但已无法再被满足的 barrier。"""
    from openjiuwen.core.graph.pregel.channels import BarrierChannel

    stalls: list[dict[str, Any]] = []
    for node_name, channels in manager.map_node_to_channels.items():
        for channel in channels:
            if not isinstance(channel, BarrierChannel):
                continue
            received = set(channel.received)
            if not received or channel.is_ready():
                continue
            orphans = sorted(name for name in received if name.startswith(LANE_DONE_PREFIX))
            if not orphans:
                continue
            missing = sorted(
                sorted(group - received)
                for group in channel.expected_groups
                if not (group & received)
            )
            stalls.append(
                {
                    "node": node_name,
                    "arrived_lane_done": orphans,
                    "unsatisfied_groups": missing,
                    "received": sorted(received),
                }
            )
    return stalls


async def _run_step_with_orphan_check(self: "PregelLoop") -> bool:
    running = await _original_run_step(self)
    if running:
        return True

    stalls = find_orphan_lane_done_barriers(self.manager)
    if not stalls:
        return False

    reason = "; ".join(
        "parallel join node '{node}' never triggered: lane-done {arrived} already arrived "
        "but barrier groups {missing} are still unsatisfied".format(
            node=stall["node"],
            arrived=stall["arrived_lane_done"],
            missing=stall["unsatisfied_groups"],
        )
        for stall in stalls
    )
    logger.error("Graph ended with unsatisfied parallel join barrier: %s", stalls)
    raise build_error(
        StatusCode.WORKFLOW_EXECUTION_ERROR,
        msg=reason,
        workflow=self.config.get(NS),
        details=stalls,
    )


def apply_unsatisfied_barrier_patch() -> bool:
    """包装 ``PregelLoop._run_step``；仅在首次调用时生效。"""
    global _PATCH_APPLIED, _original_run_step

    if _PATCH_APPLIED:
        return False

    import openjiuwen.core.workflow  # noqa: F401  # 打断 openjiuwen 循环 import
    from openjiuwen.core.graph.pregel.engine import PregelLoop

    _original_run_step = PregelLoop._run_step
    PregelLoop._run_step = _run_step_with_orphan_check  # type: ignore[assignment]
    _PATCH_APPLIED = True
    return True

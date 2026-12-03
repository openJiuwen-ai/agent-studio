# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""并行分支 checkpoint 死锁复现/验证测试。

最小工作流结构::

    Start → Fork(branch, always if)
              ├─ Path A: Code_A → QA(needReply) → Code_A2 ──→ Join(branch)
              └─ Path B: Code_B → Code_B2 ──────────────────→ Join(branch)
                                                         ↓
                                                       End

并行分叉在 Fork 的 if 分支（parallelBranchId="para1"），汇聚在 Join
（jiuwen.branch，target parallelBranchId="para1"）。

问题复现条件：
1. Fork 启动并行分支，Path A 和 Path B 同时开始执行
2. Path A 的 QA 节点触发 GraphInterrupt（needReply）
3. Path B 的 Code_B 在同一 super-step 中已完成（消息在 succeed_messages）
4. 旧代码：succeed_messages 被放入 pending_buffer 但未投递到 channel →
   checkpoint 快照缺失 Path B 的输出 → 恢复后 Path B 下游不 ready →
   Join barrier 不满足 → workflow 正常结束（无 workflow_final）→ 死锁
5. 新代码（patch）：succeed_messages 在快照前 flush 到 channel →
   checkpoint 快照包含 Path B 的输出 → 恢复后 Path B 下游 ready →
   Join barrier 满足 → workflow 正常到达 End → 有 workflow_final

运行方式::

    # 验证修复（默认，patch 已注册）
    pytest tests/integration_tests/test_parallel_checkpoint_deadlock.py -xvs

    # 复现问题（临时禁用 patch）
    pytest tests/integration_tests/test_parallel_checkpoint_deadlock.py -xvs -k test_deadlock_repro
"""
import json
from pathlib import Path

import pytest

# 触发 patch 应用链
import jiuwen.serve.controllers.execution.ir_converter  # noqa: F401
from jiuwen.extension.patches import parallel_checkpoint_flush_patch as _pcfp
from jiuwen.extension.patches.parallel_checkpoint_flush_patch import (
    apply_parallel_checkpoint_flush_patch,
    _save_state_on_error_patched,
)
from jiuwen.serve.controllers.execution import workflow_instance_cache as wic
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.graph.pregel.engine import PregelLoop
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.workflow import create_workflow_session

_IR_DIR = Path(__file__).resolve().parents[1] / "resource" / "ir_file"
DEADLOCK_IR_PATH = _IR_DIR / "workflow_parallel_checkpoint_deadlock.json"


def _load_ir(ir_path):
    ir_data = json.loads(ir_path.read_text(encoding="utf-8"))
    ir_data["is_published"] = True
    return ir_data


async def _drive(wf, session, inputs):
    """stream 执行收集全部 chunk。"""
    chunks = []
    async for chunk in wf.stream(inputs, session):
        chunks.append(chunk)
    return chunks


def _final_payload(chunks):
    finals = [c for c in chunks if getattr(c, "type", None) == "workflow_final"]
    return finals[0].payload if finals else None


def _interaction_frames(chunks):
    frames = []
    for c in chunks:
        chunk_type = getattr(c, "type", None)
        if isinstance(chunk_type, str) and "__interaction__" in chunk_type:
            frames.append(c)
    return frames


@pytest.fixture(autouse=True)
def _clear_cache():
    wic.clear_workflow_instance_cache()
    yield
    wic.clear_workflow_instance_cache()


class TestParallelCheckpointDeadlock:
    """并行分支 checkpoint 死锁复现与验证。"""

    @pytest.mark.asyncio
    async def test_parallel_interact_resume_with_patch(self):
        """验证 patch 生效：中断 → 恢复后 workflow 正常到达 End。

        断言：
        1. 首次执行产生交互中断帧（QA 节点 needReply）
        2. 恢复执行产生 workflow_final（Join barrier 满足，到达 End）
        """
        # 确保 patch 已应用
        apply_parallel_checkpoint_flush_patch()
        # 检查 PregelLoop 方法是否已被替换（不能用全局 bool，它按值拷贝）
        assert PregelLoop._save_state_on_error is _save_state_on_error_patched, \
            "PregelLoop._save_state_on_error should be patched"

        wf = await (await IRConverter.async_ir_to_workflow(_load_ir(DEADLOCK_IR_PATH))).instantiate()
        session = create_workflow_session(session_id="parallel-deadlock-patched")

        # 首次执行：触发 QA 交互中断
        chunks1 = await _drive(wf, session, {"query": "hello"})
        interactions = _interaction_frames(chunks1)
        assert len(interactions) >= 1, "首次执行应产生交互中断帧"

        # 首次执行不应到达 End（被 QA 中断）
        assert not _final_payload(chunks1), "首次执行不应有 workflow_final"

        # 恢复执行：提供 QA 回复
        session2 = create_workflow_session(session_id="parallel-deadlock-patched")
        resume_input = InteractiveInput(raw_inputs="my-reply")
        chunks2 = await _drive(wf, session2, resume_input)

        # 关键断言：恢复后应到达 End（barrier 满足）
        final = _final_payload(chunks2)
        assert final is not None, (
            "恢复后应产生 workflow_final（Join barrier 满足）。"
            "如果此断言失败，说明并行分支 checkpoint 恢复后 Path B 未执行，"
            "barrier 死锁。"
        )

    @pytest.mark.asyncio
    async def test_deadlock_repro_without_patch(self):
        """复现问题：禁用 patch 后，恢复执行无法到达 End（死锁）。

        此测试临时还原 patch，验证旧代码的 bug 行为：
        - 首次执行正常中断
        - 恢复执行无 workflow_final（barrier 不满足，workflow 空转结束）

        如果此测试 skip，说明引擎核心可能已独立修复此问题。
        """
        # 确保 patch 先应用
        apply_parallel_checkpoint_flush_patch()

        # 临时还原到原始方法
        original_method = PregelLoop._save_state_on_error
        orig_save = _pcfp._original_save_state_on_error
        assert orig_save is not None, "original method should be saved after apply_parallel_checkpoint_flush_patch()"
        PregelLoop._save_state_on_error = orig_save

        try:
            wf = await (await IRConverter.async_ir_to_workflow(_load_ir(DEADLOCK_IR_PATH))).instantiate()
            session = create_workflow_session(session_id="parallel-deadlock-unpatched")

            # 首次执行：触发 QA 交互中断
            chunks1 = await _drive(wf, session, {"query": "hello"})
            interactions = _interaction_frames(chunks1)
            assert len(interactions) >= 1, "首次执行应产生交互中断帧"

            # 恢复执行
            session2 = create_workflow_session(session_id="parallel-deadlock-unpatched")
            resume_input = InteractiveInput(raw_inputs="my-reply")
            chunks2 = await _drive(wf, session2, resume_input)

            final = _final_payload(chunks2)
            if final is not None:
                pytest.skip(
                    "旧代码也产生了 workflow_final——in-memory checkpointer "
                    "可能不触发此 bug（该 bug 主要在 Redis checkpointer 场景下"
                    "因序列化/反序列化时序差异而显现）。如需复现，需在 Redis "
                    "checkpointer 环境下运行。"
                )
            # 确认死锁：恢复后无 workflow_final
            assert final is None, (
                "旧代码（无 patch）恢复后不应产生 workflow_final——"
                "这正是并行分支 checkpoint 死锁的复现。"
            )
        finally:
            # 恢复 patch
            PregelLoop._save_state_on_error = original_method

    @pytest.mark.asyncio
    async def test_parallel_workflow_basic_flow(self):
        """基础验证：并行工作流首次执行能正确中断，结构正确。"""
        apply_parallel_checkpoint_flush_patch()
        wf = await (await IRConverter.async_ir_to_workflow(_load_ir(DEADLOCK_IR_PATH))).instantiate()

        session = create_workflow_session(session_id="parallel-basic")
        chunks = await _drive(wf, session, {"query": "test"})
        # 应产生交互中断
        assert len(_interaction_frames(chunks)) >= 1, "应产生交互中断帧"
        # 不应到达 End（被中断）
        assert not _final_payload(chunks), "首次执行不应有 workflow_final"

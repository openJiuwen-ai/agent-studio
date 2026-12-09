# coding: utf-8
# pylint: disable=protected-access
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""PlanExecuteMode 模型调用错误显式传播测试。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from jiuwen.controller.agent.control_mode import plan_execute_mode as pem
from jiuwen.controller.common.message import MessageType
from jiuwen.controller.task_planner.planning_modules.plan_tracker import (
    PlanTracker,
    StepStatus,
)


def _stub_build_step_hint(iteration, ctx):
    return "hint"


def _stub_log_step_iteration(*args, **kwargs):
    return None


def _stub_get_filtered_tools(plan):
    return []


def _stub_get_message_count():
    return 0


def _stub_step_start_event(step, total):
    return SimpleNamespace(kind="step_start")


def _stub_step_end_event(step):
    return SimpleNamespace(kind="step_end", status=step.status)


def _make_mode():
    with patch.object(pem.PlanExecuteMode, "__init__", return_value=None):
        mode = pem.PlanExecuteMode()
    mode.task_id = "task-llm-err"
    mode.terminate = False
    mode._interrupted_by_workflow = False
    mode._tool_failure_count = {}
    mode._last_llm_error = None
    mode._skill_context = None
    mode.context_manager = MagicMock()
    mode.context_manager.get_latest_k_chat_history.return_value = []
    mode.context_manager.get_latest_user_content.return_value = "test"
    mode.context_manager.get_memory_message = AsyncMock(return_value=None)
    mode.plan_config = SimpleNamespace(
        reserved_max_chat_rounds=10,
        sysPromptTemplate="sys",
        max_iterations=10,
    )
    mode._build_step_hint = _stub_build_step_hint
    mode._log_step_iteration = _stub_log_step_iteration
    return mode


def _wire_step_events(mode):
    mode._get_filtered_tools = _stub_get_filtered_tools
    mode._get_message_count = _stub_get_message_count
    mode._create_step_start_stream_data = _stub_step_start_event
    mode._create_step_end_stream_data = _stub_step_end_event
    mode._finalize_plan_execution = AsyncMock()


@pytest.mark.asyncio
async def test_call_llm_with_hint_propagates_error():
    """_call_llm_with_hint 必须透传 _stream_llm_response 返回的 error 字段。"""
    mode = _make_mode()
    mode._stream_llm_response = AsyncMock(
        return_value={
            "content": "",
            "role": "assistant",
            "error": "400 invalid tool schema",
        }
    )

    result = await mode._call_llm_with_hint("hint", [])

    assert result["content"] == ""
    assert result["has_tool_calls"] is False
    assert result["error"] == "400 invalid tool schema"


@pytest.mark.asyncio
async def test_stream_llm_response_clears_partial_function_call_on_error():
    """流式已累积 function_call 后中途抛异常时，应清除残缺工具调用并保留 error。"""
    mode = _make_mode()

    async def _failing_stream(llm_input):
        yield {"function_call": {"name": "partial_tool", "arguments": '{"a":'}}
        raise ConnectionResetError("stream interrupted")

    mode.model = SimpleNamespace(astream=_failing_stream)

    llm_output = await mode._stream_llm_response(
        [{"role": "user", "content": "hi"}], []
    )

    assert llm_output["content"] == ""
    assert "stream interrupted" in llm_output["error"]
    assert "function_call" not in llm_output
    assert "function_call_list" not in llm_output


def test_handle_no_tool_calls_marks_step_failed_on_llm_error():
    """LLM 返回 error 时，_handle_no_tool_calls 应立刻标记步骤 FAILED 并终止迭代。"""
    mode = _make_mode()
    tracker = PlanTracker()
    step = SimpleNamespace(
        step_idx=1, step_name="步骤1", status=StepStatus.PENDING, result=""
    )
    plan = SimpleNamespace(steps=[step], current_step_idx=1)
    tracker.init_plan(plan)
    mode.task_planner = SimpleNamespace(plan_tracker=tracker)

    done, msg = mode._handle_no_tool_calls(
        {"error": "400 invalid tool schema", "content": ""},
        step,
        step_iteration=1,
    )

    assert done is True
    assert "400 invalid tool schema" in msg
    assert step.status == StepStatus.FAILED
    assert step.result == msg
    assert mode.terminate is True
    assert mode._last_llm_error == msg


@pytest.mark.asyncio
async def test_process_llm_result_aborts_on_error_even_with_has_tool_calls():
    """llm_result 同时携带 has_tool_calls=True 与 error 时，不得进入 _handle_tool_calls。"""
    mode = _make_mode()
    mode._interrupted_by_workflow = True
    step = SimpleNamespace(
        step_idx=1, step_name="步骤1", status=StepStatus.PENDING, result=""
    )
    tool_calls_entered = []

    async def _unexpected_handle_tool_calls(*args, **kwargs):
        tool_calls_entered.append(True)
        yield (False, "")

    mode._handle_tool_calls = _unexpected_handle_tool_calls
    mode._yield_question_stream = MagicMock(return_value=[])

    items = []
    llm_result = {
        "content": "",
        "has_tool_calls": True,
        "tool_calls": [{"name": "partial_tool"}],
        "error": "gateway reset",
    }
    async for item in mode._process_llm_result(
        llm_result,
        step,
        step_iteration=1,
        plan=SimpleNamespace(steps=[step]),
    ):
        items.append(item)

    assert not tool_calls_entered
    mode._yield_question_stream.assert_not_called()
    assert len(items) == 1
    assert items[0][0] is True
    assert "gateway reset" in items[0][1]
    assert step.status == StepStatus.FAILED
    assert mode._interrupted_by_workflow is False
    assert mode.terminate is True


@pytest.mark.asyncio
async def test_execute_single_step_aborts_immediately_on_llm_error():
    """步骤内 LLM 调用失败时不得空转到 max_iterations，首轮即以失败退出。"""
    mode = _make_mode()
    step = SimpleNamespace(
        step_idx=1,
        step_name="步骤1",
        status=StepStatus.PENDING,
        result="",
        interrupted_workflow_name=None,
    )
    calls = []

    async def _fake_call(hint, tools):
        calls.append(hint)
        return {
            "content": "",
            "has_tool_calls": False,
            "tool_calls": [],
            "error": "upstream timeout",
        }

    mode._call_llm_with_hint = _fake_call

    async for _ in mode._execute_single_step(
        step, {"filtered_tools": [], "plan": {}}
    ):
        pass

    assert len(calls) == 1
    assert step.status == StepStatus.FAILED
    assert "upstream timeout" in step.result
    assert mode.terminate is True
    mode.context_manager.add_function_message.assert_not_called()


@pytest.mark.asyncio
async def test_execute_steps_raises_error_instead_of_marking_success():
    """步骤因 LLM 错误终止时，_execute_steps 应显式抛出异常，不得输出“任务执行完成”。"""
    mode = _make_mode()
    tracker = PlanTracker()
    step = SimpleNamespace(
        step_idx=1,
        step_name="步骤1",
        description="desc",
        status=StepStatus.PENDING,
        result="",
        interrupted_workflow_name=None,
    )
    plan = SimpleNamespace(steps=[step], current_step_idx=1, matched_scene=None)
    mode.task_planner = SimpleNamespace(
        plan_tracker=tracker,
        hint_builder=MagicMock(),
        plugins=[],
    )
    _wire_step_events(mode)
    mode._call_llm_with_hint = AsyncMock(
        return_value={
            "content": "",
            "has_tool_calls": False,
            "tool_calls": [],
            "error": "400 invalid tool schema",
        }
    )

    events = []
    with pytest.raises(RuntimeError, match="400 invalid tool schema"):
        async for ev in mode._execute_steps(plan):
            events.append(ev)

    assert [e.kind for e in events] == ["step_start", "step_end"]
    assert events[1].status == StepStatus.FAILED
    mode._finalize_plan_execution.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_task_loop_resume_plan_propagates_llm_error_without_question():
    """续跑未完成计划路径（含残留 _interrupted_by_workflow=True）出错时必须抛出异常且不发空提问。"""
    mode = _make_mode()
    mode._interrupted_by_workflow = True
    mode._yield_question_stream = MagicMock(return_value=[])
    tracker = PlanTracker()
    step = SimpleNamespace(
        step_idx=1,
        step_name="步骤1",
        description="desc",
        status=StepStatus.IN_PROGRESS,
        result="",
        interrupted_workflow_name=None,
    )
    plan = SimpleNamespace(steps=[step], current_step_idx=1, matched_scene=None)
    tracker.init_plan(plan)
    mode.task_planner = SimpleNamespace(
        plan_tracker=tracker,
        hint_builder=MagicMock(),
        plugins=[],
    )
    _wire_step_events(mode)
    mode._call_llm_with_hint = AsyncMock(
        return_value={
            "content": "",
            "has_tool_calls": False,
            "tool_calls": [],
            "error": "400 bad schema on resume",
        }
    )

    user_msg = SimpleNamespace(
        message_type=MessageType.USER_INPUT,
        content="继续",
    )
    events = []
    with pytest.raises(RuntimeError, match="400 bad schema on resume"):
        async for ev in mode._stream_task_loop(user_msg):
            events.append(ev)

    assert [e.kind for e in events] == ["step_start", "step_end"]
    assert events[1].status == StepStatus.FAILED
    assert mode._interrupted_by_workflow is False
    mode._yield_question_stream.assert_not_called()
    mode._finalize_plan_execution.assert_not_awaited()


@pytest.mark.asyncio
async def test_stream_llm_response_formats_error_with_friendly_message():
    """_stream_llm_response 捕获异常时应经 friendly_message 剥离内部错误码前缀。"""
    mode = _make_mode()

    class _FailingAsyncIter:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise RuntimeError("[181001] Model invoke failed: invalid tool schema\t")

    def _failing_stream(llm_input):
        return _FailingAsyncIter()

    mode.model = SimpleNamespace(astream=_failing_stream)

    llm_output = await mode._stream_llm_response(
        [{"role": "user", "content": "hi"}], []
    )

    assert llm_output["content"] == ""
    assert llm_output["error"] == "Model invoke failed: invalid tool schema"


@pytest.mark.asyncio
async def test_finalize_plan_execution_raises_on_llm_error():
    """收尾汇总阶段调用 LLM 失败时应显式抛错，不得静默输出成功汇总。"""
    mode = _make_mode()
    hint_builder = MagicMock()
    hint_builder.build_hint_incomplete.return_value = "incomplete hint"
    hint_builder.build_hint_all_completed.return_value = "complete hint"
    plan = SimpleNamespace(steps=[])
    mode._step_exec_ctx = {
        "hint_builder": hint_builder,
        "filtered_tools": [],
        "plan": plan,
    }
    mode._call_llm_with_hint = AsyncMock(
        return_value={
            "content": "",
            "has_tool_calls": False,
            "tool_calls": [],
            "error": "finalize timeout",
        }
    )

    # 1. 未完成汇总分支
    tracker_incomplete = MagicMock()
    tracker_incomplete.is_completed.return_value = False
    mode.task_planner = SimpleNamespace(plan_tracker=tracker_incomplete)
    with pytest.raises(RuntimeError, match="finalize timeout"):
        await mode._finalize_plan_execution()

    # 2. 已完成汇总分支
    tracker_complete = MagicMock()
    tracker_complete.is_completed.return_value = True
    mode.task_planner = SimpleNamespace(plan_tracker=tracker_complete)
    with pytest.raises(RuntimeError, match="finalize timeout"):
        await mode._finalize_plan_execution()

    mode.context_manager.set_result_message.assert_not_called()

# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""continue_optimize 返回值一致性单测（codecheck G.CTL.01 + 巡检 #1）。

continue_optimize 早停/异常分支已 return progress_info，但 iter_num==0
（do_optimize 完成）、成功、except Exception 三条路径原落空到函数尾返回 None，
违反 G.CTL.01（同函数所有分支返回值类型一致）。补尾部 return progress_info，
本用例验证 iter_num==0 路径返回 progress_info 而非 None。

巡检 #1：iter_num==0 分支调 do_optimize，后者内部新建 dict 存 ContextManager().set，
异常路径只改内部对象且不重抛；补从缓存读回最新 progress_info 再返回，
本用例验证返回 do_optimize 写入的最终态（FINISHED），而非本地旧对象（RUNNING）。
"""

from unittest.mock import MagicMock, patch

from agent_builder.common.status import TaskStatus
from agent_builder.prompt.tune.joint_optimizer import JointOptimizer


def _make_optimizer():
    """构造 iter_num==0 的 JointOptimizer，load_state/do_optimize 均 Mock。"""
    optimizer = JointOptimizer()
    optimizer.iter_num = 0
    setattr(optimizer, "load_state", MagicMock(return_value=True))
    setattr(optimizer, "do_optimize", MagicMock())
    return optimizer


def _progress_info():
    """构造 iter_num==0 路径所需的 progress_info。"""
    return {
        "id": "job1",
        "name": "test",
        "desc": "desc",
        "create_time": "2026-12-14 00:00:00",
        "raw_templates": ["tpl"],
        "optimize_info": MagicMock(),
        "model_info": {},
        "assistant_info": {},
    }


class TestContinueOptimizeReturnConsistency:
    """G.CTL.01: continue_optimize 所有分支返回 progress_info。"""

    @staticmethod
    def test_iter_zero_path_returns_progress_info():
        """iter_num==0（do_optimize 完成）路径返回 progress_info，非 None。"""
        optimizer = _make_optimizer()
        progress_info = _progress_info()
        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            # do_optimize 为 MagicMock 不写缓存，get 返回 None → 回退本地 progress_info
            mock_cm.return_value.get.return_value = None
            # 非 store 模式：has_store 为 False，不走 load_context 回退
            mock_cm.return_value.has_store.return_value = False
            result = optimizer.continue_optimize("job1")

        assert result is progress_info

    @staticmethod
    def test_iter_zero_returns_final_state_not_stale_running():
        """巡检 #1：iter_num==0 调 do_optimize，返回缓存最新态 FINISHED 非 RUNNING。"""
        optimizer = _make_optimizer()
        progress_info = _progress_info()
        # do_optimize 内部把 ContextManager().set 写入最终态 FINISHED

        def fake_do_optimize(task_info, *a, **k):
            mock_cm.return_value.get.return_value = {
                "id": "job1",
                TaskStatus.TASK_STATUS: TaskStatus.TASK_FINISHED,
            }

        optimizer.do_optimize = fake_do_optimize
        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            result = optimizer.continue_optimize("job1")

        # 返回缓存最新态 FINISHED，非本地旧对象（仅置 RUNNING）
        assert result.get(TaskStatus.TASK_STATUS) == TaskStatus.TASK_FINISHED

    @staticmethod
    def test_iter_zero_store_mode_reads_final_state_from_store():
        """store 模式 do_optimize delete 缓存后从 store 读回 FINISHED 非 RUNNING。"""
        optimizer = _make_optimizer()
        progress_info = _progress_info()

        def fake_do_optimize(task_info, *a, **k):
            # store 模式 do_optimize 完成后 delete 缓存 → get 返回 None；
            # 最终态已落库，load_context 读回带 FINISHED 状态
            # load_context 不回填 id（_load_job_info 不回填），验证补齐
            mock_cm.return_value.get.return_value = None
            mock_cm.return_value.load_context.return_value = {
                TaskStatus.TASK_STATUS: TaskStatus.TASK_FINISHED,
            }

        optimizer.do_optimize = fake_do_optimize
        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            mock_cm.return_value.has_store.return_value = True
            result = optimizer.continue_optimize("job1")

        # 从 store 读回最终态 FINISHED，非本地旧对象（仅置 RUNNING）
        assert result.get(TaskStatus.TASK_STATUS) == TaskStatus.TASK_FINISHED
        # load_context 不回填 id，continue_optimize 须补齐（否则下游 progress_info['id'] KeyError）
        assert result.get("id") == "job1"

    @staticmethod
    def test_iter_zero_store_load_context_fail_returns_failed_not_running():
        """巡检 #23: store 模式 do_optimize delete 缓存后 load_context 读回失败，标 FAILED 非 RUNNING。"""
        optimizer = _make_optimizer()
        progress_info = _progress_info()

        def fake_do_optimize(task_info, *a, **k):
            # store 模式 do_optimize 完成后 delete 缓存 → get 返回 None；
            # load_context 读回失败（store 不可达）→ 标 FAILED，非本地旧对象 RUNNING
            mock_cm.return_value.get.return_value = None

            def raise_load_error(task_id):
                raise RuntimeError("store unreachable")

            mock_cm.return_value.load_context.side_effect = raise_load_error

        optimizer.do_optimize = fake_do_optimize
        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            mock_cm.return_value.has_store.return_value = True
            result = optimizer.continue_optimize("job1")

        # load_context 失败 → 标 FAILED，非本地旧对象（仅置 RUNNING）
        assert result.get(TaskStatus.TASK_STATUS) == TaskStatus.TASK_FAILED

    @staticmethod
    def test_iter_zero_store_mode_stop_returns_stopped_not_running():
        """store 模式 do_optimize 被停止后从 store 读回 STOPPED 非 RUNNING。"""
        optimizer = _make_optimizer()
        progress_info = _progress_info()

        def fake_do_optimize(task_info, *a, **k):
            # do_optimize 的 OnStopException 路径：set_context_attr(STOPPED) + delete(cache)
            mock_cm.return_value.get.return_value = None
            mock_cm.return_value.load_context.return_value = {
                "id": "job1",
                TaskStatus.TASK_STATUS: TaskStatus.TASK_STOPPED,
            }

        optimizer.do_optimize = fake_do_optimize
        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            mock_cm.return_value.has_store.return_value = True
            result = optimizer.continue_optimize("job1")

        # 从 store 读回 STOPPED，非本地旧对象（仅置 RUNNING）
        assert result.get(TaskStatus.TASK_STATUS) == TaskStatus.TASK_STOPPED

    @staticmethod
    def test_iter_nonzero_store_resume_ensures_cancel_event_not_none():
        """巡检 #13: store 续跑（iter_num>0）恢复的 progress_info 不含 cancel_event。"""
        import threading as _threading

        optimizer = JointOptimizer()
        optimizer.iter_num = 1
        setattr(optimizer, "load_state", MagicMock(return_value=True))
        setattr(optimizer, "params", MagicMock())
        setattr(optimizer, "prompt_pool", {"access_answer": "p"})
        setattr(optimizer, "_build_opt_gen_model", MagicMock())
        setattr(optimizer, "_get_full_prompt", MagicMock())
        progress_info = {
            "id": "job1",
            "name": "test",
            "desc": "desc",
            "create_time": "2026-12-14 00:00:00",
            "raw_templates": ["tpl"],
            "optimize_info": MagicMock(
                user_compare_options="objective",
                user_compare_rules="",
                optimize_algo="greedy",
            ),
            "model_info": {},
            "assistant_info": {},
        }
        captured_stop_event = {}

        class FakeOptimizeAlgoConfig:
            def __init__(self, **kwargs):
                captured_stop_event["stop_event"] = kwargs.get("stop_event")

        with patch(
            "agent_builder.prompt.tune.joint_optimizer.ContextManager"
        ) as mock_cm, patch(
            "agent_builder.prompt.tune.joint_optimizer.LLMModelProcess"
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.JointEvaluatorWithRef"
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.OptimizeAlgoConfig", FakeOptimizeAlgoConfig
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.get_selected_algorithm",
            return_value=MagicMock(),
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.calc_run_time",
            return_value="00:01:00",
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.check_not_none_with_alias"
        ), patch(
            "agent_builder.prompt.tune.joint_optimizer.CaseManager"
        ), patch.object(optimizer, "_refine_task_iteratively"):
            mock_cm.return_value.get_checkpoint.return_value = progress_info
            mock_cm.return_value.get.return_value = progress_info
            optimizer.continue_optimize("job1")

        # stop_event 必须是 threading.Event 实例（非 None），否则续跑必 FAILED
        assert isinstance(
            captured_stop_event.get("stop_event"), _threading.Event
        ), "store 续跑未补 cancel_event，OptimizeAlgoConfig.stop_event 非 Event"
        # 巡检 #20：selected_optimizer._stop_event 持有的 Event（line 948/952）须与
        # _refine_task_iteratively 后读的 progress_info[CANCEL_EVENT]（line 987）
        # 是同一个 Event，否则用户停止置位后者但前者永不被置位，取消检查失效
        assert (
            captured_stop_event.get("stop_event")
            is progress_info.get("cancel_event")
        ), "selected_optimizer._stop_event 与 _check_event 读的 cancel_event 须是同一 Event"



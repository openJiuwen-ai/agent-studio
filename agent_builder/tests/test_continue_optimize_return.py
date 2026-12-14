# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""continue_optimize 返回值一致性单测（codecheck G.CTL.01）。

continue_optimize 早停/异常分支已 return progress_info，但 iter_num==0
（do_optimize 完成）、成功、except Exception 三条路径原落空到函数尾返回 None，
违反 G.CTL.01（同函数所有分支返回值类型一致）。补尾部 return progress_info，
本用例验证 iter_num==0 路径返回 progress_info 而非 None。
"""

from unittest.mock import MagicMock, patch

from agent_builder.prompt.tune.joint_optimizer import JointOptimizer


def _make_optimizer():
    """构造 iter_num==0 的 JointOptimizer，load_state/do_optimize 均 Mock。"""
    optimizer = JointOptimizer()
    optimizer.iter_num = 0
    setattr(optimizer, "load_state", MagicMock(return_value=True))
    setattr(optimizer, "do_optimize", MagicMock())
    return optimizer


class TestContinueOptimizeReturnConsistency:
    """G.CTL.01: continue_optimize 所有分支返回 progress_info。"""

    @staticmethod
    def test_iter_zero_path_returns_progress_info():
        """iter_num==0（do_optimize 完成）路径返回 progress_info，非 None。"""
        optimizer = _make_optimizer()
        progress_info = {
            "id": "job1",
            "name": "test",
            "desc": "desc",
            "create_time": "2026-12-14 00:00:00",
            "raw_templates": ["tpl"],
            "optimize_info": MagicMock(),
            "model_info": {},
            "assistant_info": {},
        }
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

        assert result is progress_info

# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""validate_early_stop_score 校验逻辑单测（巡检 #5）。

恢复上游手写实现：int/float 均接受（显式排除 bool）、
归一化为 float 后做范围校验。JSON 整数（0/1）被
validate_parameter(float) 误拒，本用例覆盖合法整数的接受/拒绝/越界/NaN 路径。
"""

import pytest

from agent_builder.prompt.tune.service.validator import (
    OptimizeInfoValidator,
    TaskParamsValidationException,
)


class TestEarlyStopScoreValidation:
    """validate_early_stop_score: int/float 合法、bool/越界/NaN 各路径。"""

    @staticmethod
    def test_integer_accepted():
        """JSON 整数 0/1 解码为 int，合法，应被接受（不抛异常）。"""
        OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": 0})
        OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": 1})

    @staticmethod
    def test_float_accepted():
        """JSON 浮点 0.0/1.0 合法，应被接受。"""
        OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": 0.0})
        OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": 1.0})

    @staticmethod
    def test_out_of_range_rejected():
        """越界（<0 或 >1）被拒绝。"""
        with pytest.raises(TaskParamsValidationException):
            OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": -0.1})
        with pytest.raises(TaskParamsValidationException):
            OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": 1.1})

    @staticmethod
    def test_bool_rejected():
        """bool 是 int 子类，显式排除后被拒绝。"""
        with pytest.raises(TaskParamsValidationException):
            OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": True})

    @staticmethod
    def test_nan_rejected():
        """NaN 与任何值比较均为 False，区间包含判断的否定式把它落入拒绝分支。"""
        nan = float("nan")
        with pytest.raises(TaskParamsValidationException):
            OptimizeInfoValidator.validate_early_stop_score({"early_stop_score": nan})

    @staticmethod
    def test_none_not_crash():
        """未传 early_stop_score 时为 None，直接返回不报错。"""
        OptimizeInfoValidator.validate_early_stop_score({})

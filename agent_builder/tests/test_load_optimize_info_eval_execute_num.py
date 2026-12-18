# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""load_optimize_info 回填 eval_execute_num 单测（巡检 #3 持久化闭环）。

eval_execute_num 是 OptimizeInfo 新字段，控制评估每样本执行次数。
store_context extra_data 存、load_optimize_info 回填，保证断点续跑后
execute_num 与任务创建时一致（不静默回落为默认 1）。
"""

import json

from agent_builder.prompt.tune.base.constant import TuneConstant
from agent_builder.prompt.tune.storage.db_accesser import DbContextAccesser


def _result_with_extra(extra_data_dict):
    """构造 load_optimize_info 的 result dict（store 查询回的 optimize_info 行）。"""
    return {
        "num_iter": 3,
        "llm_parallel": 1,
        "example_num": 2,
        "cot_example_num": 2,
        "optimize_method": "greedy",
        "placeholders": "[]",
        "evaluation_method": "text",
        "tools": None,
        "extra_data": json.dumps(extra_data_dict, ensure_ascii=False),
    }


_UNSET = object()


def _base_extra(eval_execute_num=_UNSET):
    extra = {
        "user_compare_rules": "",
        "user_compare_options": "objective",
        "early_stop_score": 1.0,
        "optimize_algo": "greedy",
        "external_knowledge": None,
    }
    # 仅当显式传入（含 None）时写入该键：区分"键缺失"与"键存在值为 None"
    if eval_execute_num is not _UNSET:
        extra["eval_execute_num"] = eval_execute_num
    return extra


class TestLoadOptimizeInfoEvalExecuteNum:
    """load_optimize_info 从 extra_data 回填 eval_execute_num。"""


def _load(result):
    accesser = object.__new__(DbContextAccesser)
    context = {}
    DbContextAccesser.load_optimize_info(accesser, context, result)
    return context.get("optimize_info")


class TestLoadOptimizeInfoEvalExecuteNum:
    """load_optimize_info 从 extra_data 回填 eval_execute_num。"""

    @staticmethod
    def test_load_explicit_value():
        """extra_data eval_execute_num=5：回填 opt_info.eval_execute_num==5。"""
        opt_info = _load(_result_with_extra(_base_extra(5)))
        assert opt_info.eval_execute_num == 5

    @staticmethod
    def test_load_missing_keeps_default():
        """extra_data 无 eval_execute_num（旧库）：保持 OptimizeInfo 默认值，不回落为 None。"""
        opt_info = _load(_result_with_extra(_base_extra()))
        assert opt_info.eval_execute_num == TuneConstant.DEFAULT_EVAL_EXECUTE_NUM

    @staticmethod
    def test_load_none_keeps_default():
        """extra_data eval_execute_num=None（旧库 NULL）：or 默认值，不透传 None。"""
        opt_info = _load(_result_with_extra(_base_extra(None)))
        assert opt_info.eval_execute_num == TuneConstant.DEFAULT_EVAL_EXECUTE_NUM

    @staticmethod
    def test_load_over_max_clamped_to_max():
        """extra_data eval_execute_num 越界（999）：clamp 到 MAX_EVAL_EXECUTE_NUM。"""
        opt_info = _load(_result_with_extra(_base_extra(999)))
        assert opt_info.eval_execute_num == TuneConstant.MAX_EVAL_EXECUTE_NUM

    @staticmethod
    def test_load_under_min_clamped_to_min():
        """extra_data eval_execute_num 越界（0）：clamp 到 MIN_EVAL_EXECUTE_NUM。"""
        opt_info = _load(_result_with_extra(_base_extra(0)))
        assert opt_info.eval_execute_num == TuneConstant.MIN_EVAL_EXECUTE_NUM

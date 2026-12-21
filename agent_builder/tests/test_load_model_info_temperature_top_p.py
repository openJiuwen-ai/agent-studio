# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""续跑恢复 model_info 的 temperature/top_p 单测（巡检 #2）。

_build_opt_gen_model 用 model_info.model_fields_set 判定是否覆盖 temperature/top_p。
首跑用户显式设过 → 在 set 中 → 不覆盖；续跑 _load_job_info 用 LLMModelInfo(headers={})
重建只回填 model/model_source → temperature/top_p 不在 set 中 → 被强制覆盖 0.7/0.9，
致同任务首跑续跑采样分布不一致。修法：store_context extra_data 持久化 temperature/top_p
（仅用户显式设过时），load_optimize_info 从 extra_data 读回并标记进 model_fields_set。
本用例验证续跑后 model_info.temperature 在 model_fields_set 中（不被覆盖）。
"""

import json

from agent_builder.prompt.common.config import LLMModelInfo
from agent_builder.prompt.tune.storage.db_accesser import DbContextAccesser


def _optimize_info_result(extra_data_dict):
    """构造 load_optimize_info 的 result dict（optimize_info 表查询行）。"""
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


def _base_extra(model_temperature=None, model_top_p=None):
    extra = {
        "user_compare_rules": "",
        "user_compare_options": "objective",
        "early_stop_score": 1.0,
        "optimize_algo": "greedy",
        "external_knowledge": None,
    }
    if model_temperature is not None:
        extra["model_temperature"] = model_temperature
    if model_top_p is not None:
        extra["model_top_p"] = model_top_p
    return extra


def _load_with_model_info(model_info, extra_data_dict):
    """模拟 load_optimize_info 一步：测 extra_data 恢复 temperature/top_p 回填逻辑。"""
    accesser = object.__new__(DbContextAccesser)
    context = {"model_info": model_info}
    DbContextAccesser.load_optimize_info(
        accesser, context, _optimize_info_result(extra_data_dict)
    )
    return context


def _bare_model_info():
    """模拟 _load_job_info 重建的 model_info：仅 model/model_source，无 temperature/top_p。"""
    m = LLMModelInfo(headers={})
    m.model = "m"
    m.model_source = "s"
    return m


class TestLoadModelInfoTemperatureTopP:
    """巡检 #2：load_optimize_info 从 extra_data 恢复 temperature/top_p。"""

    @staticmethod
    def test_resume_restores_temperature_top_p_into_fields_set():
        """续跑 extra_data 含 temperature/top_p：回填进 model_fields_set，不被覆盖。"""
        ctx = _load_with_model_info(
            _bare_model_info(),
            _base_extra(model_temperature=0.5, model_top_p=0.6),
        )
        model_info = ctx["model_info"]
        assert "temperature" in model_info.model_fields_set
        assert model_info.temperature == 0.5
        assert "top_p" in model_info.model_fields_set
        assert model_info.top_p == 0.6

    @staticmethod
    def test_resume_without_stored_temperature_keeps_default():
        """续跑 extra_data 无 temperature（旧库）：保持默认 0.1，不进 set。"""
        ctx = _load_with_model_info(_bare_model_info(), _base_extra())
        model_info = ctx["model_info"]
        assert "temperature" not in model_info.model_fields_set
        assert model_info.temperature == 0.1

    @staticmethod
    def test_resume_partial_temperature_only():
        """续跑 extra_data 仅含 temperature：只 temperature 进 set，top_p 保持默认。"""
        ctx = _load_with_model_info(
            _bare_model_info(), _base_extra(model_temperature=0.5)
        )
        model_info = ctx["model_info"]
        assert "temperature" in model_info.model_fields_set
        assert model_info.temperature == 0.5
        assert "top_p" not in model_info.model_fields_set
        assert model_info.top_p == 0.1

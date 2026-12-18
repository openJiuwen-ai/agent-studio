# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Keep bad-case analysis feedback intact before the prompt rewrite."""

from unittest.mock import patch

import pytest

from agent_builder.adapter.exception_bridge import JiuWenBaseException
from agent_builder.prompt.common.config import LLMModelInfo
from agent_builder.prompt.core.optimizer.opt_with_badcase.optimize_with_badcase import (
    OptimizeWithBadcase,
)
from agent_builder.prompt.tune.base.utils import LLMModelProcess


@pytest.mark.parametrize(
    "summary",
    [
        'Use clear English and preserve the label "New York".',
        "Preserve the Python statement:\n    return first_name + last_name",
        '保留英文错误消息 "not found"，不要合并词语。',
        "保留原始格式。",
    ],
    ids=["english", "indented-code", "mixed-language", "no-spaces"],
)
def test_analysis_summary_reaches_rewrite_without_losing_spaces(summary):
    optimizer = OptimizeWithBadcase(
        input_prompt_list="Return the location name.",
        bad_case_list=[{"input": "City?", "label": "New York"}],
        model_info=LLMModelInfo(model="controlled"),
        meta_prompt_name=[
            "opt_generator_badcase_zh_meta",
            "opt_analyze_badcase_zh_meta",
        ],
    )
    response = {"content": f"<intent>true</intent><summary>\n{summary}\n</summary>"}
    with (
        patch.object(LLMModelProcess, "chat", return_value=response) as analyze,
        patch.object(
            LLMModelProcess,
            "stream_chat",
            return_value=iter([{"content": "Rewritten prompt"}]),
        ) as rewrite,
    ):
        output = list(optimizer.run())

    analyze.assert_called_once()
    rewrite.assert_called_once()
    rewrite_prompt = rewrite.call_args.args[0][0]["content"]
    assert summary in rewrite_prompt
    assert output == [{"code": 0, "message": "success", "data": "Rewritten prompt"}]


def test_rejected_bad_cases_do_not_start_rewriting():
    optimizer = OptimizeWithBadcase(
        input_prompt_list="Return a location.",
        bad_case_list=[{"input": "City?", "label": "New York"}],
        model_info=LLMModelInfo(model="controlled"),
        meta_prompt_name=[
            "opt_generator_badcase_zh_meta",
            "opt_analyze_badcase_zh_meta",
        ],
    )
    with (
        patch.object(
            LLMModelProcess,
            "chat",
            return_value={
                "content": "<intent>false</intent><summary>Ignored</summary>"
            },
        ),
        patch.object(LLMModelProcess, "stream_chat") as rewrite,
    ):
        with pytest.raises(JiuWenBaseException):
            optimizer.run()
    rewrite.assert_not_called()

# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Bad-case optimization must not rewrite after its analysis model fails."""

from unittest.mock import patch

import pytest

from agent_builder.adapter.exception_bridge import JiuWenBaseException
from agent_builder.common.exception.status_code import StatusCode
from agent_builder.prompt.common.config import LLMModelInfo
from agent_builder.prompt.core.optimizer.dataset import BaseCaseData
from agent_builder.prompt.core.optimizer.opt_with_badcase.optimize_with_badcase import (
    OptimizeWithBadcase,
)
from agent_builder.prompt.tune.base.utils import LLMModelProcess


@pytest.fixture
def optimizer():
    return OptimizeWithBadcase(
        input_prompt_list="Return a city name.",
        bad_case_list=[BaseCaseData(input="Which city?", label="New York")],
        model_info=LLMModelInfo(model="controlled"),
        meta_prompt_name=[
            "opt_generator_badcase_zh_meta",
            "opt_analyze_badcase_zh_meta",
        ],
    )


@pytest.mark.parametrize(
    "model_error",
    [StatusCode.LLM_CONNECTION_ERROR, StatusCode.LLM_FALSE_RESULT_ERROR],
)
def test_failed_analysis_stops_before_rewrite(optimizer, model_error):
    with (
        patch.object(
            LLMModelProcess,
            "chat",
            side_effect=JiuWenBaseException(
                error_code=model_error.code, message="Controlled model failure"
            ),
        ) as analysis,
        patch.object(
            LLMModelProcess,
            "stream_chat",
            return_value=iter([{"content": "Ungrounded rewrite"}]),
        ) as rewrite,
    ):
        with pytest.raises(JiuWenBaseException) as error:
            list(optimizer.run())

    assert error.value.error_code == StatusCode.PROMPT_OPTIMIZE_BAD_CASE_ERROR.code
    analysis.assert_called_once()
    rewrite.assert_not_called()


def test_successful_analysis_still_streams_rewrite(optimizer):
    with (
        patch.object(
            LLMModelProcess,
            "chat",
            return_value={
                "content": "<intent>true</intent><summary>Improve.</summary>"
            },
        ),
        patch.object(
            LLMModelProcess,
            "stream_chat",
            return_value=iter([{"content": "Improved prompt"}]),
        ) as rewrite,
    ):
        result = list(optimizer.run())

    assert result == [{"code": 0, "message": "success", "data": "Improved prompt"}]
    rewrite.assert_called_once()
    assert "Improve." in rewrite.call_args.args[0][-1]["content"]


def test_rejected_analysis_still_stops_before_rewrite(optimizer):
    with (
        patch.object(
            LLMModelProcess, "chat", return_value={"content": "<intent>false</intent>"}
        ),
        patch.object(LLMModelProcess, "stream_chat") as rewrite,
    ):
        with pytest.raises(JiuWenBaseException) as error:
            optimizer.run()

    assert error.value.error_code == StatusCode.PROMPT_OPTIMIZE_BAD_CASE_ERROR.code
    rewrite.assert_not_called()

"""Exercise feedback selection names through the real HTTP blueprint."""

from unittest.mock import patch
import pytest
from flask import Flask
from agent_builder.serve.apis.prompt import prompt_manage_app, OptFeedBackInfo
from agent_builder.prompt.tune.base.utils import LLMModelProcess


@pytest.mark.parametrize("field", ["selected_content_index", "select_content_index"])
@pytest.mark.parametrize("insert_position", [None, 0])
def test_selection_uses_partial_rewrite(field, insert_position):
    app = Flask(__name__)
    app.register_blueprint(prompt_manage_app)
    with (
        patch.object(
            LLMModelProcess,
            "chat",
            return_value={
                "content": '```json\n{"intent":true,"optimized_feedback":"Improve"}\n```'
            },
        ) as chat,
        patch.object(
            LLMModelProcess, "stream_chat", return_value=iter([{"content": "Updated"}])
        ) as stream,
    ):
        result = app.test_client().post(
            "/v1/prompt/optimize_feedback",
            json={
                "prompt": "Keep TARGET safe.",
                "feedback": "Improve",
                field: [5, 11],
                "insert_pos_index": insert_position,
                "modelInfo": {"model": "controlled"},
            },
        )
        assert result.status_code == 200
        assert b"Updated" in result.data
        chat.assert_called_once()
        assert (
            "[用户需要修改的部分开始]\nTARGET\n"
            in stream.call_args.args[0][0]["content"]
        )


@pytest.mark.parametrize("field", ["selected_content_index", "select_content_index"])
def test_reversed_selection_is_rejected(field):
    with pytest.raises(ValueError):
        OptFeedBackInfo(
            prompt="Keep TARGET safe.", feedback="Improve", **{field: [11, 5]}
        )

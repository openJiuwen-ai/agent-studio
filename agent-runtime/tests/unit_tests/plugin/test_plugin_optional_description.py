# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Plugin IR field description is optional (#1483)."""

from copy import deepcopy

import pytest

from jiuwen.extension.wrapper.restful_api_loader import (
    convert_ir_to_card,
    param_deserialization as loader_param_deserialization,
)
from jiuwen.plugin.common.exception import PluginCommonException
from jiuwen.plugin.common.utils.ir_utils import Plugin, RestfulPluginInputValidate


def _plugin_ir(response_field: dict) -> dict:
    return {
        "id": "description_repro",
        "name": "description_repro",
        "description": "verify optional field description",
        "url": "http://127.0.0.1/unused",
        "method": "GET",
        "arguments": [],
        "response": [response_field],
    }


MISSING_DESCRIPTION_FIELD = {
    "name": "coverage_summary",
    "type": "object",
    "required": False,
    "schema": [],
}


def test_plugin_ir_accepts_response_field_without_description():
    plugin_ir = _plugin_ir(MISSING_DESCRIPTION_FIELD)
    validated = RestfulPluginInputValidate(**plugin_ir)
    assert validated.response[0].name == "coverage_summary"
    assert validated.response[0].description in ("", None)


def test_plugin_ir_keeps_explicit_field_description():
    plugin_ir = _plugin_ir(deepcopy(MISSING_DESCRIPTION_FIELD))
    plugin_ir["response"][0]["description"] = "coverage summary"
    validated = RestfulPluginInputValidate(**plugin_ir)
    assert validated.response[0].description == "coverage summary"


@pytest.mark.parametrize(
    "deserialize",
    [Plugin.param_deserialization, loader_param_deserialization],
)
def test_param_deserialization_defaults_missing_description(deserialize):
    params = deserialize([deepcopy(MISSING_DESCRIPTION_FIELD)], allow_schema_is_empty=True)
    assert len(params) == 1
    assert params[0].name == "coverage_summary"
    assert params[0].description == ""


@pytest.mark.parametrize(
    "deserialize",
    [Plugin.param_deserialization, loader_param_deserialization],
)
def test_param_deserialization_still_requires_name(deserialize):
    with pytest.raises(PluginCommonException):
        deserialize(
            [{"type": "string", "required": False, "description": "x"}],
            allow_schema_is_empty=True,
        )


def test_convert_ir_to_card_accepts_missing_response_description():
    card = convert_ir_to_card(_plugin_ir(MISSING_DESCRIPTION_FIELD))
    assert card.response[0].name == "coverage_summary"
    assert card.response[0].description == ""


def test_convert_ir_to_card_accepts_missing_argument_description():
    plugin_ir = _plugin_ir(
        {
            "name": "ok",
            "description": "status",
            "type": "string",
            "required": False,
        }
    )
    plugin_ir["arguments"] = [
        {
            "name": "query",
            "type": "string",
            "required": True,
            "method": "Query",
        }
    ]
    card = convert_ir_to_card(plugin_ir)
    query_params = [p for p in card.params if p.name == "query"]
    assert len(query_params) == 1
    assert query_params[0].description == ""

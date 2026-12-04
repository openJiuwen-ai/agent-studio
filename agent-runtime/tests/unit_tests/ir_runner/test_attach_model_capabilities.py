# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""IR 模型能力标记接线：extension.vl_enable → model.vl_enable。

Controller 规划器用 getattr(model, "vl_enable", False) 决定是否把附件
转成多模态 content；标记必须在创建模型后挂到实例上，否则视觉模型的
图片会被静默丢弃、非视觉模型又会被错误地转成结构化 content。
"""

import pytest

from jiuwen.serve.controllers.execution.ir_converter import IRConverter

_attach_model_capabilities = getattr(
    IRConverter, "_attach_model_capabilities"
)


class _PlainModel:
    pass


class _StrictModel:
    """模拟 legacy pydantic 模型：拒绝未知字段赋值。"""

    def __setattr__(self, name, value):
        raise ValueError(f"{type(self).__name__} rejects field: {name}")


def test_vision_flag_attached_from_extension():
    model = _PlainModel()
    _attach_model_capabilities(model, {"extension": {"vl_enable": True}})
    assert model.vl_enable is True


def test_missing_extension_leaves_model_untouched():
    model = _PlainModel()
    _attach_model_capabilities(model, {})
    assert not hasattr(model, "vl_enable")
    assert getattr(model, "vl_enable", False) is False


def test_string_flag_is_parsed():
    model = _PlainModel()
    _attach_model_capabilities(model, {"extension": {"vl_enable": "true"}})
    assert model.vl_enable is True


def test_strict_model_falls_back_to_object_setattr():
    model = _StrictModel()
    _attach_model_capabilities(model, {"extension": {"vl_enable": True}})
    assert model.vl_enable is True

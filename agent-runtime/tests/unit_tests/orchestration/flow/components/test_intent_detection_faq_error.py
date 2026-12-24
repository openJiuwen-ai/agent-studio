# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""FAQ 检索失败时须抛出业务错误码并保留原始异常。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from jiuwen.common.exception.base import JiuWenBaseException
from jiuwen.common.exception.status_code import StatusCode
from jiuwen.orchestration.flow.components.intent_detection import IntentDetection


@pytest.mark.asyncio
async def test_faq_failure_keeps_error_code_and_cause(monkeypatch):
    node = IntentDetection.__new__(IntentDetection)
    node.runtime_context = {}
    node.intent_config = SimpleNamespace(default_class="分类0", enable_knowledge=True)
    monkeypatch.setattr(node, "_get_chat_history_from_context", MagicMock(return_value=[]))
    monkeypatch.setattr(node, "_prepare_detection_inputs", MagicMock(return_value={}))
    cause = ConnectionError("faq service down")
    node.get_faq_result = AsyncMock(side_effect=cause)

    with pytest.raises(JiuWenBaseException) as exc_info:
        await node.ainvoke({})

    assert exc_info.value.error_code == StatusCode.WORKFLOW_INTENT_DETECTION_LLM_INVOKE_ERROR.code
    assert exc_info.value.__cause__ is cause

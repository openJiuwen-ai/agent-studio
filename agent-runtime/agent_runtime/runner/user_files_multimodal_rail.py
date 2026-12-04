# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""把请求级 files 注入 ReAct 对话，让视觉模型读到用户上传的图片。"""

from typing import Any, Dict, List

from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.single_agent.rail.base import AgentCallbackContext, AgentRail

from jiuwen.common.vision_utils import build_multimodal_content

_INJECTED_KEY = "react_user_files_injected"
_TEXT = "用户本轮上传了以下附件："


class UserFilesMultimodalRail(AgentRail):
    """在首次模型调用前追加一条多模态 user message。

    openjiuwen ReActAgent 的用户输入只接收文本 query（``_extract_user_text``），
    ``req.params.files`` 不会进入对话；单智能体预览因此看不到图片附件。
    这里把 files 中的图片下载为 data URI（模型服务端访问不到对象存储内网签名
    URL），作为独立的 user message 补进本轮上下文。
    """

    priority = 90

    def __init__(self, files: List[Dict[str, Any]]):
        self._files = [file for file in (files or []) if isinstance(file, dict)]

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        if not self._files or ctx.extra.get(_INJECTED_KEY):
            return
        # 只注入一次：ReAct 循环后续的模型调用复用同一份上下文。
        ctx.extra[_INJECTED_KEY] = True
        content = await build_multimodal_content(
            {"content": _TEXT, "files": self._files}
        )
        if len(content) <= 1:
            # 没有可用的图片/视频片段，保持原对话不变。
            return
        context = getattr(ctx, "context", None)
        if context is None:
            workflow_logger.warning(
                "UserFilesMultimodalRail: model context missing, skip file injection"
            )
            return
        # ModelContext.add_messages 接受 BaseMessage | List[BaseMessage]；
        # 统一传列表，与仓库内其它 add_messages 调用点保持一致。
        await context.add_messages([UserMessage(content=content)])

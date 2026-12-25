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
    URL），作为独立的 user message 补进本轮上下文。仅视觉模型（``vl_enable``）
    才注入，且与 Controller 规划链一致只处理图片附件，避免向文本模型或仅支持
    图像输入的模型发送其无法识别的结构化 content。
    """

    priority = 90

    def __init__(self, files: List[Dict[str, Any]], vl_enable: bool = False):
        image_files = []
        for file in files or []:
            if not isinstance(file, dict):
                continue
            if file.get("type") == "image_url":
                image_files.append(file)
        self._files = image_files
        # 与 Controller 的 LLMModule 同一门禁：非视觉模型或仅支持图像输入的
        # 模型收到结构化 content（如 video_url）时，可能直接拒绝整轮请求。
        self._vl_enable = bool(vl_enable)

    async def before_model_call(self, ctx: AgentCallbackContext) -> None:
        if not self._vl_enable:
            return
        if not self._files or ctx.extra.get(_INJECTED_KEY):
            return
        try:
            content = await build_multimodal_content(
                {"content": _TEXT, "files": self._files}
            )
        except Exception as e:
            workflow_logger.warning(
                "UserFilesMultimodalRail: build multimodal content failed: %s", e
            )
            return
        if len(content) <= 1:
            # 没有可用的图片片段，保持原对话不变。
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
        # 只注入一次：成功写入上下文后再置位，构造/注入失败时后续模型调用可重试。
        ctx.extra[_INJECTED_KEY] = True

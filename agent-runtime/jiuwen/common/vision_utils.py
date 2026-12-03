# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""多模态视觉输入工具。"""

import base64
from typing import List

from jiuwen.common.log.base import logger


async def resolve_image_url_to_data_uri(url: str, timeout: float = 30) -> str:
    """将图片 URL 转为 base64 data URI，确保模型服务端可直接使用。

    - data URI 原样返回；
    - 下载失败时返回原始 URL 兜底，避免阻断本轮对话。
    """
    if not url or url.startswith("data:"):
        return url

    try:
        import httpx

        async with httpx.AsyncClient(verify=False, timeout=timeout) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            content_type = resp.headers.get("content-type", "image/jpeg")
            if ";" in content_type:
                content_type = content_type.split(";")[0].strip()
            b64 = base64.b64encode(resp.content).decode("utf-8")
            return f"data:{content_type};base64,{b64}"
    except Exception as e:
        logger.warning(
            "Failed to resolve image URL to base64, using original URL: %s, error: %s",
            url,
            e,
        )
        return url


async def build_multimodal_content(prompt_item: dict) -> List[dict]:
    """把 user message 中的 files 转成文本 + 图片/视频混合 content。

    图片先下载转 base64，避免模型服务端无法访问对象存储的内网签名 URL；
    视频保持 URL 透传。
    """
    mix_content = [{"type": "text", "text": prompt_item.get("content") or ""}]
    for file in prompt_item.get("files") or []:
        if not isinstance(file, dict):
            continue
        file_type = file.get("type")
        if file_type == "image_url":
            image_url = dict(file.get("image_url") or {})
            url = image_url.get("url")
            if isinstance(url, str) and url:
                image_url["url"] = await resolve_image_url_to_data_uri(url)
            mix_content.append({**file, "image_url": image_url})
        elif file_type == "video_url":
            mix_content.append(file)
    return mix_content

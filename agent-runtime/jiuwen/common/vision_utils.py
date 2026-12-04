# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""多模态视觉输入工具。"""

import asyncio
import base64
import ipaddress
import os
from typing import List, Set, Union
from urllib.parse import urlsplit

from jiuwen.common.log.base import logger

# 单张图片最大 20MB，避免恶意/超大文件把响应体全量读入内存
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_ALLOWED_SCHEMES = {"http", "https"}
_ALLOWED_HOSTS_ENV = "JIUWEN_VISION_URL_ALLOWED_HOSTS"
_HTTP_VERIFY_ENV = "JIUWEN_VISION_HTTP_VERIFY"
_DNS_RESOLVE_TIMEOUT = 3


def _safe_url(url: str) -> str:
    """日志脱敏：去掉 query（签名 URL 的 query 含临时凭证）。"""
    try:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}{parts.path}"
    except Exception:
        return "<invalid-url>"


def _resolve_http_verify() -> Union[bool, str]:
    """TLS 校验策略：默认走系统 CA，可用环境变量指定 CA 路径或显式关闭。"""
    value = (os.getenv(_HTTP_VERIFY_ENV) or "").strip()
    if not value or value.lower() in {"true", "1", "yes"}:
        return True
    if value.lower() in {"false", "0", "no"}:
        return False
    return value


def _configured_allowed_hosts() -> Set[str]:
    """允许访问内网地址的 host 白名单。

    默认取对象存储配置的 host（附件 URL 均由对象存储签发），可通过
    ``JIUWEN_VISION_URL_ALLOWED_HOSTS``（逗号分隔）追加其它内网域名。
    """
    hosts = set()
    for raw in (os.getenv(_ALLOWED_HOSTS_ENV) or "").split(","):
        host = raw.strip().lower()
        if host:
            hosts.add(host)
    try:
        from storage.ports import get_settings

        server = getattr(get_settings(), "server", "") or ""
        host = (urlsplit(server).hostname or "").lower()
        if host:
            hosts.add(host)
    except Exception:
        # 未注册存储配置（单测、独立工具进程）时只做公网地址校验
        pass
    return hosts


def _is_blocked_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _is_blocked_literal_host(hostname: str) -> bool:
    """拒绝 localhost 与私有/回环/链路本地等字面量 IP。"""
    host = (hostname or "").strip("[]").lower()
    if host in {"localhost", "localhost.localdomain"}:
        return True
    return _is_blocked_ip(host)


async def _resolve_host_ips(host: str) -> List[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None)
    return [info[4][0] for info in infos]


async def _is_allowed_url(url: str) -> bool:
    """仅允许对象存储等白名单 host 访问内网；其它 host 必须解析到公网地址。

    附件 URL 来自用户请求，若不加限制，服务端会替用户访问任意内网地址
    （SSRF）并把响应内容送进模型上下文。
    """
    parts = urlsplit(url)
    if parts.scheme.lower() not in _ALLOWED_SCHEMES or not parts.hostname:
        return False
    host = parts.hostname.lower()
    if host in _configured_allowed_hosts():
        return True
    if _is_blocked_literal_host(host):
        return False
    try:
        ips = await asyncio.wait_for(
            _resolve_host_ips(host), timeout=_DNS_RESOLVE_TIMEOUT
        )
    except Exception:
        # 解析失败时后续下载同样会失败，这里放行交由下载兜底
        return True
    return bool(ips) and all(not _is_blocked_ip(ip) for ip in ips)


async def resolve_image_url_to_data_uri(url: str, timeout: float = 30) -> str:
    """将图片 URL 转为 base64 data URI，确保模型服务端可直接使用。

    - data URI 原样返回；
    - 仅抓取 http/https 且通过内网/公网校验的图片，限制 content-type 与响应体大小；
    - 任一步失败时返回原始 URL 兜底，避免阻断本轮对话。
    """
    if not url or url.startswith("data:"):
        return url

    if not await _is_allowed_url(url):
        logger.warning(
            "Refuse to fetch image URL outside allowed network: %s",
            _safe_url(url),
        )
        return url

    try:
        import httpx

        async with httpx.AsyncClient(
            verify=_resolve_http_verify(), timeout=timeout
        ) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                content_type = (
                    resp.headers.get("content-type", "") or ""
                ).split(";")[0].strip().lower()
                if not content_type.startswith("image/"):
                    logger.warning(
                        "Skip non-image response for %s, content-type=%s",
                        _safe_url(url),
                        content_type or "<empty>",
                    )
                    return url
                data = bytearray()
                async for chunk in resp.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > _MAX_IMAGE_BYTES:
                        logger.warning(
                            "Image exceeds %s bytes, using original URL: %s",
                            _MAX_IMAGE_BYTES,
                            _safe_url(url),
                        )
                        return url
                b64 = base64.b64encode(bytes(data)).decode("utf-8")
                return f"data:{content_type};base64,{b64}"
    except Exception as e:
        logger.warning(
            "Failed to resolve image URL to base64, using original URL: %s, error: %s",
            _safe_url(url),
            e,
        )
        return url


async def build_multimodal_content(prompt_item: dict) -> List[dict]:
    """把 user message 中的 files 转成文本 + 图片/视频混合 content。

    图片先下载转 base64，避免模型服务端无法访问对象存储的内网签名 URL；
    视频保持 URL 透传（需模型服务能访问该地址）。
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

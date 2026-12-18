# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.

"""多模态视觉输入工具。"""

import asyncio
import base64
import ipaddress
import os
import ssl
from typing import List, Optional, Set, Tuple, Union
from urllib.parse import urlsplit, urlunsplit

from jiuwen.common.log.base import logger

# 单张图片最大 20MB，避免恶意/超大文件把响应体全量读入内存
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_ALLOWED_SCHEMES = {"http", "https"}
_ALLOWED_HOSTS_ENV = "JIUWEN_VISION_URL_ALLOWED_HOSTS"
_HTTP_VERIFY_ENV = "JIUWEN_VISION_HTTP_VERIFY"
_DNS_RESOLVE_TIMEOUT = 3
# 对象存储上传未回写 Content-Type 时下载会得到 octet-stream，按文件头兜底识别
_OPAQUE_CONTENT_TYPES = {"", "application/octet-stream", "binary/octet-stream"}
_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)


def _sniff_image_type(head: bytes) -> str:
    """按文件头识别图片类型，兜底对象存储缺失 Content-Type 的场景。"""
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp":
        if head[8:12] in (b"avif", b"avis"):
            return "image/avif"
        if head[8:12] in (b"heic", b"heix", b"heif", b"mif1"):
            return "image/heic"
    for magic, mime in _IMAGE_MAGIC:
        if head.startswith(magic):
            return mime
    return ""


def _looks_like_svg(head: bytes) -> bool:
    """粗略识别 SVG 文件头（文本格式，无固定二进制魔数）。"""
    text = head.lstrip().lower()
    if text.startswith(b"<svg"):
        return True
    if not text.startswith(b"<?xml"):
        return False
    end = text.find(b"?>")
    if end < 0:
        return False
    return text[end + 2:].lstrip().startswith(b"<svg")


def _may_be_image(declared_type: str) -> bool:
    """image/* 直接放行；空/octet-stream 需下载后按文件头判断。"""
    return (
        declared_type.startswith("image/")
        or declared_type in _OPAQUE_CONTENT_TYPES
    )


def _resolve_image_content_type(declared_type: str, head: bytes) -> str:
    """以文件头为准识别图片类型，声明的 Content-Type 仅作参考。

    白名单/公网地址也可能返回伪造的 Content-Type，声明为 image/* 时同样
    要求文件头匹配；SVG 为文本格式，按首段特征识别。
    """
    sniffed = _sniff_image_type(head)
    if sniffed:
        return sniffed
    if declared_type == "image/svg+xml" and _looks_like_svg(head):
        return "image/svg+xml"
    return ""


def _safe_url(url: str) -> str:
    """日志脱敏：去掉 userinfo（可能含账号口令）与 query（签名含临时凭证）。"""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}{parts.path}"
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


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def _parse_origin(entry: str):
    """把 host / host:port / scheme://host:port 解析为 (scheme, host, port)。

    未写 scheme 时返回空串，表示不限制协议；未写端口时返回 None。
    """
    entry = (entry or "").strip()
    if not entry:
        return None
    has_scheme = "://" in entry
    try:
        parts = urlsplit(entry if has_scheme else f"//{entry}")
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    scheme = (parts.scheme or "").lower() if has_scheme else ""
    return scheme, host, port


def _configured_allowed_origins() -> Set[Tuple[str, str, int]]:
    """允许访问内网地址的 origin 白名单（scheme+host+port）。

    默认取对象存储配置的 origin（附件 URL 均由对象存储签发），可通过
    ``JIUWEN_VISION_URL_ALLOWED_HOSTS``（逗号分隔）追加。每一项支持
    ``host``、``host:port`` 或完整 URL；只写 host 时仅匹配 80/443，
    其它端口必须显式写出，避免把同主机的任意端口都放行。
    """
    origins = set()
    for raw in (os.getenv(_ALLOWED_HOSTS_ENV) or "").split(","):
        parsed = _parse_origin(raw)
        if parsed is None:
            continue
        scheme, host, port = parsed
        if port is None:
            origins.add((scheme, host, 80))
            origins.add((scheme, host, 443))
        else:
            origins.add((scheme, host, port))
    try:
        from storage.ports import get_settings

        parsed = _parse_origin(getattr(get_settings(), "server", "") or "")
        if parsed is not None:
            scheme, host, port = parsed
            origins.add((scheme, host, port or _default_port(scheme)))
    except Exception:
        # 未注册存储配置（单测、独立工具进程）时只做公网地址校验
        pass
    return origins


def _is_blocked_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        # 显式按映射的 IPv4 判定，兼容旧解释器对 mapped 地址的宽松分类
        ip = ip.ipv4_mapped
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


def _is_allowlisted_origin(scheme: str, host: str, port: int) -> bool:
    for allowed_scheme, allowed_host, allowed_port in (
        _configured_allowed_origins()
    ):
        if allowed_host != host or allowed_port != port:
            continue
        if allowed_scheme and allowed_scheme != scheme:
            continue
        return True
    return False


def _pinned_request(url: str, ip: str):
    """把 URL 的 host 换成已验证 IP，保留原 Host 与 TLS SNI。

    这样下载时的连接不再做第二次 DNS 解析，消除校验与下载之间的
    DNS rebinding 窗口。
    """
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    default_port = _default_port(scheme)
    literal = f"[{ip}]" if ipaddress.ip_address(ip).version == 6 else ip
    netloc = literal if port in (None, default_port) else f"{literal}:{port}"
    request_url = urlunsplit(
        (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
    )
    host_header = host if port in (None, default_port) else f"{host}:{port}"
    extensions = {}
    if scheme == "https":
        # httpcore 用该扩展覆盖 TLS server_hostname，证书仍按原域名校验
        extensions["sni_hostname"] = host
    return request_url, {"Host": host_header}, extensions


async def _validated_download_target(url: str):
    """校验 URL 并返回 (是否允许, 固定连接的 IP, 是否安全拒绝)。

    白名单 origin 或字面量公网 IP 无需固定（IP 为 None）；域名通过
    公网校验后返回解析出的 IP 供下载直连。解析结果含私网地址属于安全
    拒绝（blocked=True），调用方应丢弃该附件；DNS 解析超时/失败属于瞬时
    网络故障，allowed 与 blocked 均为 False，调用方按普通下载失败回退
    原始地址而不是静默丢弃。白名单按 scheme+host+port 精确匹配：本地
    部署对象存储监听 127.0.0.1:9000 时，同主机其它端口不得绕过拦截。
    """
    try:
        parts = urlsplit(url)
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False, None, True
    if scheme not in _ALLOWED_SCHEMES or not host:
        return False, None, True
    port = port or _default_port(scheme)
    if _is_allowlisted_origin(scheme, host, port):
        return True, None, False
    if _is_blocked_literal_host(host):
        return False, None, True
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        # 公网字面量 IP 不存在再次解析的问题
        return True, None, False
    try:
        ips = await asyncio.wait_for(
            _resolve_host_ips(host), timeout=_DNS_RESOLVE_TIMEOUT
        )
    except Exception:
        logger.warning(
            "Host resolution failed for image URL (fallback to original URL): %s",
            host,
        )
        return False, None, False
    if not ips:
        logger.warning(
            "Host resolution returned no address for image URL: %s",
            host,
        )
        return False, None, False
    if any(_is_blocked_ip(ip) for ip in ips):
        return False, None, True
    return True, ips[0], False


def _is_tls_verify_error(exc: BaseException) -> bool:
    """判断异常链中是否包含 TLS 证书校验失败。"""
    seen = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        if "CERTIFICATE_VERIFY_FAILED" in str(current):
            return True
        current = current.__cause__ or current.__context__
    return False


async def _download_image(
    url: str,
    request_url: str,
    headers,
    extensions,
    verify: Union[bool, str],
    timeout: float,
) -> str:
    """按指定 TLS 校验策略下载图片并转 data URI；网络异常向上抛出。"""
    import httpx

    async with httpx.AsyncClient(verify=verify, timeout=timeout) as client:
        async with client.stream(
            "GET", request_url, headers=headers, extensions=extensions
        ) as resp:
            resp.raise_for_status()
            content_type = (
                resp.headers.get("content-type", "") or ""
            ).split(";")[0].strip().lower()
            if not _may_be_image(content_type):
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
            image_type = _resolve_image_content_type(
                content_type, bytes(data[:512])
            )
            if not image_type:
                logger.warning(
                    "Skip non-image payload for %s, content-type=%s",
                    _safe_url(url),
                    content_type or "<empty>",
                )
                return url
            b64 = base64.b64encode(bytes(data)).decode("utf-8")
            return f"data:{image_type};base64,{b64}"


async def _resolve_image(url: str, timeout: float = 30) -> Tuple[str, bool]:
    """抓取图片并转 data URI。

    返回 ``(value, blocked)``：``blocked=True`` 表示地址被私网/协议等安全策略
    拒绝，调用方应丢弃该附件，而不是把原始地址转发给模型。
    """
    if not url or url.startswith("data:"):
        return url, False

    allowed, pinned_ip, blocked = await _validated_download_target(url)
    if not allowed:
        if blocked:
            logger.warning(
                "Refuse to fetch image URL outside allowed network: %s",
                _safe_url(url),
            )
        return url, blocked

    request_url, headers, extensions = url, None, None
    if pinned_ip:
        request_url, headers, extensions = _pinned_request(url, pinned_ip)

    verify = _resolve_http_verify()
    try:
        try:
            value = await _download_image(
                url, request_url, headers, extensions, verify, timeout
            )
        except Exception as e:
            if verify is True and _is_tls_verify_error(e):
                # 既有部署的对象存储常用自签名证书：系统 CA 校验失败时
                # 兼容旧行为降级重试一次，避免图片退回原始 URL 模型读不到。
                logger.warning(
                    "TLS verification failed for %s, retry without verification: %s",
                    _safe_url(url),
                    e,
                )
                value = await _download_image(
                    url, request_url, headers, extensions, False, timeout
                )
            else:
                raise
        return value, False
    except Exception as e:
        logger.warning(
            "Failed to resolve image URL to base64, using original URL: %s, error: %s",
            _safe_url(url),
            e,
        )
        return url, False


async def resolve_image_url_to_data_uri(url: str, timeout: float = 30) -> str:
    """将图片 URL 转为 base64 data URI，确保模型服务端可直接使用。

    - data URI 原样返回；
    - 仅抓取 http/https 且通过内网/公网校验的图片，限制响应体大小；
    - 类型以文件头为准，对象存储未回写 Content-Type 时也能识别；
    - 任一步失败时返回原始 URL 兜底，避免阻断本轮对话。
    """
    value, _ = await _resolve_image(url, timeout)
    return value


async def resolve_image_url(url: str, timeout: float = 30) -> Optional[str]:
    """解析图片 URL，供需要区分“被拒绝”的调用方使用。

    返回 ``None`` 表示地址被私网/协议等安全策略拒绝，调用方应跳过该图片；
    其余失败仍返回原始 URL 兜底。
    """
    value, blocked = await _resolve_image(url, timeout)
    return None if blocked else value


async def build_multimodal_content(prompt_item: dict) -> List[dict]:
    """把 user message 中的 files 转成文本 + 图片/视频混合 content。

    图片先下载转 base64，避免模型服务端无法访问对象存储的内网签名 URL；
    被安全策略拒绝的图片直接剔除，不作为原始 URL 转发给模型；
    视频透传前复用同一网络白名单校验，被拒时同样剔除；data: 视频原样保留。
    """
    mix_content = [{"type": "text", "text": prompt_item.get("content") or ""}]
    for file in prompt_item.get("files") or []:
        if not isinstance(file, dict):
            continue
        file_type = file.get("type")
        if file_type == "image_url":
            raw_image_url = file.get("image_url")
            url = (
                raw_image_url.get("url")
                if isinstance(raw_image_url, dict)
                else None
            )
            if not isinstance(url, str) or not url:
                # 缺少 image_url 字段或 url 无效的片段直接跳过，避免生成
                # 无有效 url 的 image_url content 导致模型服务拒绝整轮请求
                logger.warning(
                    "Drop image file without valid image_url url"
                )
                continue
            image_url = dict(raw_image_url)
            url, blocked = await _resolve_image(url)
            if blocked:
                # 被安全策略拒绝的地址不转发给模型供应商，直接丢弃该片段
                continue
            image_url["url"] = url
            mix_content.append({**file, "image_url": image_url})
        elif file_type == "video_url":
            video_url = file.get("video_url")
            url = video_url.get("url") if isinstance(video_url, dict) else ""
            if isinstance(url, str) and url:
                if not url.startswith("data:"):
                    allowed, _, _ = await _validated_download_target(url)
                    if not allowed:
                        logger.warning(
                            "Drop video URL outside allowed network: %s",
                            _safe_url(url),
                        )
                        continue
            mix_content.append(file)
    return mix_content

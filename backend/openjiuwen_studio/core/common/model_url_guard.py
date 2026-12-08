# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
模型 base_url SSRF 校验（agent-studio:F-012）。

模型连通性测试接口接受用户提交的 base_url 并由服务端发起请求，
属于可被利用的出站请求原语：

1. URL 解析后拒绝私网、回环、链路本地、CGNAT、组播、保留与云元数据地址；
2. 仅允许 http/https 与配置的端口（``MODEL_BASE_URL_ALLOWED_PORTS``，默认放宽为
   常用模型服务端口 80,443,8000,8001,8080,11434），拒绝内嵌凭据；
3. 可通过 ``MODEL_BASE_URL_HOST_ALLOWLIST`` 显式放行内网自建模型服务
   （逗号分隔的主机名或 IP），白名单主机跳过端口与 IP 分类检查。
"""
import ipaddress
import socket
from urllib.parse import urlparse

from openjiuwen_studio.core.config import settings

# MODEL_BASE_URL_ALLOWED_PORTS 未配置时的默认放行端口（常用模型服务端口）
_DEFAULT_MODEL_URL_PORTS = (80, 443, 8000, 8001, 8080, 11434)


def _get_host_allowlist() -> set:
    raw = (settings.model_base_url_host_allowlist or "").strip()
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def _get_allowed_ports() -> tuple:
    """
    解析 MODEL_BASE_URL_ALLOWED_PORTS（逗号分隔的端口，agent-studio:F-012 审查修复：
    端口限制改为可配置，避免内网自建模型使用非常规端口被误拒）。
    未显式指定端口的 URL（http/https 默认端口）始终允许。
    """
    raw = (settings.model_base_url_allowed_ports or "").strip()
    if not raw:
        return (None, *_DEFAULT_MODEL_URL_PORTS)
    ports = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            port = int(item)
        except ValueError:
            continue
        if 0 < port < 65536:
            ports.append(port)
    return (None, *ports)


def _is_blocked_ip(ip: "ipaddress._BaseAddress") -> bool:
    if any(
        getattr(ip, flag)
        for flag in ("is_loopback", "is_private", "is_link_local", "is_multicast", "is_reserved", "is_unspecified")
    ):
        return True
    # CGNAT 100.64.0.0/10（部分 Python 版本未归入 is_private）
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return False


def validate_model_base_url(url: str, label: str = "Base URL") -> str:
    """
    校验模型 base_url：解析主机名的全部地址并拒绝内网/元数据地址。
    校验失败抛出 ValueError；主机命中配置白名单时跳过 IP 分类检查。

    已接受的残余风险（TOCTOU）：本函数校验完成后，底层 Model SDK 建连时仍会按
    主机名再次独立解析 DNS，存在"校验与建连之间解析漂移"的时间窗口。openjiuwen
    core Model SDK 不支持注入自定义 transport / Host 头，https 场景 SNI 与证书
    校验也必须使用域名（无法固定 IP 直连），因此与 knowledge_base.py 的 weblink
    抓取（``_parse_url``）一致，该窗口作为已接受的残余风险保留；远程配合的
    rebinding 攻击需要精确命中该窗口，风险有限。
    """
    if not url or not str(url).strip():
        raise ValueError(f"{label} is empty")
    url = str(url).strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"{label} must use http:// or https:// with a valid host")
    if parsed.username or parsed.password:
        raise ValueError(f"{label} with embedded credentials is not allowed")

    hostname = parsed.hostname.lower()
    # 白名单主机由管理员显式信任（内网自建模型服务可能使用自定义端口），跳过端口与 IP 检查
    if hostname in _get_host_allowlist():
        return url

    if parsed.port not in _get_allowed_ports():
        raise ValueError(
            f"{label} port {parsed.port} is not allowed; "
            "add it to MODEL_BASE_URL_ALLOWED_PORTS if it is trusted"
        )

    try:
        # 注意：此处解析仅用于校验，SDK 建连时会再次独立解析 DNS（TOCTOU 漂移窗口，
        # 为已接受的残余风险，见函数 docstring 与 knowledge_base.py 的同类说明）
        addr_infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise ValueError(f"Failed to resolve {label} host: {hostname}") from exc

    for info in addr_infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if _is_blocked_ip(ip):
            raise ValueError(
                f"{label} host '{hostname}' resolves to a non-public address ({ip}) "
                "and is not allowed; add it to MODEL_BASE_URL_HOST_ALLOWLIST if it is trusted"
            )
    return url

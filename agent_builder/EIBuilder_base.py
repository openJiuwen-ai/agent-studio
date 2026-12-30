# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""uvicorn launcher for the agent_builder service (mirrors EIStart_base)."""

import uvicorn

from agent_builder.adapter.config_bridge import settings


def _get_workers() -> int:
    """返回 uvicorn worker 数量；nginx 负载均衡时强制单 worker。"""
    if settings.server.nginx_load_balancing:
        return 1
    return settings.server.workers


def get_ssl_cert_config() -> dict:
    """读取 HTTPS 配置（参考 agent_runtime EIStart_base）。"""
    if not settings.server.https:
        return {}
    password = (
        settings.server.tls_key_password.encode("utf-8")
        if settings.server.tls_key_password
        else None
    )
    return {
        "ssl_certfile": settings.server.tls_cert_path,
        "ssl_keyfile": settings.server.tls_key_path,
        "ssl_keyfile_password": password,
        "ssl_ciphers": settings.server.tls_ciphers,
    }


def main():
    host = settings.server.host
    port = settings.server.port
    log_level = settings.server.log_level.lower()

    app_path = "agent_builder.serve.server_fastapi:app"
    ssl_config = get_ssl_cert_config()

    uvicorn.run(
        app_path,
        host=host,
        port=port,
        log_level=log_level,
        workers=_get_workers(),
        **ssl_config,
    )


if __name__ == "__main__":
    main()

# pylint: disable=huawei-invalid-name
# 模块名沿用旧名：容器与 native-install 的启动脚本仍以 app/agent_runtime/EIStart.py
# 路径拉起进程，改名会让升级期的脚本与排障命令全部失效。
import asyncio
import logging

import uvicorn

from agent_runtime.common import settings
from agent_runtime.common.uvicron_log_cfg import UvicornLogConfig

_logger = logging.getLogger(__name__)


def _get_workers() -> int:
    """返回 uvicorn worker 数量；nginx 负载均衡时强制单 worker。"""
    if settings.server.nginx_load_balancing:
        return 1
    return settings.server.workers


def get_ssl_cert_config() -> dict:
    """读取 HTTPS 相关配置（参考旧版 agentBuilder-engine）"""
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


def main(with_adapter: bool = False, adapter_port: int = 31016):
    host = settings.server.host
    port = settings.server.port
    log_level = settings.server.log_level.lower()

    app_path = "agent_runtime.serve.server:app"

    log_config_instance = UvicornLogConfig(log_level=log_level)

    # 获取 SSL 配置
    ssl_config = get_ssl_cert_config()

    if with_adapter:
        _run_with_adapter(host, port, adapter_port, app_path, log_level,
                          log_config_instance, ssl_config)
    else:
        uvicorn.run(
            app_path,
            host=host,
            port=port,
            log_level=log_level,
            log_config=log_config_instance.to_dict(),
            workers=_get_workers(),
            **ssl_config,
        )


def _run_with_adapter(host, port, adapter_port, app_path, log_level,
                      log_config_instance, ssl_config):
    """启动 uvicorn + TCP 适配层。

    uvicorn 监听 port（原始端口，不变），adapter 监听 adapter_port。
    RDC 注册地址应指向 adapter_port。

    adapter↔uvicorn 为明文 TCP，无法承载 TLS，因此 adapter 模式不允许与 HTTPS
    同时启用（同时配置时直接拒绝启动，而不是静默降级为明文）。
    h2c 问题仅存在于明文 HTTP 场景；若启用 HTTPS，gateway 走 h2（over TLS），
    不存在 h2c 升级问题，无需 adapter。
    """
    from agent_runtime.serve.a2a_adapter import start_adapter

    if ssl_config:
        raise RuntimeError(
            "HTTPS is enabled but --with-adapter is also set; adapter speaks plain TCP "
            "to uvicorn and cannot carry TLS, refusing to start in plaintext. "
            "Remove --with-adapter when HTTPS is required (h2c issue does not apply under TLS)."
        )

    config = uvicorn.Config(
        app_path,
        host=host,
        port=port,
        log_level=log_level,
        log_config=log_config_instance.to_dict(),
        workers=1,  # adapter 模式强制单 worker
    )
    server = uvicorn.Server(config)

    async def _run_both():
        # 并行启动 uvicorn 和 adapter。不能用 gather：uvicorn 收到 SIGTERM/SIGINT 后 serve() 会结束，
        # 但 adapter 的 serve_forever 不会自行退出，gather 会一直等待导致在执行的请求被硬中断；
        # 这里改为任一任务结束即退出，并取消另一个任务。
        serve_task = asyncio.create_task(server.serve())
        adapter_task = asyncio.create_task(start_adapter(host, adapter_port, host, port))
        done, pending = await asyncio.wait(
            {serve_task, adapter_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        # adapter 启动失败（如端口被占用）时同样终止 uvicorn，保持启动期快速失败
        for task in done:
            task.result()

    _logger.info("Starting uvicorn on %s:%s + adapter on %s:%s",
                 host, port, host, adapter_port)
    asyncio.run(_run_both())


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
import asyncio
import hmac
import os
import sys

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.sandbox import get_sandbox_class
from app.sandbox_config import SandboxConfig
from app.dependency_manager import DependencyManager
from app.util import get_base_code, parse_result

app = FastAPI()

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

# agent-studio:F-008：生产默认启用 linux sandbox（bwrap）隔离，可用环境变量显式关闭
ENABLE_LINUX_SANDBOX = os.getenv("ENABLE_LINUX_SANDBOX", "true").lower() == "true"

# agent-studio:F-008：/run 必须携带 SANDBOX_AUTH_TOKEN 才能调用（Bearer Token 或 X-Sandbox-Token 头）
SANDBOX_AUTH_TOKEN = os.getenv("SANDBOX_AUTH_TOKEN", "").strip()

# agent-studio:F-008：对 code 大小、执行时长与并发数做硬限制
MAX_CODE_LENGTH = int(os.getenv("SANDBOX_MAX_CODE_LENGTH", "100000"))
MAX_TIMEOUT_SECONDS = float(os.getenv("SANDBOX_MAX_TIMEOUT_SECONDS", "60"))
MAX_CONCURRENT_RUNS = int(os.getenv("SANDBOX_MAX_CONCURRENT_RUNS", "8"))
_run_semaphore = asyncio.Semaphore(MAX_CONCURRENT_RUNS)

sandbox_type = None if (sys.platform == "linux" and ENABLE_LINUX_SANDBOX) else 'local'
sandbox_config = SandboxConfig()
dep_mgr = DependencyManager()
sandbox_class = get_sandbox_class(sandbox_type, sandbox_config)
sandbox_class.pre_init(sandbox_config)


def require_sandbox_auth(request: Request) -> None:
    """/run 鉴权：必须配置 SANDBOX_AUTH_TOKEN，且请求需携带匹配的令牌（恒定时间比较）。"""
    if not SANDBOX_AUTH_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Sandbox auth is not configured (SANDBOX_AUTH_TOKEN); /run is disabled",
        )
    provided = request.headers.get("authorization", "") or ""
    if provided.lower().startswith("bearer "):
        provided = provided[7:].strip()
    else:
        provided = (request.headers.get("x-sandbox-token", "") or "").strip()
    # agent-studio:F-008 审查修复：恒定时间比较改为 bytes（str 版比较不支持非 ASCII 字符，
    # 令牌含非 ASCII 时会抛 TypeError 导致 500；编码失败按 401 拒绝）
    try:
        provided_bytes = provided.encode("utf-8")
        token_bytes = SANDBOX_AUTH_TOKEN.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise HTTPException(status_code=401, detail="Unauthorized") from exc
    if not provided_bytes or not hmac.compare_digest(provided_bytes, token_bytes):
        raise HTTPException(status_code=401, detail="Unauthorized")


@app.post("/run")
async def run_code(request: Request, _: None = Depends(require_sandbox_auth)):
    data = await request.json() or {}
    lang = data.get("language", "python")
    code = data.get("code", "")
    inputs = data.get("inputs", {})
    try:
        timeout = float(data.get("timeout", 10))
    except (TypeError, ValueError):
        timeout = 10.0

    if lang not in ("python", "javascript"):
        return JSONResponse({"output": {"return": None, "error": f"Unsupported language: {lang}"}})

    if not isinstance(code, str) or not code:
        return JSONResponse({"output": {"return": None, "error": "code is required"}})
    if len(code) > MAX_CODE_LENGTH:
        return JSONResponse(
            {"output": {"return": None, "error": f"code too large (>{MAX_CODE_LENGTH} chars)"}}
        )
    timeout = max(0.1, min(timeout, MAX_TIMEOUT_SECONDS))

    if _run_semaphore.locked():
        return JSONResponse(
            status_code=429,
            content={"output": {"return": None, "error": "Too many concurrent sandbox runs"}},
        )
    async with _run_semaphore:
        sandbox = sandbox_class(sandbox_config, dep_mgr)
        base_code = get_base_code(inputs, lang)
        exec_res = await asyncio.to_thread(sandbox.run, code, base_code, lang, timeout)

    if exec_res.retcode == 0:
        result = {"return": parse_result(exec_res.stdout), "error": None}
    else:
        result = {"return": "", "error": exec_res.stderr}
    return result


@app.get("/health")
def health_check():
    return JSONResponse({"status": "ok"})


def main():
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 5001))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()

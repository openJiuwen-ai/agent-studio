#!/usr/bin/env python3
import hmac
import os
import sys
import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from openjiuwen_sandbox_gateway.app.gateway import remote_server

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

app = FastAPI()

# agent-studio:F-008：gateway /run 必须携带 SANDBOX_AUTH_TOKEN 才能调用
SANDBOX_AUTH_TOKEN = os.getenv("SANDBOX_AUTH_TOKEN", "").strip()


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
    session = data.get("session", "default")

    if lang in ["python", "javascript"]:
        result = await remote_server(lang, code, inputs, session, timeout)
    else:
        result = {"return": None, "error": f"Unsupported language: {lang}"}

    return JSONResponse({"output": result})


@app.get("/health")
def health_check():
    return JSONResponse({"status": "ok"})

def main():
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8188))
    uvicorn.run(app, host=host, port=port)

if __name__ == "__main__":
    main()

"""可选的 API Token 鉴权。

默认 `API_TOKEN` 为空，保持 local-first 的无登录体验；一旦在 `.env` 里设置，
除健康检查、文档与 CORS 预检外，所有 `/api` 请求都要带：

- `Authorization: Bearer <token>`，或
- `X-API-Token: <token>`

这样把服务暴露到局域网/容器前，加一个共享令牌即可挡住未授权访问。
"""

from __future__ import annotations

import secrets

from fastapi import Request
from fastapi.responses import JSONResponse

from app.core.config import settings

PUBLIC_PATHS = {
    f"{settings.api_prefix}/health",
    f"{settings.api_prefix}/docs",
    f"{settings.api_prefix}/openapi.json",
    f"{settings.api_prefix}/redoc",
}


def provided_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    header_token = request.headers.get("X-API-Token", "").strip()
    if header_token:
        return header_token
    if request.method == "GET" and (
        "/chat/attachments/" in request.url.path
        or request.url.path.endswith("/file/raw")
        or "/preview/" in request.url.path
    ):
        return request.query_params.get("token", "").strip()
    return ""


async def require_api_token(request: Request, call_next):
    token = settings.api_token.strip()
    if (
        not token
        or request.method == "OPTIONS"
        or request.url.path in PUBLIC_PATHS
        or not request.url.path.startswith(settings.api_prefix)
    ):
        return await call_next(request)
    if secrets.compare_digest(provided_token(request), token):
        return await call_next(request)
    return JSONResponse(
        status_code=401,
        content={
            "error": {
                "code": "unauthorized",
                "message": "缺少或错误的 API Token",
                "details": {},
            }
        },
    )

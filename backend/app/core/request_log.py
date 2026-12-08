"""请求级日志：给每个请求生成/透传 request id，记录耗时与状态码。"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.core.config import settings

logger = logging.getLogger("app.request")


async def log_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        duration_ms = int((time.perf_counter() - started) * 1000)
        if not getattr(request.state, "suppress_crash_recording", False):
            logger.exception(
                "%s %s -> 500 %dms rid=%s",
                request.method,
                request.url.path,
                duration_ms,
                request_id,
            )
        raise

    duration_ms = int((time.perf_counter() - started) * 1000)
    response.headers["X-Request-ID"] = request_id
    if request.url.path.startswith(settings.api_prefix):
        # 轮询请求很多，只有慢请求或错误才用 INFO，其余降到 DEBUG。
        log = (
            logger.info
            if duration_ms >= settings.request_log_slow_ms or response.status_code >= 400
            else logger.debug
        )
        log(
            "%s %s -> %s %dms rid=%s",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
        )
    return response

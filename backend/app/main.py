from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager

if sys.platform == "win32":
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from app.api import harness_events
from app.api.router import api_router
from app.core.auth import require_api_token
from app.core.config import settings
from app.core.db import dispose_db, init_db
from app.core.errors import AppError, app_error_handler, unhandled_error_handler
from app.core.logging import configure_logging, record_unhandled_exception
from app.core.request_log import log_requests

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    settings.ensure_dirs()
    if not settings.api_token.strip():
        logger.warning(
            "API_TOKEN is not set: every /api route is unauthenticated. The "
            "console endpoint executes arbitrary commands — keep the service "
            "on loopback only, or set API_TOKEN before exposing it."
        )
    try:
        await init_db()
        logger.info("database initialized")
        from app.core.db import SessionLocal
        from app.services.recovery import recover_interrupted

        async with SessionLocal() as session:
            recovered_runs, recovered_jobs = await recover_interrupted(session)
        if recovered_runs or recovered_jobs:
            logger.warning(
                "recovered interrupted work on startup: %s agent runs and "
                "%s index jobs marked failed (CR-10)",
                recovered_runs,
                recovered_jobs,
            )
    except Exception:
        logger.exception("database initialization failed; API starts in degraded mode")

    try:
        from app.core.db import SessionLocal
        from app.services.ai_settings_service import load_into_runtime

        async with SessionLocal() as session:
            config = await load_into_runtime(session)
        logger.info(
            "ai config loaded: llm=%s/%s embedding=%s/%s",
            config.llm_provider,
            config.llm_model,
            config.embedding_provider,
            config.embedding_model,
        )
        from app.ai.model_directory import (
            load_persisted_live_models,
            refresh_registry_live_models,
        )

        load_persisted_live_models()
        live_refresh_task = asyncio.create_task(refresh_registry_live_models(config, force=False))
    except Exception:
        live_refresh_task = None
        logger.exception("could not load the stored AI settings; falling back to .env")
        try:
            from app.ai.runtime import env_config, set_config

            set_config(env_config())
        except Exception:
            logger.exception("failed to refresh runtime AI config from .env during degraded boot")

    try:
        from app.memory import memory_extract

        await memory_extract.recover_pending_jobs()
    except Exception:
        logger.exception("could not recover pending memory jobs")

    try:
        from app.kb.hot_graph import get_index_scheduler
        from app.services import index_service

        get_index_scheduler().set_on_flush(index_service.trigger_incremental_refresh)
    except Exception:
        logger.warning("挂载冷层防抖增量刷新回调失败", exc_info=True)
    yield
    if live_refresh_task is not None and not live_refresh_task.done():
        live_refresh_task.cancel()
    try:
        from app.kb.hot_graph import get_index_scheduler

        get_index_scheduler().set_on_flush(None)
    except Exception:
        logger.debug("卸载冷层防抖增量刷新回调失败", exc_info=True)
    try:
        from app.agent.tools.lsp_client import get_lsp_manager

        await get_lsp_manager().shutdown_all()
    except Exception:
        logger.warning("关闭常驻 LSP 进程失败", exc_info=True)
    try:
        from app.agent.tools.browser import reset_browser_manager

        await reset_browser_manager()
    except Exception:
        logger.warning("关闭内置无头浏览器失败", exc_info=True)
    try:
        # 进程收尾：取消所有会话的 Prompt Cache 预热任务（含在途重放），
        # 并等待其真正退出后才关闭 HTTP 客户端，避免后台重放继续使用旧连接。
        from app.agent.cache import areset_cache_managers

        await areset_cache_managers()
    except Exception:
        logger.warning("关闭会话缓存预热管理器失败", exc_info=True)
    from app.ai.http import close_http_client

    await close_http_client()
    await dispose_db()


async def _record_unhandled_error(request: Request, exc: Exception):
    """记录未处理异常后保持原有 500 响应行为（#33）。

    request.state.request_id 由 request_log 中间件写入；记录函数自身
    不会抛异常，因此这里总能继续走原有错误响应。诊断报告端点在处理期间
    会置位 suppress_crash_recording：报告生成失败不得再记成新崩溃，
    否则会形成“失败 → 记录 → 继续失败”的递归恶化。
    """
    if not getattr(request.state, "suppress_crash_recording", False):
        record_unhandled_exception(
            exc,
            method=request.method,
            path=request.url.path,
            request_id=getattr(request.state, "request_id", None),
        )
    return await unhandled_error_handler(request, exc)


app = FastAPI(
    title=f"{settings.app_name} API",
    version=settings.app_version,
    description="Local-first multi-agent software engineering platform with a code knowledge base.",
    lifespan=lifespan,
    docs_url=f"{settings.api_prefix}/docs",
    redoc_url=None,
    openapi_url=f"{settings.api_prefix}/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.middleware("http")(log_requests)
app.middleware("http")(require_api_token)

app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(Exception, _record_unhandled_error)

app.include_router(api_router, prefix=settings.api_prefix)
app.include_router(harness_events.router)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url=f"{settings.api_prefix}/docs")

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

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from app.api import harness_commands, harness_events
from app.api.router import api_router
from app.core.auth import require_api_token
from app.core.config import settings
from app.core.db import dispose_db, init_db
from app.core.errors import AppError, app_error_handler, unhandled_error_handler
from app.core.logging import configure_logging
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
    except Exception:
        logger.exception("could not load the stored AI settings; falling back to .env")

    try:
        from app.agents import memory_extract

        await memory_extract.recover_pending_jobs()
    except Exception:
        logger.exception("could not recover pending memory jobs")
    yield
    try:
        from app.agents.lsp_client import get_lsp_manager

        await get_lsp_manager().shutdown_all()
    except Exception:
        logger.warning("关闭常驻 LSP 进程失败", exc_info=True)
    from app.ai.http import close_http_client

    await close_http_client()
    await dispose_db()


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
app.add_exception_handler(Exception, unhandled_error_handler)

app.include_router(api_router, prefix=settings.api_prefix)
app.include_router(harness_events.router)
app.include_router(harness_commands.router)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url=f"{settings.api_prefix}/docs")

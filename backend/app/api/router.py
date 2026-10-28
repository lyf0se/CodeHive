from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    agents,
    ai_settings,
    benchmarks,
    chat,
    files,
    fs,
    health,
    index,
    metrics,
    tests,
    workspaces,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(ai_settings.router)
api_router.include_router(fs.router)
api_router.include_router(workspaces.router)
api_router.include_router(index.router)
api_router.include_router(files.router)
api_router.include_router(chat.router)
api_router.include_router(agents.router)
api_router.include_router(tests.router)
api_router.include_router(metrics.router)
api_router.include_router(benchmarks.router)

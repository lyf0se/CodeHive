from __future__ import annotations

from fastapi import APIRouter

from app.api import (
    ai_settings,
    benchmarks,
    chat,
    console,
    diagnostics,
    extensions,
    files,
    fs,
    health,
    index,
    mcp,
    memory,
    metrics,
    packages,
    skills,
    tests,
    workspaces,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(diagnostics.router)
api_router.include_router(extensions.router)
api_router.include_router(packages.router)
api_router.include_router(ai_settings.router)
api_router.include_router(fs.router)
api_router.include_router(workspaces.router)
api_router.include_router(index.router)
api_router.include_router(files.router)
api_router.include_router(skills.router)
api_router.include_router(mcp.router)
api_router.include_router(memory.router)
api_router.include_router(chat.router)
api_router.include_router(console.router)
api_router.include_router(tests.router)
api_router.include_router(metrics.router)
api_router.include_router(benchmarks.router)

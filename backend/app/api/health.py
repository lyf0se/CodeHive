from __future__ import annotations

from typing import Any
from fastapi import APIRouter

from app.ai.runtime import current
from app.core import metrics
from app.core.config import settings
from app.core.db import check_db
from app.agent.sandbox.execution import get_execution_service
from app.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    database_up, _detail = await check_db()
    config = current()
    return HealthResponse(
        status="ok" if database_up else "degraded",
        version=settings.app_version,
        env=settings.env,
        database="up" if database_up else "down",
        llm_configured=config.llm_configured,
        embedding_provider=config.embedding_provider,
        llm_model=config.llm_model,
        embedding_model=config.embedding_model,
        # CR-12：把静默降级（记忆/钩子/检索回退等）暴露出来。
        degradations=metrics.snapshot(),
    )


@router.get("/sandbox/status")
async def sandbox_status() -> dict[str, Any]:
    svc = get_execution_service()
    probe = svc.probe()
    is_docker = svc.sandbox_mode == "docker"
    return {
        "mode": svc.sandbox_mode,
        "full": probe.full,
        "enforcement": probe.enforcement.value,
        "reason": probe.reason,
        "warning": (
            None
            if (is_docker and probe.full)
            else "执行运行在宿主机进程中（未隔离），仅供本地开发调试使用"
        ),
    }

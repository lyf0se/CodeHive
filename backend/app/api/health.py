from __future__ import annotations

from typing import Any, Literal
from fastapi import APIRouter
from pydantic import BaseModel

from app.ai.runtime import current
from app.core import metrics
from app.core.config import settings
from app.core.db import check_db
from app.core.sandbox_settings import set_sandbox_mode
from app.core.trusted_roots import is_local_mode
from app.agent.sandbox.execution import get_execution_service
from app.schemas.common import HealthResponse

router = APIRouter(tags=["health"])


class SandboxModeUpdate(BaseModel):
    mode: Literal["subprocess", "docker"]


def _build_sandbox_status() -> dict[str, Any]:
    svc = get_execution_service()
    probe = svc.probe()
    docker_probe = svc.probe_docker()
    active_mode = svc.sandbox_mode
    is_docker = active_mode == "docker"
    return {
        "mode": active_mode,
        "full": probe.full,
        "enforcement": probe.enforcement.value,
        "reason": probe.reason,
        "warning": (
            None
            if (is_docker and probe.full)
            else (
                f"Docker 隔离不可用：{probe.reason}"
                if is_docker
                else "执行运行在宿主机进程中（未隔离），仅供本地开发调试使用"
            )
        ),
        "can_switch": is_local_mode(),
        "docker_available": docker_probe.full,
        "docker_reason": docker_probe.reason,
    }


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
    return _build_sandbox_status()


@router.put("/sandbox/mode")
async def update_sandbox_mode(payload: SandboxModeUpdate) -> dict[str, Any]:
    """在本地模式下热切换并持久化执行沙箱模式（subprocess | docker）。"""
    set_sandbox_mode(payload.mode)
    return _build_sandbox_status()

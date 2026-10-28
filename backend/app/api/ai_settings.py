from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.runtime import current
from app.core.db import get_db
from app.schemas.ai import AIConfigUpdate, AIConfigView, AITestRequest, AITestResult
from app.services import ai_settings_service

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/config", response_model=AIConfigView)
async def read_ai_config() -> AIConfigView:
    return ai_settings_service.view_of(current())


@router.put("/config", response_model=AIConfigView)
async def update_ai_config(
    payload: AIConfigUpdate,
    db: AsyncSession = Depends(get_db),
) -> AIConfigView:
    config = await ai_settings_service.update(db, payload)
    return ai_settings_service.view_of(config)


@router.post("/test", response_model=AITestResult)
async def test_ai_config(payload: AITestRequest) -> AITestResult:
    """Probe the draft configuration without saving it."""
    return await ai_settings_service.test_connection(payload)

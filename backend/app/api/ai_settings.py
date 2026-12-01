from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import model_directory
from app.ai.registry import ModelRegistry
from app.ai.runtime import current
from app.core.db import get_db
from app.schemas.ai import (
    AIConfigUpdate,
    AIConfigView,
    AIRegistryView,
    AITestRequest,
    AITestResult,
    ModelEntryOut,
    ModelFetchRequest,
    ModelFetchOut,
    ModelSwitchRequest,
    ModelUpsertRequest,
    PickerVisibilityRequest,
    RegistryRefreshRequest,
)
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


@router.get("/registry", response_model=AIRegistryView)
async def read_ai_registry() -> AIRegistryView:
    """返回聚合全部已保存档案与环境变量供应商的统一模型注册表视图。"""
    registry = ModelRegistry.from_config(current())
    return AIRegistryView.model_validate(registry.to_dict())


@router.post("/registry/refresh", response_model=AIRegistryView)
async def refresh_ai_registry(
    payload: RegistryRefreshRequest | None = None,
) -> AIRegistryView:
    """并发实时拉取已配置或环境变量供应商的远端模型列表并刷新注册表视图。"""
    req = payload or RegistryRefreshRequest()
    live_models = await model_directory.refresh_registry_live_models(
        current(),
        provider_id=req.provider_id,
        profile_id=req.profile_id,
        force=req.force,
    )
    registry = ModelRegistry.from_config(current(), live_models=live_models)
    return AIRegistryView.model_validate(registry.to_dict())


@router.post("/switch", response_model=AIConfigView)
async def switch_ai_model(
    payload: ModelSwitchRequest,
    db: AsyncSession = Depends(get_db),
) -> AIConfigView:
    """快速切换当前激活的供应商档案、模型与默认思考深度。"""
    config = await ai_settings_service.switch_model(db, payload)
    return ai_settings_service.view_of(config)


@router.post("/picker-visibility", response_model=AIRegistryView)
async def update_ai_picker_visibility(
    payload: PickerVisibilityRequest,
    db: AsyncSession = Depends(get_db),
) -> AIRegistryView:
    """更新聊天模型选择器中单个模型或整组供应商的显示/隐藏状态。"""
    config = await ai_settings_service.update_picker_visibility(db, payload)
    registry = ModelRegistry.from_config(config)
    return AIRegistryView.model_validate(registry.to_dict())


@router.get("/models", response_model=list[ModelEntryOut])
async def list_model_entries(
    provider: str | None = None,
    modality: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[ModelEntryOut]:
    rows = await model_directory.list_entries(db, provider_id=provider, modality=modality)
    return [ModelEntryOut.model_validate(row) for row in rows]


@router.post("/models/fetch", response_model=ModelFetchOut)
async def fetch_provider_model_list(payload: ModelFetchRequest) -> ModelFetchOut:
    """用供应商 key 实时拉取远端模型列表（预览，并同步更新注册表缓存）。"""
    try:
        result = await model_directory.fetch_provider_models(
            payload.provider_id,
            base_url=payload.base_url,
            api_key=payload.api_key,
            profile_id=payload.profile_id,
            protocol=payload.protocol,
            auth_type=payload.auth_type,
            cache_live=True,
        )
    except Exception as exc:  # base_url 非法 / 供应商未知等
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc
    return ModelFetchOut.model_validate(result)


@router.put("/models", response_model=list[ModelEntryOut])
async def upsert_model_entries(
    payload: ModelUpsertRequest,
    db: AsyncSession = Depends(get_db),
) -> list[ModelEntryOut]:
    rows = await model_directory.upsert_entries(
        db, payload.provider_id, [item.model_dump() for item in payload.items]
    )
    return [ModelEntryOut.model_validate(row) for row in rows]


@router.delete("/models/{entry_id}", status_code=204)
async def delete_model_entry(entry_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> None:
    deleted = await model_directory.delete_entry(db, entry_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="model entry not found")


@router.post("/test", response_model=AITestResult)
async def test_ai_config(payload: AITestRequest) -> AITestResult:
    """Probe the draft configuration without saving it."""
    return await ai_settings_service.test_connection(payload)

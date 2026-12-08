from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import model_directory, oauth
from app.ai.registry import ModelRegistry
from app.ai.runtime import current
from app.core.db import get_db
from app.schemas.ai import (
    AIConfigUpdate,
    AIConfigView,
    AIRegistryView,
    AISettingsDiagnostics,
    AITestRequest,
    AITestResult,
    ModelEntryOut,
    ModelFetchRequest,
    ModelFetchOut,
    ModelSwitchRequest,
    ModelUpsertRequest,
    OAuthDevicePollRequest,
    OAuthDeviceStartOut,
    OAuthDeviceStartRequest,
    OAuthExchangeOut,
    OAuthPkceExchangeRequest,
    OAuthPkceStartOut,
    OAuthPkceStartRequest,
    OAuthProviderView,
    OAuthStatusOut,
    PickerVisibilityRequest,
    RegistryRefreshRequest,
)
from app.services import ai_settings_service


def _validation_error_path(loc: tuple[Any, ...]) -> str:
    """把 pydantic 的 loc 元组转换成点号 + 下标的稳定路径。"""
    parts: list[str] = []
    for item in loc:
        if item == "body" and not parts:
            continue
        if isinstance(item, int):
            if parts:
                parts[-1] = f"{parts[-1]}[{item}]"
            else:
                parts.append(f"[{item}]")
        else:
            parts.append(str(item))
    return ".".join(parts)


class _StructuredValidationRoute(APIRoute):
    """所有 /ai 设置类端点的请求校验错误统一为 {detail: {errors: [{path, message}]}}。"""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                errors = []
                for error in exc.errors():
                    path = (
                        ""
                        if error.get("type") == "json_invalid"
                        else _validation_error_path(tuple(error.get("loc", ())))
                    )
                    errors.append(
                        {
                            "path": path,
                            "message": str(error.get("msg", "invalid value")),
                        }
                    )
                raise HTTPException(status_code=422, detail={"errors": errors}) from exc

        return handler


router = APIRouter(prefix="/ai", tags=["ai"], route_class=_StructuredValidationRoute)


@router.get("/config", response_model=AIConfigView)
async def read_ai_config() -> AIConfigView:
    return ai_settings_service.view_of(current())


@router.get("/settings/schema")
async def read_ai_settings_schema() -> dict[str, Any]:
    """返回设置更新请求（AIConfigUpdate）的 JSON Schema。"""
    return AIConfigUpdate.model_json_schema()


@router.get("/settings/diagnostics", response_model=AISettingsDiagnostics)
async def read_ai_settings_diagnostics(
    db: AsyncSession = Depends(get_db),
) -> AISettingsDiagnostics:
    """返回配置间接引用的未解析诊断（不含解析后的密钥）。"""
    await ai_settings_service.ensure_current(db)
    return AISettingsDiagnostics.model_validate(ai_settings_service.config_diagnostics())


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
    modality: Literal["chat", "vision", "embedding", "classifier", "image"] | None = None,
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
@router.post("/models", response_model=list[ModelEntryOut])
async def upsert_model_entries(
    payload: ModelUpsertRequest,
    db: AsyncSession = Depends(get_db),
) -> list[ModelEntryOut]:
    """手工登记/更新模型目录条目（PUT 为既有入口，POST 为 #31 契约别名）。"""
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


# ------------------------------------------------------------------ OAuth 登录


@router.get("/oauth/providers", response_model=list[OAuthProviderView])
async def list_oauth_providers_route() -> list[OAuthProviderView]:
    """列出支持 OAuth 登录的供应商及其流程类型（PKCE / Device Code）。"""
    return [
        OAuthProviderView(
            id=spec.id,
            label=spec.label,
            flow=spec.flow,
            scopes=list(spec.scopes),
            redirect_uri=spec.redirect_uri,
            configured=bool(spec.client_id),
        )
        for spec in oauth.list_oauth_providers()
    ]


@router.post("/oauth/device/start", response_model=OAuthDeviceStartOut)
async def oauth_device_start(payload: OAuthDeviceStartRequest) -> OAuthDeviceStartOut:
    """发起 Device Code 流程，返回用户码与验证地址。"""
    return OAuthDeviceStartOut(**await oauth.start_device_authorization(payload.provider))


@router.post("/oauth/device/poll", response_model=OAuthExchangeOut)
async def oauth_device_poll(
    payload: OAuthDevicePollRequest,
    db: AsyncSession = Depends(get_db),
) -> OAuthExchangeOut:
    """轮询 Device Code 授权；授权成功后立即持久化令牌。"""
    # provider 统一按内置规格归一化（大小写/别名），写库与响应保持一致。
    provider_id = oauth.get_oauth_provider(payload.provider).id
    result = await oauth.poll_device_authorization(provider_id, payload.device_code)
    if result.status == "authorized" and result.token is not None:
        await ai_settings_service.store_oauth_token(db, result.token, provider_id)
    token = result.token
    return OAuthExchangeOut(
        status=result.status,
        provider=provider_id,
        expires_at=token.expires_at if token is not None else None,
        scope=token.scope if token is not None else "",
        detail=result.detail,
        interval=result.interval,
    )


@router.post("/oauth/pkce/start", response_model=OAuthPkceStartOut)
async def oauth_pkce_start(payload: OAuthPkceStartRequest) -> OAuthPkceStartOut:
    """发起 PKCE 授权码流程，返回授权 URL、state 与 code_verifier。"""
    return OAuthPkceStartOut(
        **oauth.start_pkce_authorization(payload.provider, payload.redirect_uri or "")
    )


@router.post("/oauth/pkce/exchange", response_model=OAuthExchangeOut)
async def oauth_pkce_exchange(
    payload: OAuthPkceExchangeRequest,
    db: AsyncSession = Depends(get_db),
) -> OAuthExchangeOut:
    """用授权码 + code_verifier 换取令牌并持久化。"""
    # provider 归一化后再兑换/写库，避免 "OpenAI" 之类的写法落库后归属失效。
    provider_id = oauth.get_oauth_provider(payload.provider).id
    token = await oauth.exchange_pkce_code(
        provider_id,
        code=payload.code,
        state=payload.state,
        code_verifier=payload.code_verifier,
        redirect_uri=payload.redirect_uri or "",
    )
    await ai_settings_service.store_oauth_token(db, token, provider_id)
    return OAuthExchangeOut(
        status="authorized",
        provider=provider_id,
        expires_at=token.expires_at,
        scope=token.scope,
    )


@router.get("/oauth/status", response_model=OAuthStatusOut)
async def oauth_status_route(db: AsyncSession = Depends(get_db)) -> OAuthStatusOut:
    """查询持久化 OAuth 令牌状态（只返回掩码提示）。"""
    return OAuthStatusOut(**await ai_settings_service.oauth_status(db))

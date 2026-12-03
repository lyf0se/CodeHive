"""S2-P1-3 生命周期回归：删除工作区 / 切模型 / 配置更新时清理缓存预热。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.ai.runtime import AIConfig
from app.schemas.ai import AIConfigUpdate


def _config() -> AIConfig:
    return AIConfig(
        llm_provider="anthropic",
        llm_base_url="https://api.example.com/v1",
        llm_api_key="{{SECRET_testkey0000000000000000000000}}",
        llm_model="claude-sonnet-4-5",
        llm_protocol="anthropic",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )


class _FakeResult:
    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def scalars(self) -> "_FakeResult":
        return self

    def all(self) -> list[Any]:
        return self._values


class _FakeDb:
    def __init__(self, conversation_ids: list[uuid.UUID], *, get_result: Any = None) -> None:
        self._conversation_ids = conversation_ids
        self._get_result = get_result
        self.deleted: list[Any] = []

    async def get(self, model: Any, key: Any) -> Any:
        if self._get_result is not None:
            return self._get_result
        return SimpleNamespace(
            id=key,
            root_path="/tmp/nonexistent-workspace",
            source_type="local",
            context_stats={"session_model": {"model": "old-model", "profile_id": "old"}},
        )

    async def execute(self, statement: Any) -> _FakeResult:
        return _FakeResult(self._conversation_ids)

    async def delete(self, item: Any) -> None:
        self.deleted.append(item)

    def add(self, item: Any) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def refresh(self, *args: Any, **kwargs: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_delete_workspace_closes_all_conversation_cache_managers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import workspace_service

    workspace_id = uuid.uuid4()
    conv_ids = [uuid.uuid4(), uuid.uuid4()]
    closed: list[str] = []
    monkeypatch.setattr(
        workspace_service, "get_workspace", lambda db, wid: _fake_workspace_async(wid)
    )
    monkeypatch.setattr(
        workspace_service.settings, "clone_root", "/tmp/nonexistent-clone-root", raising=False
    )
    from app.agent import cache as cache_module

    monkeypatch.setattr(cache_module, "close_cache_manager", lambda cid: closed.append(cid) or True)

    await workspace_service.delete_workspace(_FakeDb(conv_ids), workspace_id)

    assert closed == [str(cid) for cid in conv_ids]


async def _fake_workspace_async(wid: uuid.UUID) -> Any:
    return SimpleNamespace(id=wid, root_path="/tmp/nonexistent-workspace", source_type="local")


@pytest.mark.asyncio
async def test_update_conversation_model_closes_old_warm_on_model_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.chat import persist

    conv_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    conversation = SimpleNamespace(
        id=conv_id,
        workspace_id=workspace_id,
        context_stats={"session_model": {"model": "old-model", "profile_id": "old"}},
        updated_at=None,
    )
    monkeypatch.setattr(
        persist, "_conversation_for_workspace", lambda *a, **k: _async_value(conversation)
    )
    monkeypatch.setattr(persist, "current_ai", lambda: _config())
    monkeypatch.setattr(persist, "_conversation_out", lambda c: c)

    closed: list[str] = []
    from app.agent import cache as cache_module

    monkeypatch.setattr(cache_module, "close_cache_manager", lambda cid: closed.append(cid) or True)

    from app.ai.registry import ModelRegistry

    monkeypatch.setattr(
        ModelRegistry, "from_config", lambda cfg: SimpleNamespace(find=lambda **k: None)
    )

    from app.schemas.chat import ConversationModelUpdate

    payload = ConversationModelUpdate(provider="anthropic", model="new-model", profile_id="new")

    await persist.update_conversation_model(_FakeDb([]), workspace_id, conv_id, payload)
    assert closed == [str(conv_id)]


async def _async_value(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_update_conversation_model_keeps_warm_when_model_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.chat import persist

    conv_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    conversation = SimpleNamespace(
        id=conv_id,
        workspace_id=workspace_id,
        context_stats={"session_model": {"model": "old-model", "profile_id": "old"}},
        updated_at=None,
    )
    monkeypatch.setattr(
        persist, "_conversation_for_workspace", lambda *a, **k: _async_value(conversation)
    )
    monkeypatch.setattr(persist, "current_ai", lambda: _config())
    monkeypatch.setattr(persist, "_conversation_out", lambda c: c)
    from app.ai.registry import ModelRegistry

    monkeypatch.setattr(
        ModelRegistry, "from_config", lambda cfg: SimpleNamespace(find=lambda **k: None)
    )
    closed: list[str] = []
    from app.agent import cache as cache_module

    monkeypatch.setattr(cache_module, "close_cache_manager", lambda cid: closed.append(cid) or True)

    from app.schemas.chat import ConversationModelUpdate

    payload = ConversationModelUpdate(
        provider="anthropic", model="old-model", profile_id="old", thinking_level="low"
    )
    await persist.update_conversation_model(_FakeDb([]), workspace_id, conv_id, payload)
    assert closed == []


@pytest.mark.asyncio
async def test_ai_settings_update_resets_cache_managers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import ai_settings_service as svc

    calls: list[int] = []
    monkeypatch.setattr(svc, "reset_cache_managers_safely", lambda: calls.append(1))
    monkeypatch.setattr(svc, "set_config", lambda cfg: None)
    monkeypatch.setattr(svc, "reset_embedder_cache", lambda: None)

    async def _apply_model_directory(session: Any, config: AIConfig) -> AIConfig:
        return config

    monkeypatch.setattr(svc, "_apply_model_directory", _apply_model_directory)

    db = _FakeDb([])
    db.get = lambda model, key: _async_value(None)  # type: ignore[method-assign]
    await svc.update(db, AIConfigUpdate())

    assert calls == [1]

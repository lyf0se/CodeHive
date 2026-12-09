from __future__ import annotations

import uuid
from dataclasses import replace

import pytest

from app.ai import model_directory
from app.ai.catalog import get_llm_provider
from app.ai.model_directory import (
    suggest_context_tokens,
    suggest_max_output_tokens,
    suggest_modality,
)
from app.ai.runtime import env_config
from app.core.config import settings
from app.kb.embeddings import HashEmbedder
from app.schemas.ai import AIConfigUpdate, LLMConfigIn

pytestmark = pytest.mark.asyncio(loop_scope="session")


# ---------------------------------------------------------------- heuristics


def test_suggest_modality() -> None:
    assert suggest_modality("qwen2.5-embed") == "embedding"
    assert suggest_modality("bge-m3") == "embedding"
    assert suggest_modality("qwen2.5-vl-72b") == "vision"
    assert suggest_modality("gpt-4o") == "vision"
    assert suggest_modality("deepseek-chat") == "chat"


def test_suggest_context_tokens() -> None:
    assert suggest_context_tokens("moonshot-v1-32k") == 32_768
    assert suggest_context_tokens("qwen-long-128k") == 128_000
    assert suggest_context_tokens("deepseek-reasoner") == 65_536
    assert suggest_context_tokens("some-unknown-model") == 32_768


def test_suggest_max_output_tokens() -> None:
    assert suggest_max_output_tokens("deepseek-reasoner") == 8_192
    assert suggest_max_output_tokens("deepseek-chat") == 4_096


# ------------------------------------------------------------------- upsert


async def test_upsert_list_delete_entries(db_session) -> None:
    items = [
        {
            "model_id": "qwen3.7-plus",
            "display_name": "Qwen Plus",
            "modality": "chat",
            "context_tokens": 131_072,
            "max_output_tokens": 8_192,
            "enabled": True,
            "source": "fetched",
        },
        {
            "model_id": "text-embedding-v3",
            "modality": "embedding",
            "context_tokens": 8_192,
            "enabled": True,
            "source": "fetched",
        },
    ]
    rows = await model_directory.upsert_entries(db_session, "qwen", items)
    assert [row.model_id for row in rows] == ["qwen3.7-plus", "text-embedding-v3"]

    listed = await model_directory.list_entries(db_session, provider_id="qwen")
    assert len(listed) == 2

    # 更新同一 model_id：覆盖而不是新增。
    await model_directory.upsert_entries(
        db_session,
        "qwen",
        [
            {
                "model_id": "qwen3.7-plus",
                "display_name": "Qwen Plus (updated)",
                "modality": "chat",
                "context_tokens": 262_144,
                "max_output_tokens": 16_384,
                "enabled": False,
                "source": "manual",
            }
        ],
    )
    listed = await model_directory.list_entries(db_session, provider_id="qwen")
    assert len(listed) == 2
    target = next(row for row in listed if row.model_id == "qwen3.7-plus")
    assert target.display_name == "Qwen Plus (updated)"
    assert target.enabled is False

    # 清理：upsert 内部会 commit，测试数据不能留在开发库里。
    for row in listed:
        assert await model_directory.delete_entry(db_session, row.id) is True


# --------------------------------------------------------------- consumption


async def test_effective_context_window_falls_back_and_prefers_directory(
    db_session, monkeypatch
) -> None:
    """hermetic：lookup_active_entry 打桩，不依赖开发库里的真实目录数据。"""
    sentinel = settings.llm_context_window

    async def _no_entry(db):  # noqa: ANN001
        return None

    monkeypatch.setattr(model_directory, "lookup_active_entry", _no_entry)
    assert await model_directory.effective_context_window(db_session) == sentinel
    assert await model_directory.effective_max_output_tokens(db_session) is None

    class _FakeEntry:
        context_tokens = 131_072
        max_output_tokens = 8_192

    async def _with_entry(db):  # noqa: ANN001
        return _FakeEntry()

    monkeypatch.setattr(model_directory, "lookup_active_entry", _with_entry)
    assert await model_directory.effective_context_window(db_session) == 131_072
    assert await model_directory.effective_max_output_tokens(db_session) == 8_192


async def test_load_into_runtime_applies_directory_metadata(db_session, monkeypatch) -> None:
    """hermetic：config_from_row / lookup_entry 双打桩——绝不读写开发库里
    的真实 ai_settings 单例行与目录数据。"""
    from app.core.db import SessionLocal
    from app.models.ai_settings import AISettings, SINGLETON_ID
    from app.services import ai_settings_service

    # 虚构一对确定不会与下面 update 目标（deepseek/deepseek-chat）撞车的
    # 激活模型：真实 env_config() 在 CI（无 .env，默认即 deepseek-chat）和
    # 本地（.env 可能配 deepseek-chat）都可能等于 update 目标，那会让
    # "换到未登记模型"的断言失真——元数据命中而非回到 None。
    active = replace(env_config(), llm_provider="test-provider", llm_model="registered-model")

    class _FakeEntry:
        context_tokens = 200_000
        max_output_tokens = 8_192

    async def fake_lookup(db, provider_id, model_id):
        return (
            _FakeEntry()
            if (provider_id, model_id) == (active.llm_provider, active.llm_model)
            else None
        )

    monkeypatch.setattr(model_directory, "lookup_entry", fake_lookup)
    # load_into_runtime 在行不存在时直接走 env_config()（CI 空库路径），
    # 两个 fallback 桩都必须指向虚构的 active，测试才真正 hermetic。
    monkeypatch.setattr(ai_settings_service, "config_from_row", lambda row: active)
    monkeypatch.setattr(ai_settings_service, "env_config", lambda: active)

    # 快照真实单例行，测试后原样恢复（失败运行可能已改写它）。
    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
    snapshot = {c.name: getattr(row, c.name) for c in row.__table__.columns} if row else None

    config = await ai_settings_service.load_into_runtime(db_session)
    assert config.llm_context_tokens == 200_000
    assert config.llm_max_output_tokens == 8_192

    # 换到未登记的模型：元数据回到 None（消费点回退全局默认）。
    config = await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                api_key="sk-x",
                model="deepseek-chat",
            )
        ),
    )
    assert config.llm_context_tokens is None

    # 恢复真实配置行，并把进程内运行时状态一并还原。
    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
        if snapshot is not None:
            for key, value in snapshot.items():
                setattr(row, key, value)
            await session.commit()
    await ai_settings_service.load_into_runtime(db_session)


# --------------------------------------------------------------------- fetch


class _FakeResponse:
    def __init__(self, status_code: int = 200, payload: object | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = ""

    def json(self) -> object:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class _FakeHttpClient:
    is_closed = False

    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []

    async def get(self, url, headers=None):
        self.calls.append(url)
        return self.responses.pop(0)

    async def post(self, url, headers=None, json=None):  # pragma: no cover
        self.calls.append(url)
        return self.responses.pop(0)

    async def aclose(self) -> None:
        return None


async def test_fetch_parses_openai_models(monkeypatch) -> None:
    fake = _FakeHttpClient(
        [
            _FakeResponse(
                200,
                {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]},
            )
        ]
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    result = await model_directory.fetch_provider_models(
        "deepseek", base_url="https://api.deepseek.com/v1", api_key="sk-x"
    )
    assert result["error"] == ""
    ids = [item["model_id"] for item in result["models"]]
    assert ids == ["deepseek-chat", "deepseek-reasoner"]
    assert fake.calls == ["https://api.deepseek.com/v1/models"]


async def test_fetch_uses_api_tags_for_ollama(monkeypatch) -> None:
    fake = _FakeHttpClient(
        [
            _FakeResponse(404, {"error": "not found"}),
            _FakeResponse(200, {"models": [{"name": "llama3"}]}),
        ]
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    result = await model_directory.fetch_provider_models(
        "ollama",
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
    )
    assert result["models"][0]["model_id"] == "llama3"
    assert fake.calls == [
        "http://127.0.0.1:11434/v1/models",
        "http://127.0.0.1:11434/api/tags",
    ]


async def test_fetch_reports_error_without_raising(monkeypatch) -> None:
    fake = _FakeHttpClient([_FakeResponse(401, {"error": "bad key"})])
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    result = await model_directory.fetch_provider_models(
        "deepseek", base_url="https://api.deepseek.com/v1", api_key="sk-bad"
    )
    assert result["models"] == []
    assert "401" in result["error"]


async def test_fetch_resolves_key_from_stored_config(monkeypatch) -> None:
    """没有显式 key 时回退到当前配置的 LLM key（fetch 不应要求重新输入）。"""
    captured: dict[str, str] = {}

    class _CapturingClient(_FakeHttpClient):
        async def get(self, url, headers=None):
            captured["auth"] = (headers or {}).get("Authorization", "")
            return _FakeResponse(200, {"data": []})

    from app.ai import runtime

    class StoredConfig:
        llm_provider = "deepseek"
        llm_api_key = "sk-stored"

    monkeypatch.setattr(runtime, "current", lambda: StoredConfig())
    monkeypatch.setattr(model_directory, "get_http_client", lambda: _CapturingClient([]))
    await model_directory.fetch_provider_models("deepseek", base_url="https://api.deepseek.com/v1")
    assert captured["auth"].startswith("Bearer ")


# ------------------------------------------------------- gateway consumption


def test_gateway_default_max_tokens_capped_by_directory() -> None:
    from dataclasses import replace

    from app.ai.gateway import LLMGateway

    config = replace(env_config(), llm_max_tokens=16_384, llm_max_output_tokens=8_192)
    gateway = LLMGateway(config)
    assert gateway._default_max_tokens() == 8_192

    config = replace(config, llm_max_output_tokens=None)
    assert LLMGateway(config)._default_max_tokens() == 16_384


def test_embedder_hash_is_offline() -> None:
    embedder = HashEmbedder()
    # 只是不再依赖网络：离线路径回归保护（CR-07 后 embed 走线程池）。
    assert embedder.name == "hash-v1"


def test_preset_catalog_still_loads() -> None:
    preset = get_llm_provider("deepseek")
    assert preset is not None and preset.base_url.endswith("/v1")


# ------------------------------------------------- API 层（序列化回归）


async def test_models_endpoints_serialize_uuid_ids(db_session) -> None:
    """回归：目录非空时 GET /ai/models 曾因 id 声明成 str 而 500。

    这里直接走端点函数，验证 ModelEntryOut 能把 ORM 的 UUID 序列化出来。
    """
    from app.api.ai_settings import (
        delete_model_entry,
        list_model_entries,
        upsert_model_entries,
    )
    from app.schemas.ai import ModelEntryIn, ModelUpsertRequest

    provider = f"api-test-{uuid.uuid4().hex[:6]}"
    created = await upsert_model_entries(
        ModelUpsertRequest(
            provider_id=provider,
            items=[ModelEntryIn(model_id="m-1", modality="chat", context_tokens=1000)],
        ),
        db_session,
    )
    assert created and isinstance(created[0].id, uuid.UUID)

    listed = await list_model_entries(provider=provider, modality=None, db=db_session)
    assert len(listed) == 1
    assert listed[0].model_id == "m-1"
    # 前端要的是字符串（pydantic 序列化后）
    assert isinstance(listed[0].model_dump(mode="json")["id"], str)

    await delete_model_entry(listed[0].id, db_session)
    assert await list_model_entries(provider=provider, modality=None, db=db_session) == []


async def test_models_endpoint_accepts_new_modalities_and_meta(db_session) -> None:
    """#31：POST /ai/models 登记 classifier/image 并按 modality 筛选，meta 原样往返。"""
    from app.api.ai_settings import (
        delete_model_entry,
        list_model_entries,
        upsert_model_entries,
    )
    from app.schemas.ai import ModelEntryIn, ModelUpsertRequest

    provider = f"api-multi-{uuid.uuid4().hex[:6]}"
    created = await upsert_model_entries(
        ModelUpsertRequest(
            provider_id=provider,
            items=[
                ModelEntryIn(
                    model_id="intent-classifier",
                    modality="classifier",
                    meta={"model_type": "classifier", "protocol": "openai"},
                ),
                ModelEntryIn(model_id="dall-e-3", modality="image"),
            ],
        ),
        db_session,
    )
    assert [row.modality for row in created] == ["classifier", "image"]
    assert created[0].meta["model_type"] == "classifier"

    filtered = await list_model_entries(provider=provider, modality="image", db=db_session)
    assert [row.model_id for row in filtered] == ["dall-e-3"]

    for row in created:
        await delete_model_entry(row.id, db_session)


async def test_fetch_without_key_returns_builtin_catalog(monkeypatch) -> None:
    """没有密钥时直接返回供应商内置目录，不发网络请求。"""
    from app.ai import runtime

    class NoKeyConfig:
        llm_provider = "deepseek"
        llm_api_key = ""

    monkeypatch.setattr(runtime, "current", lambda: NoKeyConfig())
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    def explode() -> None:
        raise AssertionError("built-in catalog must not hit the network")

    monkeypatch.setattr(model_directory, "get_http_client", explode)

    result = await model_directory.fetch_provider_models("deepseek")

    assert result["error"] == ""
    ids = [item["model_id"] for item in result["models"]]
    assert ids, "built-in catalog should list models"
    assert all(item["known"] for item in result["models"])


async def test_builtin_catalog_carries_preset_metadata(monkeypatch) -> None:
    """内置目录带真实的上下文/输出长度，不用靠命名猜测。"""
    from app.ai import runtime

    class NoKeyConfig:
        llm_provider = "deepseek"
        llm_api_key = ""

    monkeypatch.setattr(runtime, "current", lambda: NoKeyConfig())
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(
        model_directory, "get_http_client", lambda: (_ for _ in ()).throw(AssertionError())
    )

    result = await model_directory.fetch_provider_models("deepseek")
    entry = next(item for item in result["models"] if item["model_id"] == "deepseek-v4-pro")

    assert entry["suggested_context_tokens"] == 1_000_000
    assert entry["suggested_max_output_tokens"] == 65_536


async def test_fetch_anthropic_protocol_models(monkeypatch) -> None:
    captured: dict[str, str] = {}

    class _AntClient:
        async def get(self, url, headers=None):
            captured["url"] = url
            captured.update({k.lower(): v for k, v in (headers or {}).items()})
            return _FakeResponse(
                200,
                {"data": [{"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"}]},
            )

    monkeypatch.setattr(model_directory, "get_http_client", lambda: _AntClient())
    result = await model_directory.fetch_provider_models(
        "anthropic",
        base_url="https://api.anthropic.com",
        api_key="sk-ant-test",
        protocol="anthropic",
    )
    assert result["error"] == ""
    assert captured["url"] == "https://api.anthropic.com/v1/models"
    assert captured["x-api-key"] == "sk-ant-test"
    assert captured["anthropic-version"] == "2023-06-01"
    assert result["models"][0]["model_id"] == "claude-sonnet-4-5"
    assert result["models"][0]["display_name"] == "Claude Sonnet 4.5"


async def test_fetch_extracts_openrouter_metadata(monkeypatch) -> None:
    fake = _FakeHttpClient(
        [
            _FakeResponse(
                200,
                {
                    "data": [
                        {
                            "id": "custom/live-gateway-model",
                            "name": "Live Gateway Model",
                            "context_length": 200_000,
                            "top_provider": {"max_completion_tokens": 16_384},
                        }
                    ]
                },
            )
        ]
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    result = await model_directory.fetch_provider_models(
        "openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-or-test",
    )
    assert result["error"] == ""
    item = result["models"][0]
    assert item["model_id"] == "custom/live-gateway-model"
    assert item["suggested_context_tokens"] == 200_000
    assert item["suggested_max_output_tokens"] == 16_384


async def test_fetch_parses_gateway_reasoning_flag(monkeypatch) -> None:
    fake = _FakeHttpClient(
        [
            _FakeResponse(
                200,
                {
                    "data": [
                        {
                            "id": "workbuddy/hy4flash-free",
                            "display_name": "Hy4 flash",
                            "context_length": 960_000,
                            "max_output_tokens": 64_000,
                            "reasoning": True,
                            "reasoning_levels": ["high"],
                            "supported_reasoning_levels": [{"effort": "high"}],
                        },
                        {
                            "id": "workbuddy/deepseek-v4.1-flash",
                            "display_name": "DeepSeek-V4.1-Flash",
                            "context_length": 1_000_000,
                            "max_output_tokens": 128_000,
                            "reasoning": True,
                            "reasoning_levels": ["none", "low", "high", "max"],
                        },
                    ]
                },
            )
        ]
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    result = await model_directory.fetch_provider_models(
        "custom",
        base_url="http://127.0.0.1:3425/v1",
        api_key="magpie",
    )
    assert result["error"] == ""
    hy = result["models"][0]
    assert hy["model_id"] == "workbuddy/hy4flash-free"
    assert hy["suggested_context_tokens"] == 960_000
    assert hy["suggested_max_output_tokens"] == 64_000
    assert hy["is_reasoning"] is True
    assert hy["reasoning_levels"] == ["high"]
    assert hy["thinking_level_map"]["off"] is None
    assert hy["thinking_level_map"]["high"] == "high"

    ds = result["models"][1]
    assert ds["reasoning_levels"] == ["none", "low", "high", "max"]
    assert ds["thinking_level_map"]["off"] == "none"
    assert ds["thinking_level_map"]["max"] == "max"
    assert ds["thinking_level_map"]["medium"] is None


async def test_live_cache_disk_persistence_vision_and_pricing(monkeypatch, tmp_path) -> None:
    cache_file = tmp_path / "live_models_cache.json"
    monkeypatch.setattr(model_directory, "_LIVE_CACHE_PATH", cache_file)
    model_directory.clear_live_models_cache(clear_disk=True)

    fake = _FakeHttpClient(
        [
            _FakeResponse(
                200,
                {
                    "data": [
                        {
                            "id": "vision/pro-1",
                            "display_name": "Vision Pro",
                            "context_length": 256_000,
                            "max_output_tokens": 16_384,
                            "reasoning": True,
                            "reasoning_levels": ["low", "high"],
                            "modalities": {"input": ["text", "image"]},
                            "pricing": {"input": 1.5, "output": 6.0, "cache_read": 0.15},
                        }
                    ]
                },
            )
        ]
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: fake)
    res = await model_directory.fetch_provider_models(
        "custom",
        base_url="http://127.0.0.1:3425/v1",
        api_key="test-key",
        profile_id="prof-persist",
        cache_live=True,
    )
    assert res["error"] == ""
    model = res["models"][0]
    assert model["supports_vision"] is True
    assert model["input_modalities"] == ["text", "image"]
    assert model["pricing"]["input_per_token"] == pytest.approx(1.5)
    assert cache_file.exists()

    # 模拟进程重启：清空内存缓存后直接从磁盘加载
    model_directory.clear_live_models_cache(clear_disk=False)
    assert model_directory.get_cached_live_models() == {}
    loaded = model_directory.load_persisted_live_models(force=True)
    assert "prof-persist" in loaded
    snapshot = model_directory.get_cached_live_models()
    restored = snapshot["prof-persist"]
    assert len(restored) == 1
    assert restored[0]["model_id"] == "vision/pro-1"
    assert restored[0]["pricing"]["output_per_token"] == pytest.approx(6.0)
    model_directory.clear_live_models_cache(clear_disk=True)


def test_public_config_hides_dev_only_embedding_providers() -> None:
    """面向前端公开的向量目录默认隐藏 local/hash 调试项，仍兼容显式激活回显。"""
    from dataclasses import replace

    from app.services.ai_settings_service import view_of

    normal_cfg = replace(env_config(), embedding_provider="qwen-dashscope")
    normal_ids = {item.id for item in view_of(normal_cfg).catalog["embedding"]}
    assert "qwen-dashscope" in normal_ids
    assert "ollama" in normal_ids
    assert "local" not in normal_ids
    assert "hash" not in normal_ids

    hash_cfg = replace(env_config(), embedding_provider="hash")
    hash_ids = {item.id for item in view_of(hash_cfg).catalog["embedding"]}
    assert "hash" in hash_ids
    assert "local" not in hash_ids

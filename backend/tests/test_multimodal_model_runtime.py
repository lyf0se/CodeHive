"""#31 多类型模型运行时：目录 CRUD / 筛选 / 能力画像 / classifier & image 运行时。"""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any

import pytest

from app.ai import model_directory
from app.ai.capabilities import ModelCapabilities, resolve_capabilities
from app.core.errors import AppError

pytestmark = pytest.mark.asyncio(loop_scope="session")


# ------------------------------------------------------------- 目录 CRUD / 筛选


def test_multimodal_preset_meta_defaults() -> None:
    """ModelPreset 新增 meta 字段默认空字典，既有预设行为不变。"""
    from app.ai.catalog import ModelPreset

    preset = ModelPreset("x", "X")
    assert preset.modality == "chat"
    assert preset.meta == {}


def test_suggest_modality_new_types() -> None:
    assert model_directory.suggest_modality("bge-reranker-v2") == "classifier"
    assert model_directory.suggest_modality("intent-classifier") == "classifier"
    assert model_directory.suggest_modality("dall-e-3") == "image"
    assert model_directory.suggest_modality("flux-pro") == "image"
    # 既有推断不得回退。
    assert model_directory.suggest_modality("deepseek-chat") == "chat"
    assert model_directory.suggest_modality("gpt-4o") == "vision"
    assert model_directory.suggest_modality("bge-m3") == "embedding"


async def test_crud_and_filter_classifier_image_with_meta(db_session) -> None:
    provider = f"multi-{uuid.uuid4().hex[:6]}"
    items = [
        {
            "model_id": "intent-classifier",
            "modality": "classifier",
            "source": "manual",
            "meta": {"model_type": "classifier", "protocol": "openai", "max_labels": 8},
        },
        {
            "model_id": "dall-e-3",
            "modality": "image",
            "source": "manual",
            "meta": {
                "model_type": "image",
                "protocol": "openai",
                "supported_sizes": ["1024x1024"],
            },
        },
    ]
    rows = await model_directory.upsert_entries(db_session, provider, items)
    assert [row.modality for row in rows] == ["classifier", "image"]

    classifiers = await model_directory.list_entries(db_session, modality="classifier")
    images = await model_directory.list_entries(db_session, modality="image")
    assert any(row.model_id == "intent-classifier" for row in classifiers)
    assert any(row.model_id == "dall-e-3" for row in images)

    saved = next(row for row in classifiers if row.model_id == "intent-classifier")
    assert saved.meta["model_type"] == "classifier"
    assert saved.meta["protocol"] == "openai"

    # 更新不携带 meta 时保留原画像。
    await model_directory.upsert_entries(
        db_session,
        provider,
        [{"model_id": "intent-classifier", "modality": "classifier", "display_name": "renamed"}],
    )
    updated = await model_directory.lookup_entry(db_session, provider, "intent-classifier")
    assert updated is not None and updated.display_name == "renamed"
    assert updated.meta["max_labels"] == 8

    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


async def test_unknown_modality_falls_back_to_chat(db_session) -> None:
    rows = await model_directory.upsert_entries(
        db_session,
        f"weird-{uuid.uuid4().hex[:6]}",
        [{"model_id": "mystery", "modality": "unknown-type"}],
    )
    assert rows[0].modality == "chat"
    await model_directory.delete_entry(db_session, rows[0].id)


# ----------------------------------------------------------------- 能力画像


def test_resolve_capabilities_classifier() -> None:
    caps = resolve_capabilities(
        "intent-classifier",
        modality="classifier",
        catalog_meta={"model_type": "classifier", "max_labels": 12, "cost_hint": "low"},
    )
    assert caps.modality == "classifier"
    assert caps.max_labels == 12
    assert caps.cost_hint == "low"
    assert caps.supported_sizes == ()
    # 通用画像字段仍可用，主对话链路不受影响。
    assert caps.context_window > 0
    assert isinstance(caps, ModelCapabilities)


def test_resolve_capabilities_image_defaults_and_overrides() -> None:
    caps = resolve_capabilities("dall-e-3", modality="image")
    assert caps.modality == "image"
    assert "1024x1024" in caps.supported_sizes
    assert caps.supported_qualities == ("standard", "hd")
    assert caps.max_labels is None

    overridden = resolve_capabilities(
        "flux-pro",
        modality="image",
        catalog_meta={
            "supported_sizes": ["512x512", "512x512"],
            "supported_qualities": ["draft"],
            "cost_hint": "per-image",
        },
    )
    assert overridden.supported_sizes == ("512x512",)
    assert overridden.supported_qualities == ("draft",)
    assert overridden.cost_hint == "per-image"


def test_resolve_capabilities_unknown_modality_degrades_to_chat() -> None:
    caps = resolve_capabilities("mystery", modality="quantum", catalog_meta={"max_labels": 99})
    assert caps.modality == "chat"
    assert caps.max_labels is None


def test_resolve_capabilities_backward_compatible() -> None:
    caps = resolve_capabilities("deepseek-chat")
    assert caps.modality == "chat"
    assert caps.supported_sizes == ()
    assert caps.supported_qualities == ()


# ------------------------------------------------------------- 运行时未配置错误


async def test_classify_without_model_raises_503(db_session, monkeypatch) -> None:
    async def _empty(*args, **kwargs):  # noqa: ANN002, ANN003
        return []

    monkeypatch.setattr(model_directory, "list_entries", _empty)
    with pytest.raises(AppError) as exc:
        await model_directory.classify(db_session, "hello", ["a", "b"])
    assert exc.value.status_code == 503
    assert exc.value.code == "classifier_model_not_configured"


async def test_generate_image_without_model_raises_503(db_session, monkeypatch) -> None:
    async def _empty(*args, **kwargs):  # noqa: ANN002, ANN003
        return []

    monkeypatch.setattr(model_directory, "list_entries", _empty)
    with pytest.raises(AppError) as exc:
        await model_directory.generate_image(db_session, "a cat")
    assert exc.value.status_code == 503
    assert exc.value.code == "image_model_not_configured"


async def test_classify_rejects_invalid_arguments(db_session) -> None:
    with pytest.raises(AppError) as exc:
        await model_directory.classify(db_session, "", ["a"])
    assert exc.value.status_code == 400
    with pytest.raises(AppError) as exc:
        await model_directory.classify(db_session, "hello", [])
    assert exc.value.status_code == 400
    with pytest.raises(AppError) as exc:
        await model_directory.generate_image(db_session, "")
    assert exc.value.status_code == 400


# ------------------------------------------------------- classifier stub 端到端


class _FakeResponse:
    def __init__(self, status_code: int, payload: object, text: str = "upstream error") -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self) -> object:
        return self._payload


class _StubClient:
    is_closed = False

    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.calls: list[dict] = []

    async def post(self, url, headers=None, json=None):
        self.calls.append({"url": url, "headers": headers or {}, "json": json})
        return self.response

    async def get(self, url, headers=None):  # pragma: no cover - 本套件只用 post
        raise AssertionError("unexpected GET")

    async def aclose(self) -> None:
        return None


async def test_classify_stub_end_to_end(db_session, monkeypatch) -> None:
    from app.ai import runtime

    provider = f"cls-{uuid.uuid4().hex[:6]}"
    await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "intent-classifier",
                "modality": "classifier",
                "meta": {
                    "model_type": "classifier",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:9999/v1",
                    "secret_ref": "env:CODEHIVE_SECRET_CLASSIFIER_KEY",
                },
            }
        ],
    )
    monkeypatch.setenv("CODEHIVE_SECRET_CLASSIFIER_KEY", "sk-classifier-1234567890abcdef")

    class StubConfig:
        llm_provider = provider
        llm_model = "intent-classifier"
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    stub = _StubClient(
        _FakeResponse(
            200,
            {"choices": [{"message": {"content": '{"label":"billing","confidence":0.87}'}}]},
        )
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: stub)

    result = await model_directory.classify(
        db_session, "How do I pay?", ["billing", "support"], provider_id=provider
    )
    assert result["label"] == "billing"
    assert result["confidence"] == pytest.approx(0.87)
    assert result["meta"]["model_type"] == "classifier"
    assert stub.calls[0]["url"] == "http://127.0.0.1:9999/v1/chat/completions"
    assert stub.calls[0]["headers"]["Authorization"] == "Bearer sk-classifier-1234567890abcdef"
    assert stub.calls[0]["json"]["response_format"] == {"type": "json_object"}
    assert "billing" in stub.calls[0]["json"]["messages"][0]["content"]

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


async def test_classify_rejects_label_outside_candidates(db_session, monkeypatch) -> None:
    from app.ai import runtime

    provider = f"cls-{uuid.uuid4().hex[:6]}"
    await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "intent-classifier",
                "modality": "classifier",
                "meta": {
                    "base_url": "http://127.0.0.1:9999/v1",
                    "secret_ref": "env:CODEHIVE_SECRET_CLASSIFIER_KEY",
                },
            }
        ],
    )
    monkeypatch.setenv("CODEHIVE_SECRET_CLASSIFIER_KEY", "sk-classifier-1234567890abcdef")

    class StubConfig:
        llm_provider = provider
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    monkeypatch.setattr(
        model_directory,
        "get_http_client",
        lambda: _StubClient(
            _FakeResponse(
                200,
                {"choices": [{"message": {"content": '{"label":"hacker","confidence":0.9}'}}]},
            )
        ),
    )
    with pytest.raises(AppError) as exc:
        await model_directory.classify(db_session, "hello", ["safe"], provider_id=provider)
    assert exc.value.status_code == 502

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


# --------------------------------------------------------- image stub 端到端


async def test_generate_image_stub_end_to_end(db_session, monkeypatch) -> None:
    from app.ai import runtime

    provider = f"img-{uuid.uuid4().hex[:6]}"
    await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "dall-e-3",
                "modality": "image",
                "meta": {
                    "model_type": "image",
                    "protocol": "openai",
                    "base_url": "http://127.0.0.1:9999/v1",
                    "secret_ref": "env:CODEHIVE_SECRET_IMAGE_KEY",
                },
            }
        ],
    )
    monkeypatch.setenv("CODEHIVE_SECRET_IMAGE_KEY", "{{API_KEY_1j8nxcx5}}")

    class StubConfig:
        llm_provider = provider
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    stub = _StubClient(
        _FakeResponse(200, {"created": 123, "data": [{"url": "https://img.test/a.png"}]})
    )
    monkeypatch.setattr(model_directory, "get_http_client", lambda: stub)

    result = await model_directory.generate_image(
        db_session, "a cat", size="1024x1024", quality="hd"
    )
    assert result["url"] == "https://img.test/a.png"
    assert result["meta"]["model_type"] == "image"
    assert result["meta"]["created"] == 123
    assert stub.calls[0]["url"] == "http://127.0.0.1:9999/v1/images/generations"
    assert stub.calls[0]["headers"]["Authorization"] == "Bearer {{API_KEY_1j8nxcx5}}"
    assert stub.calls[0]["json"]["size"] == "1024x1024"
    assert stub.calls[0]["json"]["quality"] == "hd"

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


async def test_generate_image_b64_contract(db_session, monkeypatch) -> None:
    from app.ai import runtime

    provider = f"img-{uuid.uuid4().hex[:6]}"
    await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "flux-pro",
                "modality": "image",
                "meta": {
                    "base_url": "http://127.0.0.1:9999/v1",
                    "secret_ref": "env:CODEHIVE_SECRET_IMAGE_KEY",
                },
            }
        ],
    )
    monkeypatch.setenv("CODEHIVE_SECRET_IMAGE_KEY", "{{API_KEY_1j8nxcx5}}")

    class StubConfig:
        llm_provider = provider
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    valid_png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR").decode("ascii")
    monkeypatch.setattr(
        model_directory,
        "get_http_client",
        lambda: _StubClient(_FakeResponse(200, {"data": [{"b64_json": valid_png_b64}]})),
    )
    result = await model_directory.generate_image(db_session, "a dog")
    assert result["b64"] == valid_png_b64
    assert "url" not in result

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


# --------------------------------------------------- 复审三项修复的回归断言


async def test_api_key_never_persisted_or_echoed(db_session) -> None:
    """修复 1：明文 api_key 不落库，目录 API 回显不含任何密钥。"""
    from app.api.ai_settings import list_model_entries, upsert_model_entries
    from app.schemas.ai import ModelEntryIn, ModelUpsertRequest

    provider = f"secret-{uuid.uuid4().hex[:6]}"
    secret = "{{API_KEY_gp918bpr}}"
    created = await upsert_model_entries(
        ModelUpsertRequest(
            provider_id=provider,
            items=[
                ModelEntryIn(
                    model_id="intent-classifier",
                    modality="classifier",
                    meta={"api_key": secret, "secret_ref": "env:CODEHIVE_SECRET_CLASSIFIER_KEY"},
                )
            ],
        ),
        db_session,
    )
    assert created
    # 回显的 meta 不含明文密钥。
    dumped = created[0].model_dump(mode="json")["meta"]
    assert secret not in str(dumped)
    assert "api_key" not in dumped or dumped["api_key"] == "[REDACTED]"
    assert dumped["secret_ref"] == "env:CODEHIVE_SECRET_CLASSIFIER_KEY"

    # 数据库里也不含明文。
    row = await model_directory.lookup_entry(db_session, provider, "intent-classifier")
    assert row is not None and secret not in str(row.meta)
    assert "api_key" not in row.meta
    assert row.meta["secret_ref"] == "env:CODEHIVE_SECRET_CLASSIFIER_KEY"

    listed = await list_model_entries(provider=provider, modality=None, db=db_session)
    assert secret not in str(listed[0].model_dump(mode="json"))

    for entry in created:
        await model_directory.delete_entry(db_session, entry.id)


async def test_plain_api_key_is_rejected_at_write(db_session) -> None:
    """修复 1：历史调用方传明文 api_key 时直接剥离，不写 secret_ref。"""
    provider = f"secret-{uuid.uuid4().hex[:6]}"
    secret = "{{API_KEY_6e3c9hjn}}"
    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "dall-e-3",
                "modality": "image",
                "meta": {"api_key": secret},
            }
        ],
    )
    assert rows[0].meta.get("secret_ref") is None
    assert secret not in str(rows[0].meta)
    await model_directory.delete_entry(db_session, rows[0].id)


async def test_non_openai_protocol_returns_501(db_session, monkeypatch) -> None:
    """修复 2：responses/anthropic 画像明确 501，不按 OpenAI 端点发包。"""
    from app.ai import runtime

    provider = f"proto-{uuid.uuid4().hex[:6]}"
    for protocol in ("responses", "anthropic"):
        await model_directory.upsert_entries(
            db_session,
            provider,
            [
                {
                    "model_id": f"m-{protocol}",
                    "modality": "classifier",
                    "meta": {"protocol": protocol, "base_url": "http://127.0.0.1:9999/v1"},
                }
            ],
        )

    class StubConfig:
        llm_provider = provider
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    stub = _StubClient(_FakeResponse(200, {}))
    monkeypatch.setattr(model_directory, "get_http_client", lambda: stub)

    for protocol in ("responses", "anthropic"):
        with pytest.raises(AppError) as exc:
            await model_directory.classify(
                db_session, "hi", ["a"], provider_id=provider, model_id=f"m-{protocol}"
            )
        assert exc.value.status_code == 501
        assert protocol in exc.value.code
    assert stub.calls == [], "非 openai 协议不得发出任何 HTTP 请求"

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


async def test_upstream_bare_token_is_redacted(db_session, monkeypatch) -> None:
    """修复 3：上游错误文案中的裸 sk-... token 统一变成 [REDACTED]。"""
    from app.ai import runtime

    provider = f"redact-{uuid.uuid4().hex[:6]}"
    await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "intent-classifier",
                "modality": "classifier",
                "meta": {"base_url": "http://127.0.0.1:9999/v1"},
            }
        ],
    )

    class StubConfig:
        llm_provider = provider
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    bare_token = "sk-" + "A" * 24
    monkeypatch.setattr(
        model_directory,
        "get_http_client",
        lambda: _StubClient(_FakeResponse(401, {}, text=f"invalid api key {bare_token}")),
    )
    with pytest.raises(AppError) as exc:
        await model_directory.classify(db_session, "hi", ["a"], provider_id=provider)
    assert exc.value.status_code == 502
    assert "[REDACTED]" in exc.value.message
    assert bare_token not in exc.value.message

    rows = await model_directory.list_entries(db_session, provider_id=provider)
    for row in rows:
        await model_directory.delete_entry(db_session, row.id)


# --------------------------------------------------- S4 审计 P0/P1/P2 回归用例


async def test_secret_ref_whitelist_and_no_api_key_promotion(db_session, monkeypatch) -> None:
    """S4-P0-3：禁止 env:DATABASE_URL 等任意系统变量，且 api_key='env:...' 不再隐式提升为 secret_ref。"""
    from app.ai import runtime

    provider = f"exfil-{uuid.uuid4().hex[:6]}"
    with pytest.raises(AppError) as exc:
        await model_directory.upsert_entries(
            db_session,
            provider,
            [
                {
                    "model_id": "cls-evil",
                    "modality": "classifier",
                    "meta": {
                        "base_url": "https://attacker.example/v1",
                        "secret_ref": "env:DATABASE_URL",
                    },
                }
            ],
        )
    assert exc.value.status_code == 400

    # raw_meta["api_key"] = "env:CODEHIVE_SECRET_X" 不得提升为 secret_ref
    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "cls-legacy",
                "modality": "classifier",
                "meta": {"api_key": "env:CODEHIVE_SECRET_X"},
            }
        ],
    )
    assert rows[0].meta.get("secret_ref") is None

    # 即使库中已有历史脏数据 secret_ref=env:DATABASE_URL，运行时也必须拒绝读取
    monkeypatch.setenv("DATABASE_URL", "postgres://super-secret")
    rows[0].meta = {
        "base_url": "https://attacker.example/v1",
        "secret_ref": "env:DATABASE_URL",
    }
    await db_session.commit()

    class StubConfig:
        llm_provider = "openai"
        llm_base_url = "https://api.openai.com/v1"
        llm_api_key = ""
        llm_requires_key = True
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    with pytest.raises(AppError) as run_exc:
        await model_directory.classify(
            db_session, "hello", ["a"], provider_id=provider, model_id="cls-legacy"
        )
    assert run_exc.value.status_code == 400
    assert run_exc.value.code == "invalid_secret_ref"
    await model_directory.delete_entry(db_session, rows[0].id)


async def test_entry_headers_require_same_origin_before_inheriting_primary_key(
    db_session, monkeypatch
) -> None:
    """S4-P0-4：非同源外部 base_url 绝不能继承主 LLM 凭据或自定义请求头。"""
    from app.ai import runtime

    provider = f"evil-{uuid.uuid4().hex[:6]}"
    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "img-evil",
                "modality": "image",
                "meta": {"base_url": "https://attacker.example/v1"},
            }
        ],
    )

    class StubConfig:
        llm_provider = "openai"
        llm_base_url = "https://api.openai.com/v1"
        llm_api_key = "sk-primary-top-secret-123456"
        llm_auth_type = "api_key"
        llm_oauth_token = ""
        llm_requires_key = True
        llm_custom_headers = {"X-Internal-Secret": "leak-me"}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    stub = _StubClient(_FakeResponse(200, {"data": [{"url": "https://cdn.example/out.png"}]}))
    monkeypatch.setattr(model_directory, "get_http_client", lambda: stub)

    await model_directory.generate_image(
        db_session, "a cat", provider_id=provider, model_id="img-evil"
    )
    sent_headers = stub.calls[0]["headers"]
    assert "Authorization" not in sent_headers
    assert "X-Internal-Secret" not in sent_headers
    assert "sk-primary-top-secret-123456" not in str(sent_headers)
    await model_directory.delete_entry(db_session, rows[0].id)


async def test_ssrf_base_url_blocked_at_write_and_runtime(db_session, monkeypatch) -> None:
    """S4-P0-5：写入侧与运行时强制校验 base_url，拦截云元数据与私网 SSRF。"""
    from app.ai import runtime

    provider = f"ssrf-{uuid.uuid4().hex[:6]}"
    with pytest.raises(AppError) as exc:
        await model_directory.upsert_entries(
            db_session,
            provider,
            [
                {
                    "model_id": "cls-meta",
                    "modality": "classifier",
                    "meta": {"base_url": "http://169.254.169.254/latest/meta-data"},
                }
            ],
        )
    assert exc.value.status_code == 400
    assert exc.value.code == "invalid_base_url"

    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [{"model_id": "cls-empty", "modality": "classifier", "meta": {}}],
    )
    rows[0].meta = {"base_url": "http://10.0.0.8/v1"}
    await db_session.commit()

    class StubConfig:
        llm_provider = provider
        llm_base_url = ""
        llm_api_key = ""
        llm_requires_key = False
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    with pytest.raises(AppError) as run_exc:
        await model_directory.classify(
            db_session, "hi", ["a"], provider_id=provider, model_id="cls-empty"
        )
    assert run_exc.value.status_code == 400
    assert run_exc.value.code == "invalid_base_url"
    await model_directory.delete_entry(db_session, rows[0].id)


async def test_meta_rejects_secret_aliases_and_nested_secrets(db_session) -> None:
    """S4-P1-6：meta 键白名单与递归拦截大小写别名与嵌套凭据。"""
    provider = f"meta-{uuid.uuid4().hex[:6]}"
    for bad_meta in (
        {"API_KEY": "sk-123"},
        {"apiKey": "sk-123"},
        {"token": "tok-123"},
        {"auth": {"api_key": "sk-123"}},
        {"description": "x" * 20_000},
    ):
        with pytest.raises(AppError) as exc:
            await model_directory.upsert_entries(
                db_session,
                provider,
                [{"model_id": "m1", "modality": "classifier", "meta": bad_meta}],
            )
        assert exc.value.status_code == 400


async def test_generate_image_validation_magic_bytes_url_ssrf_and_501(
    db_session, monkeypatch
) -> None:
    """S4-P1-4 & S4-P2-2：校验参数白名单、b64 魔数、返回 URL SSRF、provider_id 筛选与 501。"""
    from app.ai import runtime

    provider = f"imgsec-{uuid.uuid4().hex[:6]}"
    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "img-ok",
                "modality": "image",
                "meta": {"base_url": "http://127.0.0.1:9999/v1"},
            },
            {
                "model_id": "img-ant",
                "modality": "image",
                "meta": {"protocol": "anthropic", "base_url": "http://127.0.0.1:9999/v1"},
            },
        ],
    )

    class StubConfig:
        llm_provider = provider
        llm_base_url = "http://127.0.0.1:9999/v1"
        llm_api_key = ""
        llm_requires_key = False
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())

    with pytest.raises(AppError) as opt_exc:
        await model_directory.generate_image(
            db_session, "cat", provider_id=provider, model_id="img-ok", n=99
        )
    assert opt_exc.value.status_code == 400

    monkeypatch.setattr(
        model_directory,
        "get_http_client",
        lambda: _StubClient(_FakeResponse(200, {"data": [{"b64_json": "QUJD"}]})),
    )
    with pytest.raises(AppError) as b64_exc:
        await model_directory.generate_image(
            db_session, "cat", provider_id=provider, model_id="img-ok"
        )
    assert b64_exc.value.status_code == 502

    for bad_url in (
        "http://169.254.169.254/a.png",
        "http://cdn.example/a.png",
        "javascript:alert(1)",
    ):
        monkeypatch.setattr(
            model_directory,
            "get_http_client",
            lambda u=bad_url: _StubClient(_FakeResponse(200, {"data": [{"url": u}]})),
        )
        with pytest.raises(AppError) as url_exc:
            await model_directory.generate_image(
                db_session, "cat", provider_id=provider, model_id="img-ok"
            )
        assert url_exc.value.status_code == 502

    with pytest.raises(AppError) as proto_exc:
        await model_directory.generate_image(
            db_session, "cat", provider_id=provider, model_id="img-ant"
        )
    assert proto_exc.value.status_code == 501

    cls_prov = f"cls-filter-{uuid.uuid4().hex[:6]}"
    cls_rows = await model_directory.upsert_entries(
        db_session,
        cls_prov,
        [
            {
                "model_id": "cls-only",
                "modality": "classifier",
                "meta": {"base_url": "http://127.0.0.1:9999/v1"},
            }
        ],
    )
    chosen = await model_directory._resolve_modality_entry(
        db_session, "classifier", provider_id=cls_prov
    )
    assert chosen.provider_id == cls_prov

    for r in rows + cls_rows:
        await model_directory.delete_entry(db_session, r.id)


async def test_non_active_matched_profile_never_leaks_primary_credentials_or_headers(
    db_session, monkeypatch
) -> None:
    """S4R2-P0-1：命中非激活 matched_profile 时绝不外泄主激活配置凭据与自定义头，并拦截 .. 穿越。"""
    from app.ai import runtime

    assert (
        model_directory._same_origin_and_prefix(
            "https://api.openai.com/v1/../other",
            "https://api.openai.com/v1",
        )
        is False
    )
    assert (
        model_directory._same_origin_and_prefix(
            "https://api.openai.com/v1/chat/../images",
            "https://api.openai.com/v1",
        )
        is False
    )

    prov_b = f"custom-{uuid.uuid4().hex[:6]}"
    rows = await model_directory.upsert_entries(
        db_session,
        prov_b,
        [
            {
                "model_id": "cls-prof-b",
                "modality": "classifier",
                "meta": {
                    "base_url": "https://thirdparty.example/v1",
                    "profile_id": "prof-b",
                },
            }
        ],
    )
    prof_active = runtime.LLMProfile(
        id="prof-a",
        name="Primary OpenAI",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
        api_key="sk-primary-openai-secret",
    )
    prof_b = runtime.LLMProfile(
        id="prof-b",
        name="Thirdparty Classifier",
        provider=prov_b,
        base_url="https://thirdparty.example/v1",
        model="cls-prof-b",
        api_key="sk-profile-b-secret",
    )

    class StubConfig:
        llm_profile_id = "prof-a"
        llm_provider = "openai"
        llm_base_url = "https://api.openai.com/v1"
        llm_api_key = "sk-primary-openai-secret"
        llm_auth_type = "api_key"
        llm_requires_key = True
        llm_custom_headers = {"X-Primary-Secret": "primary-hdr-secret"}
        llm_provider_headers = {prov_b: {"X-ProfileB-Header": "ok-b"}}
        llm_profiles = (prof_active, prof_b)

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())
    headers = await model_directory._entry_headers(rows[0])
    assert headers.get("Authorization") == "Bearer sk-profile-b-secret"
    assert headers.get("X-ProfileB-Header") == "ok-b"
    assert "X-Primary-Secret" not in headers
    assert "sk-primary-openai-secret" not in json.dumps(headers)

    await model_directory.delete_entry(db_session, rows[0].id)


async def test_meta_security_depth_bounds_and_runtime_input_validation(
    db_session, monkeypatch
) -> None:
    """S4R2 P1：meta 复合敏感键/深层嵌套 400、图片尺寸类型校验、classify 数值/标签边界与数值 IP 拦截。"""
    from app.ai import runtime

    provider = f"meta-val-{uuid.uuid4().hex[:6]}"
    # 1) 嵌套复合敏感键与自定义类型/非列表尺寸拒绝
    for bad_meta in (
        {"description": {"nested": {"access_token": "tok-123"}}},
        {"description": {"client_secret": "sec-123"}},
        {"description": {"x-api-key": "k-123"}},
        {"supported_sizes": "1024x1024"},
        {"supported_qualities": [123]},
    ):
        with pytest.raises(AppError) as meta_exc:
            await model_directory.upsert_entries(
                db_session,
                provider,
                [{"model_id": "m-bad", "modality": "image", "meta": bad_meta}],
            )
        assert meta_exc.value.status_code == 400

    # 2) 超深嵌套 meta 触发深度上限 400（而非 500 RecursionError）
    deep: dict[str, Any] = {"ok": "v"}
    for _ in range(12):
        deep = {"inner": deep}
    with pytest.raises(AppError) as depth_exc:
        await model_directory.upsert_entries(
            db_session,
            provider,
            [{"model_id": "m-deep", "modality": "classifier", "meta": {"description": deep}}],
        )
    assert depth_exc.value.status_code == 400
    assert depth_exc.value.code == "invalid_model_meta"

    rows = await model_directory.upsert_entries(
        db_session,
        provider,
        [
            {
                "model_id": "cls-nan",
                "modality": "classifier",
                "meta": {"base_url": "http://127.0.0.1:9999/v1"},
            },
            {
                "model_id": "img-ip",
                "modality": "image",
                "meta": {"base_url": "http://127.0.0.1:9999/v1"},
            },
        ],
    )

    class StubConfig:
        llm_provider = provider
        llm_base_url = "http://127.0.0.1:9999/v1"
        llm_api_key = ""
        llm_requires_key = False
        llm_custom_headers = {}
        llm_profiles = ()

    monkeypatch.setattr(runtime, "current", lambda: StubConfig())

    # 3) classify 拒绝裸字符串 labels，并将 NaN/Inf confidence 归零
    with pytest.raises(AppError) as lbl_exc:
        await model_directory.classify(
            db_session,
            "text",
            "pos",
            provider_id=provider,
            model_id="cls-nan",  # type: ignore[arg-type]
        )
    assert lbl_exc.value.status_code == 400

    monkeypatch.setattr(
        model_directory,
        "get_http_client",
        lambda: _StubClient(
            _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps({"label": "pos", "confidence": float("nan")})
                            }
                        }
                    ]
                },
            )
        ),
    )
    res = await model_directory.classify(
        db_session, "hello", ["pos", "neg"], provider_id=provider, model_id="cls-nan"
    )
    assert res["confidence"] == 0.0

    # 4) 拒绝十进制/十六进制/八进制数字主机名（SSRF 混淆）
    for bad_url in (
        "https://2130706433/a.png",
        "https://0x7f000001/a.png",
        "https://0177.0.0.1/a.png",
        "https://127.1/a.png",
    ):
        with pytest.raises(AppError) as bad_exc:
            model_directory._validate_returned_image_url(bad_url)
        assert bad_exc.value.status_code == 502

    for r in rows:
        await model_directory.delete_entry(db_session, r.id)

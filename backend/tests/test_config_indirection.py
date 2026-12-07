"""配置值间接引用（#32）与设置 Schema / 诊断契约测试。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.core.config import (
    CONFIG_COMMANDS_ENABLE_ENV,
    resolve_config_data,
    resolve_config_value,
)
from app.main import app
from app.models.ai_settings import SINGLETON_ID, AISettings
from app.schemas.ai import AIConfigUpdate, LLMConfigIn
from app.services import ai_settings_service

_ROW_FIELDS = (
    "llm_provider",
    "llm_base_url",
    "llm_model",
    "llm_protocol",
    "llm_auth_type",
    "llm_api_key",
    "llm_role_models",
    "llm_profiles",
    "llm_temperature",
    "llm_max_tokens",
    "embedding_provider",
    "embedding_base_url",
    "embedding_model",
    "embedding_api_key",
    "embedding_dim",
    "web_fetch_url",
    "web_fetch_api_key",
)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _error_paths(response: httpx.Response) -> set[str]:
    return {item["path"] for item in response.json()["detail"]["errors"]}


def _python_command(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


@pytest_asyncio.fixture(loop_scope="session")
async def isolated_ai_row(db_session):
    """快照并还原 ai_settings 单例行，避免测试污染共享数据库。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    snapshot = {field: getattr(row, field) for field in _ROW_FIELDS} if row is not None else None
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "qwen"
    row.llm_base_url = "https://example.test/v1"
    row.llm_model = "s4b-model"
    row.llm_protocol = "openai"
    row.llm_auth_type = "api_key"
    row.llm_api_key = "sk-initial-literal"
    row.llm_role_models = ""
    row.llm_profiles = ""
    row.web_fetch_url = "https://example.test/v1/tools/fetch"
    row.web_fetch_api_key = ""
    await db_session.commit()
    await db_session.refresh(row)
    try:
        yield row
    finally:
        row = await db_session.get(AISettings, SINGLETON_ID)
        if row is not None:
            if snapshot is None:
                await db_session.delete(row)
            else:
                for field, value in snapshot.items():
                    setattr(row, field, value)
            await db_session.commit()
            if snapshot is not None:
                # commit 会过期 ORM 属性；load_into_runtime 同步读取 updated_at，
                # 必须先显式刷新，避免 MissingGreenlet。
                await db_session.refresh(row)
        await ai_settings_service.load_into_runtime(db_session)


# ------------------------------------------------------------------ 解析器


def test_resolve_plain_braced_and_default() -> None:
    environ = {"S4B_HOST": "api.example.com", "S4B_PORT": "8443"}
    result = resolve_config_value(
        "https://$S4B_HOST:${S4B_PORT}/v1", environ=environ, allow_commands=False
    )
    assert result.value == "https://api.example.com:8443/v1"
    assert result.issues == ()
    defaulted = resolve_config_value(
        "${S4B_MISSING:-https://fallback.example/v1}", environ=environ, allow_commands=False
    )
    assert defaulted.value == "https://fallback.example/v1"
    assert defaulted.issues == ()


def test_default_used_for_undefined_and_empty_but_not_non_empty() -> None:
    # 未定义 → 默认值。
    undefined = resolve_config_value("${S4B_VAR:-fallback}", environ={}, allow_commands=False)
    assert undefined.value == "fallback"
    assert undefined.issues == ()
    # 已定义但为空串 → 默认值（复审修复点）。
    empty = resolve_config_value(
        "${S4B_VAR:-fallback}", environ={"S4B_VAR": ""}, allow_commands=False
    )
    assert empty.value == "fallback"
    assert empty.issues == ()
    # 已定义且非空 → 环境值。
    filled = resolve_config_value(
        "${S4B_VAR:-fallback}", environ={"S4B_VAR": "real"}, allow_commands=False
    )
    assert filled.value == "real"
    assert filled.issues == ()
    # 已定义为空串且无默认值 → 空串（已定义，不算未解析）。
    no_default = resolve_config_value("${S4B_VAR}", environ={"S4B_VAR": ""}, allow_commands=False)
    assert no_default.value == ""
    assert no_default.issues == ()


def test_unresolved_variable_keeps_literal_and_reports() -> None:
    result = resolve_config_value(
        "https://$S4B_UNDEFINED/v1", field="llm.base_url", environ={}, allow_commands=False
    )
    assert result.value == "https://$S4B_UNDEFINED/v1"
    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue.field == "llm.base_url"
    assert issue.expression == "$S4B_UNDEFINED"
    assert issue.reason == "unresolved"


def test_nested_structures_resolved_recursively() -> None:
    payload = {
        "headers": {"Authorization": "Bearer ${S4B_TOKEN}"},
        "profiles": [
            {"base_url": "https://${S4B_HOST}/v1", "api_key": "$S4B_MISSING", "models": ["m1"]}
        ],
        "count": 3,
    }
    result = resolve_config_data(
        payload,
        field="llm",
        environ={"S4B_TOKEN": "tkn", "S4B_HOST": "h.test"},
        allow_commands=False,
    )
    assert result.value["headers"]["Authorization"] == "Bearer tkn"
    assert result.value["profiles"][0]["base_url"] == "https://h.test/v1"
    assert result.value["profiles"][0]["api_key"] == "$S4B_MISSING"
    assert result.value["count"] == 3
    assert {(i.field, i.expression, i.reason) for i in result.issues} == {
        ("llm.profiles[0].api_key", "$S4B_MISSING", "unresolved")
    }


def test_command_disabled_never_executes(tmp_path: Path) -> None:
    probe = tmp_path / "disabled-probe.txt"
    command = "!" + _python_command(f"from pathlib import Path; Path(r'{probe}').write_text('ran')")
    result = resolve_config_value(command, field="web_fetch.api_key", environ={})
    assert result.value == command
    assert result.issues[0].reason == "commands_disabled"
    assert not probe.exists()


def test_command_enabled_executes_and_trims(tmp_path: Path) -> None:
    command = "!" + _python_command("print('  resolved-by-command  ')")
    result = resolve_config_value(command, environ={CONFIG_COMMANDS_ENABLE_ENV: "true"})
    assert result.value == "resolved-by-command"
    assert result.issues == ()


def test_command_expression_masked_in_diagnostics() -> None:
    literal_secret = "s4b-" + "command-" + "literal-secret"
    command = "!echo " + literal_secret
    result = resolve_config_value(command, field="llm.api_key", environ={})
    assert result.value == command
    assert result.issues[0].reason == "commands_disabled"
    # 诊断只保留类别标记，不回显命令原文。
    assert result.issues[0].expression == "!command"
    assert literal_secret not in repr(result.issues)


def test_command_failure_does_not_leak_output(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "s4b-" + "command-" + "output-secret"
    monkeypatch.setenv("S4B_CMD_SECRET", secret)
    command = "!" + _python_command(
        "import os; print(os.environ['S4B_CMD_SECRET']); raise SystemExit(3)"
    )
    result = resolve_config_value(
        command, field="web_fetch.api_key", environ={CONFIG_COMMANDS_ENABLE_ENV: "true"}
    )
    assert result.value == command
    assert result.issues[0].reason == "command_failed"
    # 命令输出不得进入返回值、诊断或异常信息。
    assert secret not in result.value
    assert secret not in repr(result.issues)


def test_command_timeout_is_terminated(tmp_path: Path) -> None:
    probe = tmp_path / "timeout-probe.txt"
    command = "!" + _python_command(
        f"import time; from pathlib import Path; time.sleep(2.3); "
        f"Path(r'{probe}').write_text('late')"
    )
    started = time.monotonic()
    result = resolve_config_value(
        command, field="web_fetch.api_key", environ={CONFIG_COMMANDS_ENABLE_ENV: "true"}
    )
    elapsed = time.monotonic() - started
    assert result.value == command
    assert result.issues[0].reason == "command_timeout"
    # 命令内部 2.3s 后才写探针；超时 2s 终止后，等到 2.9s 仍不应出现。
    remaining = 2.9 - (time.monotonic() - started)
    if remaining > 0:
        time.sleep(remaining)
    assert not probe.exists(), f"超时命令未被终止（耗时 {elapsed:.2f}s）"


# ------------------------------------------------------- 运行时组装与 API


@pytest.mark.asyncio(loop_scope="session")
async def test_runtime_resolution_without_db_writeback(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolved_secret = "s4b-" + "resolved-" + "secret-efgh"
    monkeypatch.setenv("S4B_TEST_KEY", resolved_secret)
    config = await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key="$S4B_TEST_KEY",
            )
        ),
    )
    # 运行时配置已解析。
    assert config.llm_api_key == resolved_secret

    # 数据库仍保留原始字面量，未回写解析后的密钥。
    await db_session.refresh(isolated_ai_row)
    assert isolated_ai_row.llm_api_key == "$S4B_TEST_KEY"
    assert "$S4B_TEST_KEY" in isolated_ai_row.llm_profiles
    assert resolved_secret not in isolated_ai_row.llm_profiles

    # GET /api/ai/config 不泄露明文密钥。
    async with _client() as client:
        response = await client.get("/api/ai/config")
    assert response.status_code == 200
    assert resolved_secret not in response.text
    body = response.json()
    assert body["llm"]["api_key_set"] is True
    assert body["llm"]["api_key_hint"] == "••••efgh"


@pytest.mark.asyncio(loop_scope="session")
async def test_settings_schema_endpoint(
    isolated_ai_row,
) -> None:
    async with _client() as client:
        response = await client.get("/api/ai/settings/schema")
    assert response.status_code == 200
    schema = response.json()
    assert schema["title"] == "AIConfigUpdate"
    assert "llm" in schema["properties"]
    assert "LLMConfigIn" in schema.get("$defs", {})
    assert "auth_type" in schema["$defs"]["LLMConfigIn"]["properties"]


@pytest.mark.asyncio(loop_scope="session")
async def test_invalid_settings_return_structured_422(
    isolated_ai_row,
) -> None:
    async with _client() as client:
        bad_auth = await client.put(
            "/api/ai/config", json={"llm": {"provider": "qwen", "auth_type": "bogus"}}
        )
        bad_temp = await client.put(
            "/api/ai/config", json={"llm": {"provider": "qwen", "temperature": "hot"}}
        )
        bad_json = await client.put(
            "/api/ai/config",
            content="{not-json",
            headers={"content-type": "application/json"},
        )
    assert bad_auth.status_code == 422
    errors = bad_auth.json()["detail"]["errors"]
    assert errors[0]["path"] == "llm.auth_type"
    assert errors[0]["message"]
    assert bad_temp.status_code == 422
    assert bad_temp.json()["detail"]["errors"][0]["path"] == "llm.temperature"
    assert bad_json.status_code == 422
    assert bad_json.json()["detail"]["errors"][0]["path"] == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_all_settings_endpoints_return_structured_422(
    isolated_ai_row,
) -> None:
    async with _client() as client:
        responses = {
            "switch": await client.post("/api/ai/switch", json={}),
            "picker": await client.post("/api/ai/picker-visibility", json={}),
            "test": await client.post("/api/ai/test", json={"target": "bogus"}),
            "models_put": await client.put("/api/ai/models", json={}),
            "models_fetch": await client.post("/api/ai/models/fetch", json={}),
        }
    expected = {
        "switch": {"provider", "model"},
        "picker": {"profile_id"},
        "test": {"target"},
        "models_put": {"provider_id", "items"},
        "models_fetch": {"provider_id"},
    }
    for name, response in responses.items():
        assert response.status_code == 422, name
        detail = response.json()["detail"]
        assert isinstance(detail, dict) and "errors" in detail, name
        assert expected[name] <= _error_paths(response), name
        assert all(item["message"] for item in detail["errors"]), name


@pytest.mark.asyncio(loop_scope="session")
async def test_diagnostics_reports_unresolved_without_secrets(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("S4B_MISSING_KEY", raising=False)
    monkeypatch.delenv(CONFIG_COMMANDS_ENABLE_ENV, raising=False)
    await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key="$S4B_MISSING_KEY",
            )
        ),
    )
    async with _client() as client:
        response = await client.get("/api/ai/settings/diagnostics")
    assert response.status_code == 200
    body = response.json()
    assert body["commands_enabled"] is False
    assert {"field": "llm.api_key", "expression": "$S4B_MISSING_KEY", "reason": "unresolved"} in (
        body["unresolved"]
    )
    assert "S4B_MISSING_KEY" in response.text
    # 诊断只含表达式，不含解析值；此处没有解析值，额外确认无多余字段泄漏。
    assert all(set(item) == {"field", "expression", "reason"} for item in body["unresolved"])


@pytest.mark.asyncio(loop_scope="session")
async def test_diagnostics_marks_disabled_command(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CONFIG_COMMANDS_ENABLE_ENV, "false")
    literal_secret = "s4b-" + "diagnostics-" + "command-secret"
    await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key=f"!echo {literal_secret}",
            )
        ),
    )
    async with _client() as client:
        response = await client.get("/api/ai/settings/diagnostics")
    body = response.json()
    assert body["commands_enabled"] is False
    assert {
        "field": "llm.api_key",
        "expression": "!command",
        "reason": "commands_disabled",
    } in body["unresolved"]
    # 诊断不得回显命令原文，也不得出现任何密钥字面量。
    assert literal_secret not in response.text
    assert "echo" not in response.text

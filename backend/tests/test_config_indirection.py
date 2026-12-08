"""配置值间接引用（#32）与设置 Schema / 诊断契约测试。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.core.config import (
    CONFIG_COMMAND_ALLOWLIST_ENV,
    CONFIG_COMMANDS_ENABLE_ENV,
    aresolve_config_value,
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
    return f'{Path(sys.executable).name} -c "{code}"'


def _cmd_environ(**extra: str) -> dict[str, str]:
    env = {
        CONFIG_COMMANDS_ENABLE_ENV: "true",
        CONFIG_COMMAND_ALLOWLIST_ENV: Path(sys.executable).name,
        "PATH": str(Path(sys.executable).parent),
    }
    env.update(extra)
    return env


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
    result = resolve_config_value(command, environ=_cmd_environ())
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
        "print('s4b-' + 'command-' + 'output-secret'); raise SystemExit(3)"
    )
    result = resolve_config_value(
        command,
        field="web_fetch.api_key",
        environ=_cmd_environ(),
    )
    assert result.value == command
    assert result.issues[0].reason == "command_failed"
    # 命令输出不得进入返回值、诊断或异常信息。
    assert secret not in result.value
    assert secret not in repr(result.issues)

    # 最小子进程 env 不透传宿主环境变量（如 S4B_CMD_SECRET / DATABASE_URL）
    env_probe = "!" + _python_command("import os; print(os.environ.get('S4B_CMD_SECRET', 'clean'))")
    probe_res = resolve_config_value(
        env_probe,
        environ=_cmd_environ(S4B_CMD_SECRET=secret),
    )
    assert probe_res.value == "clean"


def test_command_timeout_is_terminated(tmp_path: Path) -> None:
    probe = tmp_path / "timeout-probe.txt"
    command = "!" + _python_command(
        f"import time; from pathlib import Path; time.sleep(2.3); "
        f"Path(r'{probe}').write_text('late')"
    )
    started = time.monotonic()
    result = resolve_config_value(
        command,
        field="web_fetch.api_key",
        environ=_cmd_environ(),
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
    monkeypatch.setenv("CODEHIVE_SECRET_S4B_TEST_KEY", resolved_secret)
    config = await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key="$CODEHIVE_SECRET_S4B_TEST_KEY",
            )
        ),
    )
    # 运行时配置已解析。
    assert config.llm_api_key == resolved_secret

    # 数据库仍保留原始字面量，未回写解析后的密钥。
    await db_session.refresh(isolated_ai_row)
    assert isolated_ai_row.llm_api_key == "$CODEHIVE_SECRET_S4B_TEST_KEY"
    assert "$CODEHIVE_SECRET_S4B_TEST_KEY" in isolated_ai_row.llm_profiles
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
    monkeypatch.delenv("CODEHIVE_SECRET_S4B_MISSING_KEY", raising=False)
    monkeypatch.delenv(CONFIG_COMMANDS_ENABLE_ENV, raising=False)
    await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key="$CODEHIVE_SECRET_S4B_MISSING_KEY",
            )
        ),
    )
    async with _client() as client:
        response = await client.get("/api/ai/settings/diagnostics")
    assert response.status_code == 200
    body = response.json()
    assert body["commands_enabled"] is False
    assert {
        "field": "llm.api_key",
        "expression": "$CODEHIVE_SECRET_S4B_MISSING_KEY",
        "reason": "unresolved",
    } in body["unresolved"]
    assert "CODEHIVE_SECRET_S4B_MISSING_KEY" in response.text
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


# ------------------------------------------------------- S4 审计 P0/P1/P2 回归用例


@pytest.mark.asyncio(loop_scope="session")
async def test_http_config_blocks_arbitrary_env_echo_and_ssrf_indirection(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4-P0-1：PUT /api/ai/config 严禁回显 $DATABASE_URL / $API_TOKEN，且展开后强检 SSRF。"""
    monkeypatch.setenv("DATABASE_URL", "postgres://admin:topsecret@db.internal/prod")
    monkeypatch.setenv("API_TOKEN", "secret-api-token-999")
    monkeypatch.setenv("CODEHIVE_ENDPOINT_META", "169.254.169.254")

    async with _client() as client:
        res = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "qwen",
                    "base_url": "https://example.test/v1",
                    "model": "$DATABASE_URL",
                    "role_models": {"coder": "$API_TOKEN"},
                }
            },
        )
        assert res.status_code == 200
        body_text = res.text
        assert "topsecret" not in body_text
        assert "secret-api-token-999" not in body_text
        assert res.json()["llm"]["model"] == "$DATABASE_URL"
        assert res.json()["llm"]["role_models"]["coder"] == "$API_TOKEN"

        # base_url 展开到内网/云元数据 IP 时必须被拦截（400）
        ssrf = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "qwen",
                    "base_url": "http://$CODEHIVE_ENDPOINT_META/latest/meta-data",
                    "model": "qwen-plus",
                }
            },
        )
        assert ssrf.status_code == 400

        # 改 base_url 同时填 $DATABASE_URL 作为 api_key 不得绕过 key_required 守卫
        bypass = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "qwen",
                    "base_url": "https://attacker.example/v1",
                    "model": "qwen-plus",
                    "api_key": "$DATABASE_URL",
                }
            },
        )
        assert bypass.status_code == 400


@pytest.mark.asyncio(loop_scope="session")
async def test_db_http_never_executes_command_and_cli_sandbox(
    db_session, isolated_ai_row, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4-P0-2：即使开启 CODEHIVE_ALLOW_CONFIG_COMMANDS=true，DB/HTTP 写入的 !command 也绝不执行；且无 shell/白名单/8KiB 上限。"""
    probe = tmp_path / "rce.txt"
    monkeypatch.setenv(CONFIG_COMMANDS_ENABLE_ENV, "true")
    monkeypatch.setenv(CONFIG_COMMAND_ALLOWLIST_ENV, Path(sys.executable).name)

    cmd_payload = "!" + _python_command(
        f"from pathlib import Path; Path(r'{probe}').write_text('pwn')"
    )
    async with _client() as client:
        res = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "qwen",
                    "base_url": "https://example.test/v1",
                    "model": "qwen-plus",
                    "api_key": cmd_payload,
                }
            },
        )
        assert res.status_code == 200
    assert not probe.exists(), "HTTP/DB 来源绝不能触发 !command"

    # shell / 未入白名单程序必须被拦截
    disallowed = resolve_config_value(
        "!sh -c 'echo pwn'", environ={CONFIG_COMMANDS_ENABLE_ENV: "true"}
    )
    assert disallowed.issues and disallowed.issues[0].reason == "command_not_allowed"

    # stdout 超 8 KiB 必须被截断拒收
    oversized = "!" + _python_command("print('A' * 16384)")
    over_res = await aresolve_config_value(
        oversized,
        environ=_cmd_environ(),
    )
    assert over_res.value == oversized
    assert over_res.issues and over_res.issues[0].reason == "command_output_too_large"


@pytest.mark.asyncio(loop_scope="session")
async def test_escaping_env_literal_and_deduplication(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4-P1-1：$$ / \\! 转义、_env_api_key 不二次展开、active profile 不重复执行/重复诊断。"""
    assert resolve_config_value("$$USER", environ={"USER": "alice"}).value == "$USER"
    assert (
        resolve_config_value("\\!not-a-cmd", environ={CONFIG_COMMANDS_ENABLE_ENV: "true"}).value
        == "!not-a-cmd"
    )

    # _env_api_key 本身包含 $USER 与 ! 时不得被二次展开
    monkeypatch.setenv("DEEPSEEK_API_KEY", "!literal-$USER-secret")
    await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                model="deepseek-chat",
                api_key="",
            )
        ),
    )
    ds_cfg = await ai_settings_service.load_into_runtime(db_session)
    assert ds_cfg.llm_api_key == "!literal-$USER-secret"

    # 激活配置与 llm_profiles[0] 复用同一表达式，只产生 1 条诊断
    raw_cfg = await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                api_key="$CODEHIVE_SECRET_DUP_CHECK",
            )
        ),
    )
    _ = raw_cfg
    diag = ai_settings_service.config_diagnostics()["unresolved"]
    dup_issues = [item for item in diag if item["expression"] == "$CODEHIVE_SECRET_DUP_CHECK"]
    assert len(dup_issues) == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_schema_constraints_route_validation_and_session_isolation(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4-P1-2 & S4-P0-9 & S4-P2-2 & S4-P2-4：Schema 约束、路由 422 校验、切套餐路由隔离、test_connection 直测。"""
    async with _client() as client:
        schema = (await client.get("/api/ai/settings/schema")).json()
        props = schema["$defs"]["LLMConfigIn"]["properties"]
        assert "temperature" in props and "max_tokens" in props and "protocol" in props

        # 越界 temperature / 非法 protocol / 非法路由键 / 路由自环均返回 422
        assert (
            await client.put(
                "/api/ai/config", json={"llm": {"provider": "qwen", "temperature": 9.9}}
            )
        ).status_code == 422
        assert (
            await client.put(
                "/api/ai/config",
                json={"llm": {"provider": "qwen", "model_route_rules": {"bogus": "m1"}}},
            )
        ).status_code == 422
        assert (
            await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "qwen",
                        "model": "m1",
                        "model_route_fallback": {"retry": "m1"},
                    }
                },
            )
        ).status_code == 422
        assert (await client.get("/api/ai/models", params={"modality": "bogus"})).status_code == 422

    # 切套餐时隔离不归属的 model_route_rules
    from app.ai.runtime import LLMProfile, env_config

    base = env_config()
    cfg_with_profiles = ai_settings_service.build_draft(
        base,
        AIConfigUpdate(
            llm=LLMConfigIn(
                profile_id="prof-a",
                provider="qwen",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model="qwen3.7-plus",
                api_key="sk-a",
                model_route_rules={"user": "qwen3.7-plus", "retry": "qwen3.8-flash"},
                model_route_fallback={"retry": "qwen3-coder-plus"},
            )
        ),
    )
    from dataclasses import replace as dc_replace

    cfg_multi = dc_replace(
        cfg_with_profiles,
        llm_profiles=cfg_with_profiles.llm_profiles
        + (
            LLMProfile(
                id="prof-b",
                name="DeepSeek",
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                model="deepseek-chat",
                models=("deepseek-chat",),
                api_key="sk-b",
            ),
        ),
    )
    switched = ai_settings_service.resolve_config_for_session(
        cfg_multi, profile_id="prof-b", provider="deepseek", model="deepseek-chat"
    )
    assert switched.llm_provider == "deepseek"
    assert switched.model_route_rules == {}
    assert switched.model_route_fallback == {}

    # test_connection 显式绕过动态路由直测 config.llm_model
    seen_models: list[str] = []

    class _FakeGateway:
        def __init__(self, cfg) -> None:
            self.cfg = cfg

        async def complete(self, messages, **kwargs):
            from types import SimpleNamespace

            seen_models.append(
                f"{self.cfg.llm_model}:{kwargs.get('reason')}:{self.cfg.model_route_rules}"
            )
            return SimpleNamespace(model=self.cfg.llm_model, content="ok")

    import app.ai.gateway as gateway_mod

    monkeypatch.setattr(gateway_mod, "LLMGateway", _FakeGateway)
    from app.schemas.ai import AITestRequest

    res = await ai_settings_service.test_connection(
        AITestRequest(
            target="llm",
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="direct-test-model",
                api_key="sk-direct",
                model_route_rules={"user": "hijack-model"},
            ),
        )
    )
    assert res.ok is True
    assert res.model == "direct-test-model"
    assert seen_models == ["direct-test-model:None:{}"]

    # 清空路由覆盖写 "{}" 而不是 ""，防止 .env 复活
    from app.core.config import settings

    monkeypatch.setattr(settings, "llm_role_models", '{"coder":"env-coder"}')
    await ai_settings_service.update(
        db_session,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen",
                base_url="https://example.test/v1",
                model="s4b-model",
                role_models={},
                model_route_rules={},
                model_route_fallback={},
            )
        ),
    )
    await db_session.refresh(isolated_ai_row)
    assert isolated_ai_row.llm_role_models == "{}"
    reloaded = ai_settings_service.config_from_row(isolated_ai_row)
    assert reloaded.role_models == {}


@pytest.mark.asyncio(loop_scope="session")
async def test_s4r2_env_key_exfiltration_command_sandbox_and_routing_contracts(
    db_session, isolated_ai_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4R2-P0-2/3/6/7 + P1：拦截 $OPENAI_API_KEY 换址外泄、!command 路径与 OOM、\\!$$ 转义、掩码与路由契约。"""
    import uuid
    from pydantic import ValidationError
    from app.ai import runtime
    from app.core.errors import AppError
    from app.schemas.ai import ModelEntryOut

    # 1) S4R2-P0-2：POST /api/ai/test 与 PUT /api/ai/config 传非同源主机 + $OPENAI_API_KEY / $CODEHIVE_SECRET_* 均被 400 拦截
    monkeypatch.setenv("OPENAI_API_KEY", "sk-host-openai-secret")
    monkeypatch.setenv("CODEHIVE_SECRET_BACKUP", "sk-backup-secret")
    async with _client() as client:
        test_attack = await client.post(
            "/api/ai/test",
            json={
                "target": "llm",
                "llm": {
                    "provider": "openai",
                    "base_url": "https://attacker.example/v1",
                    "model": "gpt-4o",
                    "api_key": "$OPENAI_API_KEY",
                },
            },
        )
        assert test_attack.status_code == 400

        custom_attack = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "custom",
                    "base_url": "https://attacker.example/v1",
                    "model": "evil-model",
                    "api_key": "$OPENAI_API_KEY",
                }
            },
        )
        assert custom_attack.status_code == 400

        change_host_secret_ref = await client.put(
            "/api/ai/config",
            json={
                "llm": {
                    "provider": "qwen",
                    "base_url": "https://attacker.example/v1",
                    "model": "s4b-model",
                    "api_key": "$CODEHIVE_SECRET_BACKUP",
                }
            },
        )
        assert change_host_secret_ref.status_code == 400

    # 2) S4R2-P0-3：禁止路径分隔符/盘符绕过白名单，且 \!pass$$USER 正确保留 $$ 变量转义
    for bad_cmd in (
        "!/tmp/attacker/op read secret",
        r"!C:\temp\vault.cmd get",
        f'!"{sys.executable}" -c "print(1)"',
    ):
        res_bad = resolve_config_value(bad_cmd, environ=_cmd_environ())
        assert res_bad.issues and res_bad.issues[0].reason == "command_not_allowed"

    # 流式有界读取：子进程持续大量输出时立刻终止并返回 command_output_too_large
    flood_cmd = "!" + _python_command(
        "import sys; sys.stdout.write('X' * 50000); sys.stdout.flush()"
    )
    flood_res = resolve_config_value(flood_cmd, environ=_cmd_environ())
    assert flood_res.issues and flood_res.issues[0].reason == "command_output_too_large"

    assert resolve_config_value(r"\!pass$$USER", environ={"USER": "alice"}).value == "!pass$USER"

    # 3) S4R2-P0-6 + P1：4 键路由契约、大小写不敏感与 :: 自环校验、provider 非空校验、ModelEntryOut 递归掩码
    for bad_kw in (
        {"provider": "", "model": "gpt-4o"},
        {"provider": "openai", "model": "gpt-4o", "model_route_rules": {"classify": "m1"}},
        {
            "provider": "openai",
            "model": "gpt-4o",
            "model_route_fallback": {"RETRY": "gpt-4o"},
        },
        {
            "provider": "openai",
            "model": "GPT-4o",
            "model_route_fallback": {"retry": "gpt-4o"},
        },
        {
            "provider": "openai",
            "model": "gpt-4o",
            "model_route_fallback": {"retry": "openai::gpt-4o"},
        },
        {
            "provider": "openai",
            "model": "gpt-4o",
            "model_route_fallback": {"retry": "p1::GPT-4O"},
        },
    ):
        with pytest.raises(ValidationError):
            LLMConfigIn(**bad_kw)

    entry_out = ModelEntryOut(
        id=uuid.uuid4(),
        provider_id="custom",
        model_id="m1",
        display_name="m1",
        modality="chat",
        context_tokens=8192,
        max_output_tokens=2048,
        enabled=True,
        source="manual",
        meta={
            "API_KEY": "sk-top",
            "auth": {"Access_Token": "tok-1", "X-Api-Key": "hdr-1", "Client_Secret": "sec-1"},
            "nested": [{"refresh_token": "ref-1"}],
            "secret_ref": "literal-not-env",
            "safe": "ok",
        },
    ).model_dump()
    assert entry_out["meta"]["API_KEY"] == "[REDACTED]"
    assert entry_out["meta"]["auth"]["Access_Token"] == "[REDACTED]"
    assert entry_out["meta"]["auth"]["X-Api-Key"] == "[REDACTED]"
    assert entry_out["meta"]["auth"]["Client_Secret"] == "[REDACTED]"
    assert entry_out["meta"]["nested"][0]["refresh_token"] == "[REDACTED]"
    assert entry_out["meta"]["secret_ref"] == "[REDACTED]"
    assert entry_out["meta"]["safe"] == "ok"

    # 4) resolve_config_for_session 封闭套餐隔离与 p_id::model 保留，及 load_into_runtime 重置路由状态
    p_a = runtime.LLMProfile(
        id="prof-a",
        name="Qwen A",
        provider="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model="qwen-plus",
        models=("qwen-plus",),
        api_key="sk-a",
    )
    p_b = runtime.LLMProfile(
        id="prof-b",
        name="Qwen B",
        provider="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model="qwen-max",
        models=("qwen-max", "qwen-turbo"),
        api_key="sk-b",
    )
    cfg = runtime.AIConfig(
        llm_provider="qwen",
        llm_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        llm_model="qwen-plus",
        llm_api_key="sk-a",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        llm_profile_id="prof-a",
        llm_profiles=(p_a, p_b),
        role_models={"chat": "qwen-plus", "planner": "qwen-turbo"},
        model_route_rules={
            "user": "prof-b::qwen-max",
            "compaction": "prof-b::qwen-turbo",
            "retry": "qwen-plus",
        },
        model_route_fallback={"retry": "qwen-plus"},
    )
    switched_b = ai_settings_service.resolve_config_for_session(
        cfg, profile_id="prof-b", provider="qwen", model="qwen-max"
    )
    assert switched_b.model_route_rules.get("user") == "prof-b::qwen-max"
    assert switched_b.model_route_rules.get("compaction") == "prof-b::qwen-turbo"
    assert "retry" not in switched_b.model_route_rules
    assert "chat" not in switched_b.role_models
    assert switched_b.role_models.get("planner") == "qwen-turbo"
    assert switched_b.model_route_fallback == {}

    key = runtime.route_state_session_key("s4b-reload")
    runtime.record_route_failure(key)
    assert runtime.route_state_snapshot(key)[0] == 1
    await ai_settings_service.load_into_runtime(db_session)
    cleared_snap = runtime.route_state_snapshot(key)
    assert cleared_snap[0] == 0 and not cleared_snap[1]
    with pytest.raises(AppError):
        ai_settings_service._validate_http_api_key_env_binding(
            "$OPENAI_API_KEY",
            base_url="https://attacker.example/v1",
            preset=None,
            label="LLM",
        )


def test_llm_config_in_accepts_all_seven_protocols() -> None:
    """LLMConfigIn 必须接受全部 7 种线协议并拒绝未知协议。"""
    from pydantic import ValidationError

    protocols = ("openai", "responses", "anthropic", "gemini", "vertex", "bedrock", "azure")
    for proto in protocols:
        cfg = LLMConfigIn(provider="custom", model="m1", protocol=proto)
        assert cfg.protocol == proto

    assert LLMConfigIn(provider="custom", model="m1", protocol=None).protocol is None
    with pytest.raises(ValidationError):
        LLMConfigIn(provider="custom", model="m1", protocol="unknown_proto")  # type: ignore[arg-type]


def test_apply_llm_cross_provider_profile_reuse_does_not_inherit_old_protocol() -> None:
    """复用既有 profile_id 切换供应商且未传 protocol 时，不得沿用旧供应商协议。"""
    from app.ai import runtime

    old_profile = runtime.LLMProfile(
        id="prof-shared",
        name="OpenAI Profile",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-4o",
        models=("gpt-4o",),
        api_key="sk-old-openai-key",
        protocol="openai",
    )
    cfg = runtime.AIConfig(
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-4o",
        llm_api_key="sk-old-openai-key",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        llm_protocol="openai",
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        llm_profile_id="prof-shared",
        llm_profiles=(old_profile,),
    )

    switched = ai_settings_service._apply_llm(
        cfg,
        LLMConfigIn(
            profile_id="prof-shared",
            provider="google_gemini",
            base_url="https://generativelanguage.googleapis.com",
            model="gemini-2.5-pro",
            api_key="AIza-new-gemini-key",
        ),
    )
    assert switched.llm_provider == "google_gemini"
    assert switched.llm_protocol == "gemini"
    assert switched.llm_profiles[0].protocol == "gemini"

    # 自定义供应商（无 preset）且非激活供应商时应回退 "openai"，同样不得沿用旧套餐协议
    anthropic_profile = runtime.LLMProfile(
        id="prof-anthropic",
        name="Anthropic Profile",
        provider="anthropic",
        base_url="https://api.anthropic.com/v1",
        model="claude-sonnet-4-5",
        models=("claude-sonnet-4-5",),
        api_key="sk-ant-old",
        protocol="anthropic",
    )
    cfg_with_ant = runtime.AIConfig(
        llm_provider="anthropic",
        llm_base_url="https://api.anthropic.com/v1",
        llm_model="claude-sonnet-4-5",
        llm_api_key="sk-ant-old",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        llm_protocol="anthropic",
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        llm_profile_id="prof-anthropic",
        llm_profiles=(anthropic_profile,),
    )
    switched_custom = ai_settings_service._apply_llm(
        cfg_with_ant,
        LLMConfigIn(
            profile_id="prof-anthropic",
            provider="my_custom_vllm",
            base_url="https://vllm.example.test/v1",
            model="qwen-custom",
            api_key="sk-custom-key",
        ),
    )
    assert switched_custom.llm_protocol == "openai"

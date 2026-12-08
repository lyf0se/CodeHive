"""#33 崩溃日志与一键问题报告包测试。

覆盖：未处理异常入缓冲与脱敏、报告 zip 结构契约、include_session 开关与
降级、环形缓冲上限、client-error 端点以及沿用现有 API Token 鉴权。
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from app.api import diagnostics
from app.core import logging as diag_logging
from app.core.config import settings
from app.core.request_log import log_requests
from app.main import _record_unhandled_error, app

# 形如真实 token 与带账密的 URL，用于验证脱敏覆盖两条路径。
_SECRET = "sk-" + "a" * 24
_SECRET_MESSAGE = f"boom {_SECRET} http://user:{_SECRET}@internal.example/path"


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    diag_logging.reset_diagnostics()
    diagnostics.reset_client_error_rate_limit()
    yield
    diag_logging.reset_diagnostics()
    diagnostics.reset_client_error_rate_limit()


def _crash_client() -> TestClient:
    """最小 app：复用 request_log 中间件与生产同款全局异常处理函数。"""
    probe = FastAPI()
    probe.middleware("http")(log_requests)
    probe.add_exception_handler(Exception, _record_unhandled_error)

    @probe.get("/api/boom")
    async def boom() -> None:
        raise RuntimeError(_SECRET_MESSAGE)

    return TestClient(probe, raise_server_exceptions=False)


def test_unhandled_exception_recorded_with_request_context() -> None:
    response = _crash_client().get("/api/boom", headers={"X-Request-ID": "rid-crash-1"})

    # 原有 500 行为保持不变。
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"

    records = diag_logging.crash_records()
    assert len(records) == 1
    record = records[0]
    assert record["source"] == "server"
    assert record["request_id"] == "rid-crash-1"
    assert record["method"] == "GET"
    assert record["path"] == "/api/boom"
    assert record["exception_type"] == "RuntimeError"
    assert record["app_version"] == settings.app_version
    assert record["env"] == settings.env
    assert record["ts"]
    assert "[REDACTED]" in record["message"]
    assert "***@" in record["message"]
    assert "user:" not in record["message"]
    assert _SECRET not in json.dumps(record, ensure_ascii=False)


def test_app_registers_crash_recording_handler() -> None:
    assert app.exception_handlers.get(Exception) is _record_unhandled_error


def _zip_of(response) -> zipfile.ZipFile:
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert disposition.endswith('.zip"')
    return zipfile.ZipFile(io.BytesIO(response.content))


def test_crash_report_zip_contract_and_redaction() -> None:
    diag_logging.install_log_capture()
    logging.getLogger("app.test_crash").warning("异常警告 %s", _SECRET_MESSAGE)
    diag_logging.record_unhandled_exception(RuntimeError(_SECRET_MESSAGE))

    client = TestClient(app, raise_server_exceptions=False)
    archive = _zip_of(client.get("/api/diagnostics/crash-report"))

    assert set(archive.namelist()) == {
        "summary.json",
        "env.json",
        "crashes.jsonl",
        "recent_logs.txt",
    }

    summary = json.loads(archive.read("summary.json"))
    assert summary["crash_count"] == 1
    assert summary["app_version"] == settings.app_version
    assert summary["env"] == settings.env
    assert summary["python_version"]
    assert summary["recent_crashes"][0]["exception_type"] == "RuntimeError"

    env = json.loads(archive.read("env.json"))
    for dependency in ("fastapi", "pydantic", "sqlalchemy", "httpx"):
        assert env["dependencies"][dependency] not in (None, "not-installed")

    crash_lines = archive.read("crashes.jsonl").decode("utf-8").strip().splitlines()
    assert len(crash_lines) == 1
    crash = json.loads(crash_lines[0])
    assert "[REDACTED]" in crash["message"]
    assert "***@" in crash["message"]

    logs = archive.read("recent_logs.txt").decode("utf-8")
    assert "异常警告" in logs
    assert "[REDACTED]" in logs

    exported_text = "\n".join(
        archive.read(name).decode("utf-8")
        for name in ("summary.json", "env.json", "crashes.jsonl", "recent_logs.txt")
    )
    assert _SECRET not in exported_text
    assert "user:" not in exported_text


def test_surrogate_crash_and_log_do_not_break_report_export() -> None:
    """孤立 UTF-16 代理字符不得让导出 500（复审阻断问题的回归用例）。"""
    surrogate = "\ud800"
    diag_logging.install_log_capture()
    logging.getLogger("app.test_crash.surrogate").warning("坏日志 %s", surrogate)
    diag_logging.record_unhandled_exception(RuntimeError(f"坏崩溃 {surrogate}"))

    client = TestClient(app, raise_server_exceptions=False)
    archive = _zip_of(client.get("/api/diagnostics/crash-report"))

    assert set(archive.namelist()) == {
        "summary.json",
        "env.json",
        "crashes.jsonl",
        "recent_logs.txt",
    }
    summary = json.loads(archive.read("summary.json"))
    assert summary["crash_count"] == 1
    crash_lines = archive.read("crashes.jsonl").decode("utf-8").strip().splitlines()
    assert len(crash_lines) == 1
    assert json.loads(crash_lines[0])["exception_type"] == "RuntimeError"
    assert "坏日志" in archive.read("recent_logs.txt").decode("utf-8")


def test_export_helpers_isolate_unencodable_records() -> None:
    jsonl = diagnostics._jsonl_bytes([{"message": "\ud800"}, {"message": "ok"}]).decode("utf-8")
    assert len(jsonl.strip().splitlines()) == 2

    text = diagnostics._text_bytes(["坏日志 \ud800", "正常日志"]).decode("utf-8")
    assert "正常日志" in text

    payload = json.loads(diagnostics._json_bytes({"message": "\ud800"}))
    assert "message" in payload


def test_report_generation_failure_is_not_recorded_as_crash(monkeypatch) -> None:
    def broken_zip(files: dict[str, bytes]) -> bytes:
        raise RuntimeError("zip writer exploded")

    monkeypatch.setattr(diagnostics, "_zip_bytes", broken_zip)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/diagnostics/crash-report")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "CRASH_REPORT_FAILED"
    # 失败路径不得再写入崩溃缓冲，避免递归恶化。
    assert diag_logging.crash_records() == []


def test_suppressed_route_failure_is_not_recorded() -> None:
    probe = FastAPI()
    probe.add_exception_handler(Exception, _record_unhandled_error)

    @probe.get("/api/flagged-boom")
    async def flagged_boom(request: Request) -> None:
        request.state.suppress_crash_recording = True
        raise RuntimeError("report path exploded")

    client = TestClient(probe, raise_server_exceptions=False)
    response = client.get("/api/flagged-boom")

    assert response.status_code == 500
    assert diag_logging.crash_records() == []


def test_session_metadata_only_when_requested(monkeypatch) -> None:
    diag_logging.record_unhandled_exception(RuntimeError("boom"))
    client = TestClient(app, raise_server_exceptions=False)

    default_archive = _zip_of(client.get("/api/diagnostics/crash-report"))
    assert "session_metadata.json" not in default_archive.namelist()

    fake_metadata = {
        "conversation_id": "conv-1",
        "message_count": 2,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:10:00+00:00",
        "last_messages": [
            {"role": "user", "length": 12, "created_at": "2026-01-01T00:00:00+00:00"},
            {"role": "assistant", "length": 34, "created_at": "2026-01-01T00:01:00+00:00"},
        ],
        "note": "仅包含角色与长度元数据，不包含消息正文",
    }

    async def fake_collect(limit: int = diagnostics.SESSION_MESSAGE_LIMIT):
        return fake_metadata

    monkeypatch.setattr(diagnostics, "collect_session_metadata", fake_collect)

    archive = _zip_of(
        client.get("/api/diagnostics/crash-report", params={"include_session": "true"})
    )
    assert "session_metadata.json" in archive.namelist()
    metadata = json.loads(archive.read("session_metadata.json"))
    assert metadata["conversation_id"] == "conv-1"
    assert metadata["message_count"] == 2
    assert len(metadata["last_messages"]) == 2
    for message in metadata["last_messages"]:
        # 只有角色与长度，没有任何正文/标题字段。
        assert set(message) == {"role", "length", "created_at"}
    summary = json.loads(archive.read("summary.json"))
    assert summary["session_requested"] is True
    assert summary["session_included"] is True


def test_session_failure_degrades_without_breaking_zip(monkeypatch) -> None:
    async def broken_collect(limit: int = diagnostics.SESSION_MESSAGE_LIMIT):
        raise RuntimeError("database is down")

    monkeypatch.setattr(diagnostics, "collect_session_metadata", broken_collect)
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/api/diagnostics/crash-report", params={"include_session": "true"})
    archive = _zip_of(response)
    assert "session_metadata.json" not in archive.namelist()

    summary = json.loads(archive.read("summary.json"))
    assert summary["session_requested"] is True
    assert summary["session_included"] is False


def test_crash_ring_buffer_is_bounded() -> None:
    total = diag_logging.MAX_CRASH_RECORDS + 7
    for index in range(total):
        diag_logging.record_unhandled_exception(RuntimeError(f"boom-{index}"))

    records = diag_logging.crash_records()
    assert len(records) == diag_logging.MAX_CRASH_RECORDS
    assert records[-1]["message"] == f"boom-{total - 1}"
    assert all(record["message"] != "boom-0" for record in records)


def test_recent_log_ring_is_bounded_and_redacted() -> None:
    diag_logging.install_log_capture()
    logger = logging.getLogger("app.test_crash.ring")
    total = diag_logging.MAX_RECENT_LOG_LINES + 9
    for index in range(total):
        logger.warning("ring-%d %s", index, _SECRET)

    lines = diag_logging.recent_log_lines()
    assert len(lines) == diag_logging.MAX_RECENT_LOG_LINES
    assert all(f"ring-{index} " not in line for line in lines[:5])
    assert f"ring-{total - 1} " in lines[-1]
    assert "[REDACTED]" in lines[-1]
    assert _SECRET not in "\n".join(lines)


def test_client_error_endpoint_records_redacted_entry() -> None:
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(
        "/api/diagnostics/client-error",
        json={
            "message": f"前端崩溃 {_SECRET}",
            "stack": f"Error: {_SECRET}\n at http://user:{_SECRET}@host/app.js",
            "url": f"http://user:{_SECRET}@host/page?q=1",
            "ts": "2026-12-04T00:00:00Z",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}

    records = diag_logging.crash_records()
    assert len(records) == 1
    record = records[0]
    assert record["source"] == "client"
    assert record["client_ts"] == "2026-12-04T00:00:00Z"
    assert "***@" in record["url"]
    assert _SECRET not in json.dumps(record, ensure_ascii=False)


def test_package_versions_tolerate_metadata_errors(monkeypatch) -> None:
    def broken_version(name: str) -> str:
        raise RuntimeError("metadata corrupted")

    monkeypatch.setattr(diagnostics.metadata, "version", broken_version)
    versions = diagnostics._package_versions()

    assert set(versions.values()) == {"unknown"}


def test_client_error_rejects_overlong_ts() -> None:
    client = TestClient(app, raise_server_exceptions=False)
    response = client.post(
        "/api/diagnostics/client-error",
        json={"message": "x", "ts": "9" * 100},
    )

    assert response.status_code == 422


def test_crash_report_reuses_api_token_guard(monkeypatch) -> None:
    monkeypatch.setattr(settings, "api_token", "crash-report-token")
    client = TestClient(app, raise_server_exceptions=False)

    assert client.get("/api/diagnostics/crash-report").status_code == 401

    authorized = client.get(
        "/api/diagnostics/crash-report",
        headers={"Authorization": "Bearer crash-report-token"},
    )
    assert authorized.status_code == 200
    assert authorized.headers["content-type"] == "application/zip"

    assert client.post("/api/diagnostics/client-error", json={"message": "x"}).status_code == 401


def test_crash_buckets_prevent_client_flood_from_evicting_server_crashes() -> None:
    """#33 缓冲分桶：持续写入超量 client_error 绝不能挤掉服务端崩溃，且归并顺序保持旧→新。"""
    diag_logging.record_unhandled_exception(RuntimeError("server-crash-1"))
    diag_logging.record_unhandled_exception(RuntimeError("server-crash-2"))

    for i in range(diag_logging.MAX_CLIENT_CRASH_RECORDS + 15):
        diag_logging.record_client_error(message=f"client-spam-{i}")

    records = diag_logging.crash_records()
    server_msgs = [r["message"] for r in records if r["source"] == "server"]
    client_msgs = [r["message"] for r in records if r["source"] == "client"]
    assert server_msgs == ["server-crash-1", "server-crash-2"]
    assert len(client_msgs) == diag_logging.MAX_CLIENT_CRASH_RECORDS
    assert client_msgs[-1] == f"client-spam-{diag_logging.MAX_CLIENT_CRASH_RECORDS + 14}"

    archive = _zip_of(
        TestClient(app, raise_server_exceptions=False).get("/api/diagnostics/crash-report")
    )
    summary = json.loads(archive.read("summary.json"))
    assert summary["server_crash_count"] == 2
    assert summary["client_crash_count"] == diag_logging.MAX_CLIENT_CRASH_RECORDS
    assert summary["crash_count"] == 2 + diag_logging.MAX_CLIENT_CRASH_RECORDS


def test_security_redacts_extended_secrets_query_userinfo_and_host_paths(tmp_path) -> None:
    """S4-P0-6：覆盖 sk-ant/sk-proj/Bearer/Header/JWT/GitHub/AWS/Google/私钥/Query/?/@密码与宿主机路径。"""
    from pathlib import Path
    from app.core.security import redact_secrets, sanitize_host_paths

    samples = [
        "sk-ant-api03-ABCDEF1234567890_xyz-99",
        "sk-proj-ABCDEF1234567890_xyz-99",
        "sk-svcacct-ABCDEF1234567890_xyz-99",
        "sk-or-v1-0123456789abcdef0123456789abcdef",
        "Authorization: Bearer tok_super_secret_123456",
        "x-api-key: header-secret-value-999",
        "Cookie: session=abc123secret; theme=dark",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
        "github_pat_11AAAAAA0123456789abcdef_XYZ",
        "ASIAIOSFODNN7EXAMPLE",
        "AIzaSyDaGmWKa4JsXZ-HjGw7ISLn_3namBGewQe",
        "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----END PRIVATE KEY-----",
    ]
    for sample in samples:
        out = redact_secrets(sample)
        assert "[REDACTED]" in out, sample
        assert "ABCDEF1234567890" not in out
        assert "MIIEvQIBADAN" not in out
        assert "session=abc123secret" not in out

    # Query token 与含 @ 密码的 URL userinfo
    q_out = redact_secrets("ws://host/ws?token=super-jwt-token&room=1")
    assert "super-jwt-token" not in q_out
    assert "?token=[REDACTED]&room=1" in q_out

    at_out = redact_secrets("https://alice:p@ss@word@proxy.example:8080/v1")
    assert "p@ss@word" not in at_out
    assert at_out == "https://***@proxy.example:8080/v1"

    # 崩溃报告中宿主机路径替换为 <HOME> / <APP_ROOT>
    home_sample = str(Path.home() / "secret_dir" / "file.py")
    app_sample = str(Path(__file__).resolve())
    sanitized_home = sanitize_host_paths(home_sample)
    sanitized_app = sanitize_host_paths(app_sample)
    assert "<HOME>" in sanitized_home
    assert "<APP_ROOT>" in sanitized_app
    assert str(Path.home()) not in sanitized_home

    diag_logging.record_unhandled_exception(
        RuntimeError(f"boom at {home_sample} sk-ant-api03-1234567890abcdefghij")
    )
    archive = _zip_of(
        TestClient(app, raise_server_exceptions=False).get("/api/diagnostics/crash-report")
    )
    crashes_text = archive.read("crashes.jsonl").decode("utf-8")
    assert "<HOME>" in crashes_text
    assert "1234567890abcdefghij" not in crashes_text


def test_crash_buckets_rate_limit_and_payload_bounds() -> None:
    """S4-P2-1：分桶不互挤、/client-error 限流 429、ts 禁止超大整数与 NaN、request_log 感知 suppress。"""
    diag_logging.record_unhandled_exception(RuntimeError("srv-1"))
    for i in range(diag_logging.MAX_CLIENT_CRASH_RECORDS + 5):
        diag_logging.record_client_error(message=f"cli-{i}")
    recs = diag_logging.crash_records()
    assert [r["message"] for r in recs if r["source"] == "server"] == ["srv-1"]
    assert (
        len([r for r in recs if r["source"] == "client"]) == diag_logging.MAX_CLIENT_CRASH_RECORDS
    )

    client = TestClient(app, raise_server_exceptions=False)
    assert (
        client.post(
            "/api/diagnostics/client-error", json={"message": "x", "ts": 10**30}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/diagnostics/client-error",
            content=b'{"message":"x","ts":NaN}',
            headers={"Content-Type": "application/json"},
        ).status_code
        == 422
    )

    for _ in range(diagnostics.CLIENT_ERROR_RATE_LIMIT_MAX):
        r = client.post("/api/diagnostics/client-error", json={"message": "ok"})
        assert r.status_code == 200
    limited = client.post("/api/diagnostics/client-error", json={"message": "too-many"})
    assert limited.status_code == 429


def test_request_log_skips_exception_capture_when_suppressed() -> None:
    diag_logging.install_log_capture()
    probe = FastAPI()
    probe.middleware("http")(log_requests)
    probe.add_exception_handler(Exception, _record_unhandled_error)

    @probe.get("/api/suppressed")
    async def suppressed(request: Request) -> None:
        request.state.suppress_crash_recording = True
        raise RuntimeError("suppressed-secret-boom")

    client = TestClient(probe, raise_server_exceptions=False)
    assert client.get("/api/suppressed").status_code == 500
    assert diag_logging.crash_records() == []
    assert not any("suppressed-secret-boom" in line for line in diag_logging.recent_log_lines())


def test_security_redacts_json_and_dict_quoted_headers() -> None:
    """S4R2 P1：JSON 与 Python dict 引号形态敏感请求头必须精确脱敏。"""
    from app.core.security import redact_secrets

    json_payload = (
        '{"Authorization": "Basic dXNlcjpzZWNyZXQ=", "x-api-key": "secret-hdr-99", "ok": 1}'
    )
    red_json = redact_secrets(json_payload)
    assert "dXNlcjpzZWNyZXQ=" not in red_json
    assert "secret-hdr-99" not in red_json
    assert '"ok": 1' in red_json

    py_dict = "{'Cookie': 'sid=super_cookie_secret', 'X-Auth-Token': 'tok-xyz', 'keep': 'yes'}"
    red_dict = redact_secrets(py_dict)
    assert "super_cookie_secret" not in red_dict
    assert "tok-xyz" not in red_dict
    assert "'keep': 'yes'" in red_dict


@pytest.mark.asyncio
async def test_crash_report_trimming_zero_budget_utf8_jsonl_and_rate_limit_eviction(
    monkeypatch,
) -> None:
    """S4R2 P1：zip 零预算 [-0:] 修复、按完整行与 UTF-8 边界裁剪，及限流表仅驱逐过期键。"""
    for idx in range(6):
        diag_logging.record_unhandled_exception(RuntimeError(f"中文崩溃记录-{idx}-" + ("甲" * 30)))

    logger = logging.getLogger("app.test_crash.trim")
    diag_logging.install_log_capture()
    for idx in range(8):
        logger.warning("中文日志行-%d-%s", idx, "乙" * 35)

    # 强制触发较小总预算，验证严格按完整 JSONL 行与合法 UTF-8 裁剪
    monkeypatch.setattr(diagnostics, "MAX_REPORT_TOTAL_BYTES", 950)
    files = await diagnostics._build_report_files(
        include_session=False, generated_at=datetime.now(timezone.utc)
    )
    crashes_raw = files["crashes.jsonl"].decode("utf-8")
    for line in crashes_raw.splitlines():
        parsed = json.loads(line)
        assert isinstance(parsed, dict)
    logs_raw = files["recent_logs.txt"].decode("utf-8")
    assert len(logs_raw) >= 0

    # 预算 <= 0 时必须为空 b""，绝不出现 bytes[-0:] 全量泄漏
    summary_env_size = len(files["summary.json"]) + len(files["env.json"])
    monkeypatch.setattr(diagnostics, "MAX_REPORT_TOTAL_BYTES", summary_env_size)
    zero_files = await diagnostics._build_report_files(
        include_session=False, generated_at=datetime.now(timezone.utc)
    )
    assert zero_files["crashes.jsonl"] == b""
    assert zero_files["recent_logs.txt"] == b""

    # 验证限流表超 1024 时先驱逐过期键而保留活跃来源计数（避免全表 clear 重置攻击者配额）
    monkeypatch.setattr(diagnostics, "MAX_REPORT_TOTAL_BYTES", 4 * 1024 * 1024)
    now = diagnostics.time.monotonic()
    with diagnostics._client_error_rate_lock:
        for i in range(600):
            diagnostics._client_error_hits[f"stale-{i}"] = diagnostics.deque([now - 9999.0])
        for i in range(430):
            diagnostics._client_error_hits[f"active-{i}"] = diagnostics.deque([now])
        diagnostics._client_error_hits["attacker-hot"] = diagnostics.deque(
            [now] * diagnostics.CLIENT_ERROR_RATE_LIMIT_MAX
        )

    client = TestClient(app, raise_server_exceptions=False)
    res_new = client.post(
        "/api/diagnostics/client-error",
        json={"message": "probe"},
        headers={"X-Forwarded-For": "ignored"},
    )
    assert res_new.status_code == 200
    with diagnostics._client_error_rate_lock:
        assert "attacker-hot" in diagnostics._client_error_hits
        assert (
            len(diagnostics._client_error_hits["attacker-hot"])
            == diagnostics.CLIENT_ERROR_RATE_LIMIT_MAX
        )
        assert not any(k.startswith("stale-") for k in diagnostics._client_error_hits)


@pytest.mark.asyncio
async def test_degraded_startup_refreshes_runtime_from_env_config(monkeypatch) -> None:
    """S4R2-P0-7 / S4-P1-3：DB 不可用进入降级启动时应调用 env_config() 刷新 runtime.current()。"""
    from app import main as app_main
    from app.ai import runtime
    from app.ai.runtime import AIConfig

    marker_cfg = AIConfig(
        llm_provider="openai",
        llm_base_url="https://degraded.example/v1",
        llm_model="degraded-model",
        llm_api_key="sk-degraded-ok",
        llm_temperature=0.0,
        llm_max_tokens=1024,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )

    async def broken_init_db() -> None:
        raise RuntimeError("db offline")

    async def broken_load(_session) -> Any:
        raise RuntimeError("settings table unreachable")

    class _DummyScheduler:
        def set_on_flush(self, _cb) -> None:
            pass

    monkeypatch.setattr(app_main, "init_db", broken_init_db)
    monkeypatch.setattr("app.services.ai_settings_service.load_into_runtime", broken_load)
    monkeypatch.setattr(runtime, "env_config", lambda: marker_cfg)
    monkeypatch.setattr("app.kb.hot_graph.get_index_scheduler", lambda: _DummyScheduler())
    monkeypatch.setattr("app.core.db.dispose_db", lambda: _noop_async())

    prev = runtime.current()
    try:
        async with app_main.lifespan(FastAPI()):
            assert runtime.current().llm_api_key == "sk-degraded-ok"
            assert runtime.current().llm_base_url == "https://degraded.example/v1"
    finally:
        runtime.set_config(prev)


async def _noop_async() -> None:
    return None


def test_security_redacts_aws_credentials_and_amz_security_token_headers() -> None:
    """验证 AWS AK:SK(:SESSION_TOKEN) 整段脱敏与 x-amz-security-token 请求头（引号/非引号）脱敏。"""
    from app.core.security import redact_secrets

    ak = "AKIA" + "1234567890ABCDEF"
    asia_ak = "ASIA" + "FEDCBA0987654321"
    sk = "secretPartOne/Two+Three="
    sess = "FwoGZXIvYXdzSessionToken999"

    # 1) AKIA...:SK:SESSION_TOKEN 与 ASIA...:SK 整段脱敏
    combo_payload = f'{{"cred": "{ak}:{sk}:{sess}", "pair": "{asia_ak}:{sk}", "bare": "{ak}"}}'
    red_combo = redact_secrets(combo_payload)
    assert ak not in red_combo
    assert asia_ak not in red_combo
    assert sk not in red_combo
    assert sess not in red_combo
    assert red_combo == '{"cred": "[REDACTED]", "pair": "[REDACTED]", "bare": "[REDACTED]"}'

    # 2) 引号形态（JSON / Python dict）x-amz-security-token 脱敏且不影响后续字段
    json_hdr = '{"x-amz-security-token": "amz-json-token-secret", "ok": 1}'
    red_json_hdr = redact_secrets(json_hdr)
    assert "amz-json-token-secret" not in red_json_hdr
    assert '"ok": 1' in red_json_hdr

    dict_hdr = "{'X-Amz-Security-Token': 'amz-dict-token-secret', 'keep': 'yes'}"
    red_dict_hdr = redact_secrets(dict_hdr)
    assert "amz-dict-token-secret" not in red_dict_hdr
    assert "'keep': 'yes'" in red_dict_hdr

    # 3) 非引号形态 x-amz-security-token 头脱敏
    plain_hdr = "x-amz-security-token: amz-plain-token-secret\nx-request-id: req-123"
    red_plain_hdr = redact_secrets(plain_hdr)
    assert "amz-plain-token-secret" not in red_plain_hdr
    assert "x-request-id: req-123" in red_plain_hdr

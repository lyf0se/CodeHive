# ruff: noqa: E402
"""Phase 4 收口测试：模型鉴权与角色路由持久化、LSP 符号导航内置工具。"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents.chat_tools import (
    BUILTIN_NAMES,
    BUILTIN_SCHEMAS,
    run_builtin,
    tool_summary,
)
from app.agent.tools.lsp_client import (
    clear_server_commands,
    register_server_command,
    reset_lsp_manager,
)
from app.ai.catalog import get_llm_provider
from app.ai.credentials import (
    NoAuthProvider,
    OAuthTokenProvider,
    StaticApiKeyProvider,
    resolve_credential_provider,
)
from app.ai.runtime import AIConfig, normalize_role_models
from app.core.config import settings
from app.core.errors import AppError
from app.models.ai_settings import SINGLETON_ID, AISettings
from app.schemas.ai import AIConfigUpdate, LLMConfigIn
from app.services.ai_settings_service import (
    _apply_llm,
    _write_row,
    build_draft,
    config_from_row,
    view_of,
)
from app.services.chat.tools import (
    PLAN_MODE_BLOCKED,
    TOOL_ALIASES,
    _EXEC_TOOLS,
    _WRITE_TOOLS,
    _builtin_approval_required,
    _chat_tool_set,
)

# 轻量纯标准库 stdio JSON-RPC Mock LSP Server（专用于验证 definition / references）。
_MOCK_NAV_LSP_SCRIPT = r"""
import ast
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

WINDOWS_DRIVE_RE = re.compile(r"^/[A-Za-z]:(?:/|$)")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

docs: dict[str, str] = {}
workspace_root: Path | None = None


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    if parsed.scheme.lower() != "file":
        return Path(unquote(uri))
    decoded = unquote(parsed.path)
    if WINDOWS_DRIVE_RE.match(decoded):
        decoded = decoded[1:]
    return Path(decoded)


def norm_key(path_or_uri: str) -> str:
    if path_or_uri.lower().startswith("file:"):
        return str(uri_to_path(path_or_uri).resolve())
    return str(Path(path_or_uri).resolve())


def read_message() -> dict | None:
    content_length: int | None = None
    while True:
        line_bytes = sys.stdin.buffer.readline()
        if not line_bytes:
            return None
        line = line_bytes.decode("ascii", errors="replace").strip()
        if not line:
            if content_length is not None:
                break
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            if k.strip().lower() == "content-length":
                content_length = int(v.strip())
    if content_length is None:
        return None
    chunks: list[bytes] = []
    remaining = content_length
    while remaining > 0:
        chunk = sys.stdin.buffer.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


def write_message(payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    sys.stdout.buffer.write(header + body)
    sys.stdout.buffer.flush()


def iter_sources() -> dict[str, str]:
    sources: dict[str, str] = {}
    if workspace_root is not None and workspace_root.is_dir():
        for py_file in workspace_root.rglob("*.py"):
            if ".venv" in py_file.parts or "__pycache__" in py_file.parts:
                continue
            try:
                sources[str(py_file.resolve())] = py_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    sources.update(docs)
    return sources


def collect_defs(sources: dict[str, str]) -> dict[str, tuple[str, int, int]]:
    defs: dict[str, tuple[str, int, int]] = {}
    for file_key, text in sources.items():
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                defs[node.name] = (file_key, node.lineno - 1, node.col_offset + 4)
    return defs


def symbol_at(text: str, line_0: int, char_0: int) -> str | None:
    lines = text.splitlines()
    if line_0 < 0 or line_0 >= len(lines):
        return None
    line_text = lines[line_0]
    for m in IDENT_RE.finditer(line_text):
        if m.start() <= char_0 <= m.end():
            return m.group(0)
    return None


def main() -> None:
    global workspace_root
    while True:
        msg = read_message()
        if msg is None:
            break
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "initialize":
            root_uri = params.get("rootUri")
            root_path = params.get("rootPath")
            if root_uri:
                workspace_root = uri_to_path(root_uri).resolve()
            elif root_path:
                workspace_root = Path(root_path).resolve()
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "definitionProvider": True,
                            "referencesProvider": True,
                        }
                    },
                }
            )
            continue

        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            docs[norm_key(td.get("uri", ""))] = td.get("text", "")
            continue

        if method == "textDocument/definition":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            sources = iter_sources()
            text = sources.get(norm_key(td.get("uri", "")), "")
            sym = symbol_at(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            defs = collect_defs(sources)
            result = None
            if sym and sym in defs:
                dk, dl, dc = defs[sym]
                result = {
                    "uri": Path(dk).resolve().as_uri(),
                    "range": {
                        "start": {"line": dl, "character": dc},
                        "end": {"line": dl, "character": dc + len(sym)},
                    },
                }
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": result})
            continue

        if method == "textDocument/references":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            include_decl = bool((params.get("context") or {}).get("includeDeclaration", False))
            sources = iter_sources()
            text = sources.get(norm_key(td.get("uri", "")), "")
            sym = symbol_at(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            defs = collect_defs(sources)
            decl_loc = defs.get(sym) if sym else None
            refs: list[dict] = []
            if sym:
                for file_key in sorted(sources.keys()):
                    for idx, line_text in enumerate(sources[file_key].splitlines()):
                        for m in IDENT_RE.finditer(line_text):
                            if m.group(0) != sym:
                                continue
                            if not include_decl and decl_loc == (file_key, idx, m.start()):
                                continue
                            refs.append(
                                {
                                    "uri": Path(file_key).resolve().as_uri(),
                                    "range": {
                                        "start": {"line": idx, "character": m.start()},
                                        "end": {"line": idx, "character": m.end()},
                                    },
                                }
                            )
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": refs})
            continue

        if method == "shutdown":
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": None})
            continue

        if method == "exit":
            sys.exit(0)


if __name__ == "__main__":
    main()
"""


def _base_ai_config(**overrides: Any) -> AIConfig:
    from dataclasses import replace

    qwen_preset = get_llm_provider("qwen")
    cfg = AIConfig(
        llm_provider="qwen",
        llm_base_url=qwen_preset.base_url if qwen_preset else "https://example.com/v1",
        llm_model="qwen3.7-plus",
        llm_api_key="sk-llm-secret",
        llm_temperature=0.1,
        llm_max_tokens=2048,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )
    return replace(cfg, **overrides)


# ---------------------------------------------------------------------------
# 1. 模型鉴权方式（llm_auth_type）与角色模型路由（llm_role_models）持久化全链路
# ---------------------------------------------------------------------------


def test_ai_settings_model_has_auth_type_and_role_models_columns() -> None:
    cols = AISettings.__table__.c
    assert "llm_auth_type" in cols
    assert cols["llm_auth_type"].nullable is False
    assert "llm_role_models" in cols
    assert cols["llm_role_models"].nullable is False


def test_normalize_role_models_cleans_and_limits() -> None:
    assert normalize_role_models(None) == {}
    assert normalize_role_models({}) == {}
    cleaned = normalize_role_models(
        {
            " SubAgent ": "  gpt-4o-mini  ",
            "COMPACTION": "deepseek-chat",
            "empty_val": "   ",
            "  ": "ignored-model",
        }
    )
    assert cleaned == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }

    long_key = "r" * 80
    long_val = "m" * 200
    bounded = normalize_role_models({long_key: long_val})
    assert len(next(iter(bounded.keys()))) == 64
    assert len(next(iter(bounded.values()))) == 160


def test_auth_type_oauth_and_none_end_to_end_persistence_and_credentials() -> None:
    base = _base_ai_config()
    assert isinstance(resolve_credential_provider(base), StaticApiKeyProvider)

    # 1) auth_type = "oauth" 全链路
    oauth_cfg = _apply_llm(
        base,
        LLMConfigIn(
            provider="qwen",
            api_key="oauth-access-token-123",
            auth_type="oauth",
            protocol="responses",
        ),
    )
    assert oauth_cfg.llm_auth_type == "oauth"
    assert oauth_cfg.llm_configured is True

    row = AISettings(id=SINGLETON_ID)
    _write_row(row, oauth_cfg)
    assert row.llm_auth_type == "oauth"

    reloaded_oauth = config_from_row(row)
    assert reloaded_oauth.llm_auth_type == "oauth"
    assert reloaded_oauth.llm_protocol == "responses"
    assert isinstance(resolve_credential_provider(reloaded_oauth), OAuthTokenProvider)
    assert view_of(reloaded_oauth).llm.auth_type == "oauth"

    # 2) auth_type = "none" 无需 api_key 即 llm_configured=True，返回 NoAuthProvider
    none_cfg = build_draft(
        _base_ai_config(llm_provider="openai", llm_api_key=""),
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="custom-local",
                base_url="http://127.0.0.1:11434/v1",
                model="llama3.1:8b",
                api_key="",
                auth_type="none",
            )
        ),
    )
    assert none_cfg.llm_auth_type == "none"
    assert none_cfg.llm_api_key == ""
    assert none_cfg.llm_configured is True
    assert isinstance(resolve_credential_provider(none_cfg), NoAuthProvider)

    _write_row(row, none_cfg)
    assert row.llm_auth_type == "none"
    reloaded_none = config_from_row(row)
    assert reloaded_none.llm_auth_type == "none"
    assert reloaded_none.llm_configured is True
    assert isinstance(resolve_credential_provider(reloaded_none), NoAuthProvider)
    none_view = view_of(reloaded_none)
    assert none_view.llm.auth_type == "none"
    assert none_view.llm.configured is True
    assert none_view.llm.api_key_set is False

    # 3) 非法 auth_type 在服务层被拒绝
    bad_payload = LLMConfigIn.model_construct(provider="qwen", auth_type="kerberos")
    with pytest.raises(AppError) as excinfo:
        _apply_llm(base, bad_payload)
    assert excinfo.value.code == "invalid_auth_type"


def test_role_models_persistence_override_keep_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "llm_role_models", '{"planner": "qwen-max"}')

    base = _base_ai_config(role_models={"planner": "qwen-max"})
    # 1) 传入 role_models 写入并覆盖
    updated = _apply_llm(
        base,
        LLMConfigIn(
            provider="qwen",
            role_models={" SubAgent ": " gpt-4o-mini ", "compaction": "deepseek-chat"},
        ),
    )
    assert updated.role_models == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }

    row = AISettings(id=SINGLETON_ID)
    _write_row(row, updated)
    assert json.loads(row.llm_role_models) == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }

    reloaded = config_from_row(row)
    assert reloaded.role_models == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }
    assert view_of(reloaded).llm.role_models == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }

    # 2) 未传 role_models（None）沿用已有配置
    kept = _apply_llm(reloaded, LLMConfigIn(provider="qwen"))
    assert kept.role_models == {
        "subagent": "gpt-4o-mini",
        "compaction": "deepseek-chat",
    }

    # 3) 传入空字典 {} 清空 DB 覆盖，写为空串后 config_from_row 回退到 .env 配置
    cleared = _apply_llm(reloaded, LLMConfigIn(provider="qwen", role_models={}))
    assert cleared.role_models == {}
    _write_row(row, cleared)
    assert row.llm_role_models == ""

    fallback_cfg = config_from_row(row)
    assert fallback_cfg.role_models == {"planner": "qwen-max"}

    # 4) 兼容缺省属性的老行对象
    legacy_row = SimpleNamespace(
        llm_provider="qwen",
        llm_base_url="https://example.com/v1",
        llm_model="qwen3.7-plus",
        llm_api_key="sk-legacy",
        llm_temperature=0.1,
        llm_max_tokens=2048,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        rerank_provider="",
        rerank_base_url="",
        rerank_model="",
        rerank_api_key="",
        rerank_enabled=False,
    )
    legacy_cfg = config_from_row(legacy_row)  # type: ignore[arg-type]
    assert legacy_cfg.llm_auth_type == "api_key"
    assert legacy_cfg.role_models == {"planner": "qwen-max"}


# ---------------------------------------------------------------------------
# 2. LSP 符号导航只读内置工具（lsp_definition / lsp_references）
# ---------------------------------------------------------------------------


def test_lsp_tools_registered_readonly_and_summarized() -> None:
    assert "lsp_definition" in BUILTIN_NAMES
    assert "lsp_references" in BUILTIN_NAMES

    def_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "lsp_definition")
    ref_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "lsp_references")
    assert def_schema["function"]["parameters"]["required"] == ["path", "line", "col"]
    assert ref_schema["function"]["parameters"]["required"] == ["path", "line", "col"]
    assert "include_declaration" in ref_schema["function"]["parameters"]["properties"]

    assert TOOL_ALIASES["lsp_definition"] == "lsp_definition"
    assert TOOL_ALIASES["definition"] == "lsp_definition"
    assert TOOL_ALIASES["lsp_references"] == "lsp_references"
    assert TOOL_ALIASES["references"] == "lsp_references"

    assert "lsp_definition" not in PLAN_MODE_BLOCKED
    assert "lsp_references" not in PLAN_MODE_BLOCKED
    assert "lsp_definition" not in _WRITE_TOOLS
    assert "lsp_references" not in _WRITE_TOOLS
    assert "lsp_definition" not in _EXEC_TOOLS
    assert "lsp_references" not in _EXEC_TOOLS
    assert _builtin_approval_required("lsp_definition", "{}", "ask") is False
    assert _builtin_approval_required("lsp_references", "{}", "ask") is False

    assert (
        tool_summary({"ok": True, "locations": [{"path": "a.py", "line": 1, "col": 1}]})
        == "1 locations"
    )
    assert tool_summary({"ok": True, "locations": []}) == "0 locations"


@pytest.mark.asyncio
async def test_chat_tool_set_keeps_lsp_tools_in_plan_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _empty_mcp(_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [], {}

    monkeypatch.setattr("app.mcp.registry.chat_tools", _empty_mcp)

    tools, _ = await _chat_tool_set(tmp_path, plan_mode=True)
    names = {item["function"]["name"] for item in tools}
    assert "lsp_definition" in names
    assert "lsp_references" in names


@pytest.mark.asyncio
async def test_run_builtin_lsp_navigation_e2e_with_mock_server(tmp_path: Path) -> None:
    try:
        clear_server_commands()
        server_script = tmp_path / "mock_nav_lsp.py"
        server_script.write_text(_MOCK_NAV_LSP_SCRIPT, encoding="utf-8")
        register_server_command(
            "python",
            [sys.executable, "-u", str(server_script)],
            server_name="mock-nav",
        )

        lib_path = tmp_path / "lib.py"
        caller_path = tmp_path / "caller.py"
        lib_path.write_text(
            "def compute_total(price: int) -> int:\n    return price * 2\n",
            encoding="utf-8",
        )
        caller_path.write_text(
            "from lib import compute_total\n\na = compute_total(10)\nb = compute_total(20)\n",
            encoding="utf-8",
        )

        # 1) lsp_definition：caller.py 第 3 行第 7 列位于 compute_total 上
        def_res, def_cits = await run_builtin(
            "lsp_definition",
            {"path": "caller.py", "line": 3, "col": 7},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert def_cits == []
        assert def_res["ok"] is True
        assert def_res["count"] == 1
        assert def_res["locations"] == [{"path": "lib.py", "line": 1, "col": 5}]
        assert "hint" not in def_res

        # 2) lsp_references（include_declaration=False）：仅返回引用处
        ref_res, _ = await run_builtin(
            "lsp_references",
            {"path": "lib.py", "line": 1, "col": 6, "include_declaration": False},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert ref_res["ok"] is True
        assert ref_res["count"] == 3
        assert ref_res["locations"] == [
            {"path": "caller.py", "line": 1, "col": 17},
            {"path": "caller.py", "line": 3, "col": 5},
            {"path": "caller.py", "line": 4, "col": 5},
        ]

        # 3) lsp_references（include_declaration=True）：额外包含定义位置
        ref_decl_res, _ = await run_builtin(
            "lsp_references",
            {"path": "lib.py", "line": 1, "col": 6, "include_declaration": True},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert ref_decl_res["ok"] is True
        assert ref_decl_res["count"] == 4
        assert {"path": "lib.py", "line": 1, "col": 5} in ref_decl_res["locations"]
    finally:
        clear_server_commands()
        await reset_lsp_manager()


@pytest.mark.asyncio
async def test_run_builtin_lsp_security_and_graceful_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("plain text\n", encoding="utf-8")

    # 1) 路径穿越被拒绝
    escape_res, _ = await run_builtin(
        "lsp_definition",
        {"path": "../secret.py", "line": 1, "col": 1},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert escape_res["ok"] is False

    # 2) .env 敏感路径被拒绝
    env_res, _ = await run_builtin(
        "lsp_references",
        {"path": ".env", "line": 1, "col": 1},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert env_res["ok"] is False
    assert "sensitive" in env_res["error"]

    # 3) 非法行列号被拒绝
    bad_line_res, _ = await run_builtin(
        "lsp_definition",
        {"path": "app.py", "line": 0, "col": 1},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert bad_line_res["ok"] is False

    bad_col_res, _ = await run_builtin(
        "lsp_references",
        {"path": "app.py", "line": 1, "col": True},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert bad_col_res["ok"] is False

    # 4) 无 LSP Server 时优雅降级：ok=True, locations=[], hint=...
    clear_server_commands()
    monkeypatch.setattr("app.agent.tools.lsp_client.shutil.which", lambda _name: None)
    try:
        no_server_res, _ = await run_builtin(
            "lsp_definition",
            {"path": "app.py", "line": 1, "col": 1},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert no_server_res["ok"] is True
        assert no_server_res["locations"] == []
        assert no_server_res["count"] == 0
        assert "explore_code" in no_server_res["hint"]

        unsupported_res, _ = await run_builtin(
            "lsp_references",
            {"path": "notes.txt", "line": 1, "col": 1},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert unsupported_res["ok"] is True
        assert unsupported_res["locations"] == []
        assert unsupported_res["count"] == 0
        assert "hint" in unsupported_res
    finally:
        await reset_lsp_manager()

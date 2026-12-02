"""Phase 4 常驻 LSP 跨文件语义诊断与进程池单元测试。

覆盖：
1. URI 与本地路径跨平台互转（Windows 盘符、POSIX 路径、中文与空格百分号编码）；
2. LSP stdio 帧精确读取（粘包、半包切片、UTF-8 多字节字符防截断）；
3. 真实 stdio JSON-RPC Mock LSP Server 端到端测试：
   - 跨文件实时语义诊断（`lib.py` 参数签名变化触发 `caller.py` Error 诊断，修复后归零）；
   - 非 Error 级诊断（Warning/Info）严格过滤；
   - 常驻进程复用（连续多次检查保持相同 PID）与服务端反向请求自动应答；
   - `goto_definition` 与 `find_references`（含 `include_declaration` 开关与相对路径/1-based 坐标转换）；
   - 崩溃降级（`# CRASH_LSP_NOW` 静默降级至单文件 AST/CLI 不抛异常）与熔断保护；
   - `cleanup_idle`、`shutdown_workspace`、`shutdown_all` 进程清理与回收。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app.agent.tools.diagnostics import (
    check_file_diagnostics_async,
    clear_diagnostics_cache,
)
from app.agent.tools.lsp_client import (
    LSPClient,
    clear_server_commands,
    get_lsp_manager,
    path_to_uri,
    register_server_command,
    reset_lsp_manager,
    resolve_server_command,
    uri_to_path,
)
from app.core.config import settings

# 轻量纯标准库 stdio JSON-RPC LSP Server 测试脚本（支持跨文件参数检查、定义跳转、引用查找与模拟崩溃）。
_MOCK_LSP_SERVER_SCRIPT = r"""
import ast
import json
import os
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


def norm_key(path_or_uri: str | Path) -> str:
    if isinstance(path_or_uri, Path):
        return str(path_or_uri.resolve())
    text = str(path_or_uri)
    if text.lower().startswith("file:"):
        return str(uri_to_path(text).resolve())
    return str(Path(text).resolve())


def log_event(event: dict) -> None:
    if workspace_root is None:
        return
    log_path = workspace_root / ".mock_lsp_events.jsonl"
    entry = {"pid": os.getpid(), **event}
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_exact(n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = sys.stdin.buffer.read(remaining)
        if not chunk:
            raise EOFError("stdin closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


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
    body = read_exact(content_length)
    return json.loads(body.decode("utf-8"))


def write_message(payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    sys.stdout.buffer.write(header + body)
    sys.stdout.buffer.flush()


def iter_workspace_sources() -> dict[str, str]:
    sources: dict[str, str] = {}
    if workspace_root is not None and workspace_root.is_dir():
        for py_file in workspace_root.rglob("*.py"):
            if ".venv" in py_file.parts or "__pycache__" in py_file.parts:
                continue
            key = str(py_file.resolve())
            try:
                sources[key] = py_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    sources.update(docs)
    return sources


def collect_function_defs(sources: dict[str, str]) -> dict[str, tuple[str, int, int, int, int | None]]:
    defs: dict[str, tuple[str, int, int, int, int | None]] = {}
    for file_key, text in sources.items():
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                pos_count = len(node.args.posonlyargs) + len(node.args.args)
                min_args = max(0, pos_count - len(node.args.defaults))
                max_args = None if node.args.vararg else pos_count
                # `def <name>` 中名称起始列（0-based）
                defs[node.name] = (
                    file_key,
                    node.lineno - 1,
                    node.col_offset + 4,
                    min_args,
                    max_args,
                )
    return defs


def diagnose_document(target_key: str, target_uri: str) -> None:
    text = docs.get(target_key, "")
    if "# CRASH_LSP_NOW" in text:
        log_event({"method": "crash_triggered", "file": target_key})
        sys.exit(1)

    sources = iter_workspace_sources()
    func_defs = collect_function_defs(sources)
    diags: list[dict] = []

    if "# EMIT_WARNING" in text:
        diags.append(
            {
                "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}},
                "severity": 2,
                "code": "W_STYLE",
                "message": "Non-error warning should be filtered out",
            }
        )

    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None

    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                fname = node.func.id
                sig = func_defs.get(fname)
                if sig is None:
                    continue
                if any(isinstance(arg, ast.Starred) for arg in node.args):
                    continue
                _, _, _, min_args, max_args = sig
                got = len(node.args)
                too_few = got < min_args
                too_many = max_args is not None and got > max_args
                if too_few or too_many:
                    expected = (
                        f"{min_args}"
                        if min_args == max_args
                        else (f">={min_args}" if max_args is None else f"{min_args}..{max_args}")
                    )
                    diags.append(
                        {
                            "range": {
                                "start": {"line": node.lineno - 1, "character": node.col_offset},
                                "end": {
                                    "line": getattr(node, "end_lineno", node.lineno) - 1,
                                    "character": getattr(
                                        node, "end_col_offset", node.col_offset + len(fname)
                                    ),
                                },
                            },
                            "severity": 1,
                            "code": "E_ARG_COUNT",
                            "source": "mock-py",
                            "message": f"Function '{fname}' expects {expected} argument(s), got {got}",
                        }
                    )

    write_message(
        {
            "jsonrpc": "2.0",
            "method": "textDocument/publishDiagnostics",
            "params": {"uri": target_uri, "diagnostics": diags},
        }
    )


def symbol_at_position(text: str, line_0: int, char_0: int) -> str | None:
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

        # 处理来自客户端对我方反向请求的响应
        if method is None and msg_id is not None:
            log_event({"method": "client_reply", "id": msg_id, "result": msg.get("result")})
            continue

        if method == "initialize":
            root_uri = params.get("rootUri")
            root_path = params.get("rootPath")
            if root_uri:
                workspace_root = uri_to_path(root_uri).resolve()
            elif root_path:
                workspace_root = Path(root_path).resolve()
            log_event({"method": "initialize"})
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "capabilities": {
                            "textDocumentSync": 1,
                            "definitionProvider": True,
                            "referencesProvider": True,
                        },
                        "serverInfo": {"name": "mock-py", "version": "1.0"},
                    },
                }
            )
            continue

        if method == "initialized":
            log_event({"method": "initialized"})
            # 主动向客户端发反向请求，验证自动应答能力防止阻塞
            write_message(
                {
                    "jsonrpc": "2.0",
                    "id": 9001,
                    "method": "workspace/configuration",
                    "params": {"items": [{"section": "python"}]},
                }
            )
            continue

        if method == "textDocument/didOpen":
            td = params.get("textDocument") or {}
            uri = td.get("uri", "")
            key = norm_key(uri)
            docs[key] = td.get("text", "")
            log_event({"method": "didOpen", "uri": uri})
            diagnose_document(key, uri)
            continue

        if method == "textDocument/didChange":
            td = params.get("textDocument") or {}
            uri = td.get("uri", "")
            key = norm_key(uri)
            changes = params.get("contentChanges") or []
            if changes:
                docs[key] = changes[-1].get("text", "")
            log_event({"method": "didChange", "uri": uri, "version": td.get("version")})
            diagnose_document(key, uri)
            continue

        if method == "textDocument/didSave":
            td = params.get("textDocument") or {}
            log_event({"method": "didSave", "uri": td.get("uri", "")})
            continue

        if method == "textDocument/definition":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            uri = td.get("uri", "")
            key = norm_key(uri)
            sources = iter_workspace_sources()
            text = sources.get(key, "")
            symbol = symbol_at_position(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            func_defs = collect_function_defs(sources)
            result = None
            if symbol and symbol in func_defs:
                def_key, def_line, def_col, _, _ = func_defs[symbol]
                result = {
                    "uri": Path(def_key).resolve().as_uri(),
                    "range": {
                        "start": {"line": def_line, "character": def_col},
                        "end": {"line": def_line, "character": def_col + len(symbol)},
                    },
                }
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": result})
            continue

        if method == "textDocument/references":
            td = params.get("textDocument") or {}
            pos = params.get("position") or {}
            ctx = params.get("context") or {}
            include_decl = bool(ctx.get("includeDeclaration", False))
            uri = td.get("uri", "")
            key = norm_key(uri)
            sources = iter_workspace_sources()
            text = sources.get(key, "")
            symbol = symbol_at_position(text, int(pos.get("line", 0)), int(pos.get("character", 0)))
            func_defs = collect_function_defs(sources)
            decl_loc = None
            if symbol and symbol in func_defs:
                dk, dl, dc, _, _ = func_defs[symbol]
                decl_loc = (dk, dl, dc)

            refs: list[dict] = []
            if symbol:
                for file_key in sorted(sources.keys()):
                    for line_idx, line_text in enumerate(sources[file_key].splitlines()):
                        for m in IDENT_RE.finditer(line_text):
                            if m.group(0) != symbol:
                                continue
                            if not include_decl and decl_loc == (file_key, line_idx, m.start()):
                                continue
                            refs.append(
                                {
                                    "uri": Path(file_key).resolve().as_uri(),
                                    "range": {
                                        "start": {"line": line_idx, "character": m.start()},
                                        "end": {"line": line_idx, "character": m.end()},
                                    },
                                }
                            )
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": refs})
            continue

        if method == "shutdown":
            log_event({"method": "shutdown"})
            write_message({"jsonrpc": "2.0", "id": msg_id, "result": None})
            continue

        if method == "exit":
            log_event({"method": "exit"})
            sys.exit(0)


if __name__ == "__main__":
    main()
"""


def _install_mock_server(tmp_path: Path) -> Path:
    """在临时目录生成 Mock LSP Server 脚本并注册为 python 语言后端。"""
    server_script = tmp_path / "mock_lsp_server.py"
    server_script.write_text(_MOCK_LSP_SERVER_SCRIPT, encoding="utf-8")
    register_server_command(
        "python",
        [sys.executable, "-u", str(server_script)],
        server_name="mock-py",
    )
    return server_script


def _read_server_events(workspace_root: Path) -> list[dict[str, Any]]:
    log_path = workspace_root / ".mock_lsp_events.jsonl"
    if not log_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


@pytest.fixture(autouse=True)
def _clean_caches_sync() -> Any:
    clear_diagnostics_cache()
    clear_server_commands()
    yield
    clear_diagnostics_cache()
    clear_server_commands()


def test_uri_conversion_roundtrip_and_unicode_spaces(tmp_path: Path) -> None:
    """验证 URI 与本地路径跨平台转换，含中文与空格编码解码。"""
    nested = tmp_path / "中文 目录" / "hello world.py"
    nested.parent.mkdir(parents=True, exist_ok=True)
    nested.write_text("x = 1\n", encoding="utf-8")

    uri = path_to_uri(nested)
    assert uri.startswith("file:///")
    assert "%20" in uri

    decoded = uri_to_path(uri)
    assert decoded.resolve() == nested.resolve()

    # 显式验证 Windows 盘符与 POSIX 风格 URI 解析
    win_decoded = uri_to_path("file:///C:/Users/demo/%E6%B5%8B%E8%AF%95%20file.py")
    assert win_decoded.as_posix().endswith("C:/Users/demo/测试 file.py")

    if os.name != "nt":
        posix_decoded = uri_to_path("file:///workspace/%E4%B8%AD%E6%96%87/mod%20a.py")
        assert posix_decoded.as_posix() == "/workspace/中文/mod a.py"


async def test_lsp_frame_reader_handles_sticky_partial_and_utf8() -> None:
    """验证 `_read_message` 在粘包、半包和 UTF-8 多字节字符下的精确拆帧。"""
    reader = asyncio.StreamReader()
    msg1 = {"jsonrpc": "2.0", "id": 1, "result": {"note": "中文测试🚀"}}
    msg2 = {"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"ok": True}}
    raw = LSPClient._encode_message(msg1) + LSPClient._encode_message(msg2)

    async def feed_in_chunks() -> None:
        # 故意按极小块（含在 header 与 UTF-8 多字节中间切断）喂入 StreamReader
        for idx in range(0, len(raw), 5):
            reader.feed_data(raw[idx : idx + 5])
            await asyncio.sleep(0)
        reader.feed_eof()

    feeder = asyncio.create_task(feed_in_chunks())
    try:
        parsed1 = await LSPClient._read_message(reader)
        parsed2 = await LSPClient._read_message(reader)
        eof_res = await LSPClient._read_message(reader)
        assert parsed1 == msg1
        assert parsed2 == msg2
        assert eof_res is None
    finally:
        await feeder


async def test_cross_file_diagnostics_reuse_pid_and_reverse_requests(tmp_path: Path) -> None:
    """验证跨文件实时语义诊断、Warning 过滤、修复归零、常驻 PID 复用与反向请求应答。"""
    try:
        _install_mock_server(tmp_path)

        lib_path = tmp_path / "lib.py"
        caller_path = tmp_path / "caller.py"

        lib_v1 = "def greet(name: str) -> str:\n    return f'Hello, {name}'\n"
        caller_v1 = "from lib import greet\n\nmsg = greet('Alice')\n"
        lib_path.write_text(lib_v1, encoding="utf-8")
        caller_path.write_text(caller_v1, encoding="utf-8")

        # 1. 签名匹配 -> 无错误（同时验证 Warning 被过滤）
        assert (
            await check_file_diagnostics_async(lib_path, lib_v1, root=tmp_path, enable_cli=False)
            == []
        )
        assert (
            await check_file_diagnostics_async(
                caller_path,
                caller_v1 + "# EMIT_WARNING\n",
                root=tmp_path,
                enable_cli=False,
            )
            == []
        )

        # 2. 修改 lib.py 为 2 个必需参数 -> caller.py 立即检出跨文件错误
        lib_v2 = "def greet(name: str, greeting: str) -> str:\n    return f'{greeting}, {name}'\n"
        lib_path.write_text(lib_v2, encoding="utf-8")
        assert (
            await check_file_diagnostics_async(lib_path, lib_v2, root=tmp_path, enable_cli=False)
            == []
        )

        diags = await check_file_diagnostics_async(
            caller_path, caller_v1, root=tmp_path, enable_cli=False
        )
        assert len(diags) == 1
        assert diags[0]["source"] == "lsp:mock-py"
        assert diags[0]["code"] == "E_ARG_COUNT"
        assert diags[0]["severity"] == "error"
        assert diags[0]["line"] == 3
        assert diags[0]["col"] == 7
        assert "expects 2 argument(s), got 1" in diags[0]["message"]

        # 3. 修改 caller.py 修复参数个数 -> 诊断序列递增并返回 []（不返回旧缓存）
        caller_v2 = "from lib import greet\n\nmsg = greet('Alice', 'Hi')\n"
        caller_path.write_text(caller_v2, encoding="utf-8")
        fixed_diags = await check_file_diagnostics_async(
            caller_path, caller_v2, root=tmp_path, enable_cli=False
        )
        assert fixed_diags == []

        # 4. 常驻进程复用：整个过程只有一个 PID，且完成 workspace/configuration 反向请求应答
        events = _read_server_events(tmp_path)
        pids = {ev["pid"] for ev in events}
        assert len(pids) == 1
        init_events = [ev for ev in events if ev["method"] == "initialize"]
        assert len(init_events) == 1
        reply_events = [ev for ev in events if ev["method"] == "client_reply"]
        assert any(ev["id"] == 9001 and ev["result"] == [{}] for ev in reply_events)
    finally:
        clear_server_commands()
        await reset_lsp_manager()


async def test_goto_definition_and_find_references(tmp_path: Path) -> None:
    """验证 `goto_definition` 与 `find_references` 的相对路径与 1-based 坐标转换。"""
    try:
        _install_mock_server(tmp_path)

        lib_path = tmp_path / "lib.py"
        caller_path = tmp_path / "caller.py"
        lib_code = "def greet(name: str) -> str:\n    return f'Hi, {name}'\n"
        caller_code = "from lib import greet\n\nfirst = greet('A')\nsecond = greet('B')\n"
        lib_path.write_text(lib_code, encoding="utf-8")
        caller_path.write_text(caller_code, encoding="utf-8")

        manager = get_lsp_manager()

        # caller.py 第 3 行第 9 列处于 `greet` 调用标识处 (1-based)
        defs = await manager.goto_definition(tmp_path, caller_path, 3, 10)
        assert defs == [{"path": "lib.py", "line": 1, "col": 5}]

        # find_references(include_declaration=False) 排除 lib.py 定义处，保留 import 与两次调用
        refs_no_decl = await manager.find_references(
            tmp_path, lib_path, 1, 6, include_declaration=False
        )
        assert refs_no_decl == [
            {"path": "caller.py", "line": 1, "col": 17},
            {"path": "caller.py", "line": 3, "col": 9},
            {"path": "caller.py", "line": 4, "col": 10},
        ]

        # find_references(include_declaration=True) 包含 lib.py 第 1 行第 5 列定义处
        refs_with_decl = await manager.find_references(
            tmp_path, lib_path, 1, 6, include_declaration=True
        )
        assert {"path": "lib.py", "line": 1, "col": 5} in refs_with_decl
        assert len(refs_with_decl) == 4
    finally:
        clear_server_commands()
        await reset_lsp_manager()


async def test_crash_degradation_and_circuit_breaker(tmp_path: Path) -> None:
    """验证 Server 崩溃后静默降级至单文件 AST/CLI，并在连续崩溃达到上限后熔断。"""
    try:
        _install_mock_server(tmp_path)
        manager = get_lsp_manager()

        crash_file = tmp_path / "boom.py"
        crash_code = "# CRASH_LSP_NOW\nx = 1\n"
        crash_file.write_text(crash_code, encoding="utf-8")

        # 第 1 次触发崩溃：静默降级，不抛异常
        diags_1 = await check_file_diagnostics_async(
            crash_file, crash_code, root=tmp_path, enable_cli=False
        )
        assert diags_1 == []
        assert manager.is_circuit_open(tmp_path, "python") is False

        # 第 2 次继续崩溃：达到失败上限 (2 次)，触发熔断保护
        diags_2 = await check_file_diagnostics_async(
            crash_file, crash_code, root=tmp_path, enable_cli=False
        )
        assert diags_2 == []
        assert manager.is_circuit_open(tmp_path, "python") is True

        # 第 3 次处于熔断期：不会再冷启动 LSP 进程，但语法错误仍能由 L1 AST 秒级捕获
        events_before = len(_read_server_events(tmp_path))
        diags_3 = await check_file_diagnostics_async(
            crash_file, crash_code, root=tmp_path, enable_cli=False
        )
        assert diags_3 == []
        events_after = len(_read_server_events(tmp_path))
        assert events_after == events_before

        syntax_bad = "def broken(\n    pass\n"
        crash_file.write_text(syntax_bad, encoding="utf-8")
        syntax_diags = await check_file_diagnostics_async(
            crash_file, syntax_bad, root=tmp_path, enable_cli=False
        )
        assert len(syntax_diags) == 1
        assert syntax_diags[0]["source"] == "ast"
    finally:
        clear_server_commands()
        await reset_lsp_manager()


async def test_cleanup_idle_and_shutdown_all(tmp_path: Path) -> None:
    """验证 `cleanup_idle` 按超时精确回收空闲进程以及 `shutdown_all` 全部清理。"""
    try:
        _install_mock_server(tmp_path)
        ws_a = tmp_path / "ws_a"
        ws_b = tmp_path / "ws_b"
        ws_a.mkdir()
        ws_b.mkdir()

        file_a = ws_a / "a.py"
        file_b = ws_b / "b.py"
        file_a.write_text("x = 1\n", encoding="utf-8")
        file_b.write_text("y = 2\n", encoding="utf-8")

        manager = get_lsp_manager()
        assert await manager.collect_diagnostics(ws_a, file_a, "x = 1\n") == []
        assert await manager.collect_diagnostics(ws_b, file_b, "y = 2\n") == []

        key_a = (str(ws_a.resolve()), "python")
        key_b = (str(ws_b.resolve()), "python")
        assert key_a in manager._clients
        assert key_b in manager._clients

        # 仅让 ws_a 过期，ws_b 保持活跃
        manager._clients[key_a].last_used_at = time.monotonic() - 20.0
        manager._clients[key_b].last_used_at = time.monotonic()

        cleaned = await manager.cleanup_idle(idle_timeout_s=5.0)
        assert cleaned == 1
        assert key_a not in manager._clients
        assert key_b in manager._clients

        # shutdown_all 关闭剩余进程
        closed_all = await manager.shutdown_all()
        assert closed_all == 1
        assert manager._clients == {}
    finally:
        clear_server_commands()
        await reset_lsp_manager()


async def test_lsp_merges_with_lightweight_cli_and_falls_back_on_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 LSP 诊断与轻量 CLI 合并去重、崩溃后平滑回退 CLI 及 `lsp_enabled` 开关。"""

    class _FakeCliProc:
        def __init__(self, stdout: bytes) -> None:
            self._stdout = stdout

        async def communicate(self) -> tuple[bytes, bytes]:
            return self._stdout, b""

        def kill(self) -> None:
            return None

    try:
        _install_mock_server(tmp_path)

        fake_ruff = tmp_path / ".venv" / "bin" / "ruff"
        fake_ruff.parent.mkdir(parents=True, exist_ok=True)
        fake_ruff.write_text("", encoding="utf-8")
        monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _n: None)

        lib_path = tmp_path / "lib.py"
        caller_path = tmp_path / "caller.py"
        lib_path.write_text(
            "def greet(a: str, b: str) -> str:\n    return a + b\n", encoding="utf-8"
        )
        caller_code = "from lib import greet\n\ngreet('only_one')\n"
        caller_path.write_text(caller_code, encoding="utf-8")

        ruff_payload = [
            # 与 LSP 在第 3 行给出重复 message 的条目（应被去重），以及一条新的第 1 行条目（应保留在后）
            {
                "code": "E_ARG_COUNT",
                "severity": "error",
                "message": "Function 'greet' expects 2 argument(s), got 1",
                "location": {"row": 3, "column": 1},
            },
            {
                "code": "F821",
                "severity": "error",
                "message": "Undefined name `missing_symbol`",
                "location": {"row": 1, "column": 1},
            },
        ]

        async def fake_cli_exec(*_args: Any, **_kwargs: Any) -> _FakeCliProc:
            return _FakeCliProc(json.dumps(ruff_payload).encode("utf-8"))

        monkeypatch.setattr(
            "app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_cli_exec
        )

        # 1. LSP 正常时：LSP 在前，ruff 不重复误差在后
        merged = await check_file_diagnostics_async(
            caller_path, caller_code, root=tmp_path, enable_cli=True
        )
        assert len(merged) == 2
        assert merged[0]["source"] == "lsp:mock-py"
        assert merged[1]["source"] == "ruff"
        assert merged[1]["code"] == "F821"

        # 2. 触发 LSP 崩溃：静默降级回单文件 CLI 返回 ruff 诊断
        crash_code = "# CRASH_LSP_NOW\nx = 1\n"
        caller_path.write_text(crash_code, encoding="utf-8")
        fallback_diags = await check_file_diagnostics_async(
            caller_path, crash_code, root=tmp_path, enable_cli=True
        )
        assert len(fallback_diags) == 2
        assert all(item["source"] == "ruff" for item in fallback_diags)

        # 3. settings.lsp_enabled = False 时跳过 LSP 直接运行 CLI
        monkeypatch.setattr(settings, "lsp_enabled", False)
        no_lsp_diags = await check_file_diagnostics_async(
            caller_path, caller_code, root=tmp_path, enable_cli=True
        )
        assert all(item["source"] == "ruff" for item in no_lsp_diags)
    finally:
        clear_server_commands()
        await reset_lsp_manager()


async def test_resolve_server_command_and_shutdown_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证本地候选路径探测、默认配置项以及 `shutdown_workspace` 定向关闭。"""
    assert isinstance(settings.lsp_enabled, bool)
    assert settings.lsp_enabled is True
    assert settings.lsp_idle_timeout_s == 300.0

    monkeypatch.setattr("app.agent.tools.lsp_client.shutil.which", lambda _n: None)

    ws_py = tmp_path / "ws_py"
    ws_ts = tmp_path / "ws_ts"
    local_pyright = ws_py / ".venv" / "Scripts" / "pyright-langserver.exe"
    local_pyright.parent.mkdir(parents=True, exist_ok=True)
    local_pyright.write_text("", encoding="utf-8")

    local_ts = (
        ws_ts
        / "node_modules"
        / ".bin"
        / ("typescript-language-server.cmd" if os.name == "nt" else "typescript-language-server")
    )
    local_ts.parent.mkdir(parents=True, exist_ok=True)
    local_ts.write_text("", encoding="utf-8")

    py_cmd = resolve_server_command(ws_py, "python")
    assert py_cmd == ([str(local_pyright), "--stdio"], "pyright")

    ts_cmd = resolve_server_command(ws_ts, "typescript")
    assert ts_cmd == ([str(local_ts), "--stdio"], "typescript")

    # shutdown_workspace 仅关闭目标工作区
    try:
        _install_mock_server(tmp_path)
        (ws_py / "m.py").write_text("x = 1\n", encoding="utf-8")
        (ws_ts / "n.py").write_text("y = 2\n", encoding="utf-8")

        manager = get_lsp_manager()
        await manager.collect_diagnostics(ws_py, ws_py / "m.py", "x = 1\n")
        await manager.collect_diagnostics(ws_ts, ws_ts / "n.py", "y = 2\n")

        assert await manager.shutdown_workspace(ws_py) == 1
        assert (str(ws_py.resolve()), "python") not in manager._clients
        assert (str(ws_ts.resolve()), "python") in manager._clients
    finally:
        clear_server_commands()
        await reset_lsp_manager()

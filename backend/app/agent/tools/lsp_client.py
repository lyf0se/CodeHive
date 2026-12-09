"""零第三方依赖的常驻 LSP（Language Server Protocol）客户端与进程池。

采用纯 Python 标准库实现 JSON-RPC 2.0 over stdio 通信：
1. URI 与本地路径跨平台互转（兼容 Windows 盘符与 UTF-8 编码路径）；
2. 语言与 Language Server 自动探测（工作区虚拟环境/node_modules/.bin/PATH 与测试注册覆盖）；
3. `LSPClient` 常驻进程客户端（帧编解码、后台并发读循环、诊断版本序号防错位、反向请求应答、definition/references）；
4. `LSPManager` 工作区级常驻进程池（并发初始化锁、崩溃熔断降级、空闲自动回收、优雅清理）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import time
from asyncio import create_subprocess_exec
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app.core.config import settings
from app.core.security import is_repo_exec_config_trusted
from app.agent.sandbox.execution import build_execution_env

logger = logging.getLogger(__name__)

_WINDOWS_URI_DRIVE_RE = re.compile(r"^/[A-Za-z]:(?:/|$)")

_EXT_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
}

_EXT_LANGUAGE_ID_MAP: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".jsx": "javascriptreact",
    ".mjs": "javascript",
    ".cjs": "javascript",
}

_DEFAULT_SERVER_CANDIDATES: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "python": (
        ("basedpyright-langserver", ("--stdio",)),
        ("pyright-langserver", ("--stdio",)),
        ("pylsp", ()),
    ),
    "typescript": (("typescript-language-server", ("--stdio",)),),
    "javascript": (("typescript-language-server", ("--stdio",)),),
}

_MAX_FAILURE_ATTEMPTS = 2
_CIRCUIT_COOLDOWN_S = 300.0

# 手动注册/覆盖的语言服务器命令表：language -> (argv, server_name)
_CUSTOM_SERVER_COMMANDS: dict[str, tuple[list[str], str]] = {}


class LSPResponseError(RuntimeError):
    """LSP 服务端返回的 JSON-RPC error 响应异常。"""

    def __init__(self, error_payload: Any) -> None:
        self.error_payload = error_payload
        if isinstance(error_payload, dict):
            code = error_payload.get("code")
            message = error_payload.get("message") or str(error_payload)
            super().__init__(f"LSP error ({code}): {message}")
        else:
            super().__init__(f"LSP error: {error_payload}")


def path_to_uri(path: Path | str) -> str:
    """将本地文件或目录路径转换为规范 `file://` URI。"""
    return Path(path).expanduser().resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    """将 `file://` URI 解码为本地 `Path`，兼容 Windows 盘符与 UTF-8 百分号编码。"""
    raw_uri = str(uri).strip()
    parsed = urlparse(raw_uri)
    if parsed.scheme.lower() != "file":
        return Path(unquote(raw_uri))

    decoded_path = unquote(parsed.path)
    netloc = unquote(parsed.netloc)
    if netloc and netloc.lower() != "localhost":
        return Path(f"//{netloc}{decoded_path}")

    if _WINDOWS_URI_DRIVE_RE.match(decoded_path):
        decoded_path = decoded_path[1:]
    return Path(decoded_path)


def _normalize_uri(uri_or_path: str | Path) -> str:
    """统一 URI 规范形式（解决 Windows 盘符大小写与百分号编码差异）。"""
    if isinstance(uri_or_path, Path):
        return path_to_uri(uri_or_path)
    text = str(uri_or_path).strip()
    if text.lower().startswith("file:"):
        try:
            return path_to_uri(uri_to_path(text))
        except Exception:  # noqa: BLE001
            return text
    return path_to_uri(text)


def detect_language(file_path: Path | str) -> str | None:
    """根据文件扩展名推断用于进程池分组的语言名称。"""
    return _EXT_LANGUAGE_MAP.get(Path(file_path).suffix.lower())


def detect_language_id(file_path: Path | str) -> str | None:
    """根据文件扩展名推断 LSP `didOpen` 协议所需的 `languageId`。"""
    return _EXT_LANGUAGE_ID_MAP.get(Path(file_path).suffix.lower())


def register_server_command(
    language: str,
    argv: Sequence[str],
    *,
    server_name: str = "",
) -> None:
    """注册或覆盖指定语言的 LSP 启动命令（主要供测试与自定义接入使用）。"""
    normalized_lang = language.strip().lower()
    cmd = [str(part) for part in argv]
    if not normalized_lang or not cmd:
        raise ValueError("language and argv must be non-empty")
    derived_name = server_name.strip() or _derive_server_name(cmd[0])
    _CUSTOM_SERVER_COMMANDS[normalized_lang] = (cmd, derived_name)


def clear_server_commands() -> None:
    """清空所有通过 `register_server_command` 注册的覆盖命令。"""
    _CUSTOM_SERVER_COMMANDS.clear()


def _derive_server_name(bin_name_or_path: str) -> str:
    """从可执行文件名推导简洁稳定的服务标识名。"""
    stem = Path(bin_name_or_path).stem.lower()
    for suffix in ("-langserver", "-language-server"):
        if stem.endswith(suffix) and len(stem) > len(suffix):
            return stem[: -len(suffix)]
    return stem or "lsp"


def candidate_local_bin_paths(workspace_root: Path, bin_name: str) -> list[Path]:
    """按优先级生成工作区 `.venv` 与 `node_modules/.bin` 中的候选可执行文件路径。

    诊断工具（ruff / eslint）与 LSP 语言服务器共用同一套查找顺序。
    """
    venv_scripts = workspace_root / ".venv" / "Scripts"
    venv_bin = workspace_root / ".venv" / "bin"
    node_bin = workspace_root / "node_modules" / ".bin"
    candidates: list[Path] = [
        venv_scripts / f"{bin_name}.exe",
        venv_scripts / f"{bin_name}.cmd",
        venv_scripts / bin_name,
        venv_bin / bin_name,
    ]
    if os.name == "nt":
        candidates.extend(
            [
                node_bin / f"{bin_name}.cmd",
                node_bin / f"{bin_name}.exe",
                node_bin / bin_name,
            ]
        )
    else:
        candidates.extend(
            [
                node_bin / bin_name,
                node_bin / f"{bin_name}.cmd",
                node_bin / f"{bin_name}.exe",
            ]
        )
    return candidates


def resolve_server_command(
    workspace_root: Path,
    language: str,
    *,
    trust_root: Path | str | None = None,
) -> tuple[list[str], str] | None:
    """解析指定工作区与语言的 Language Server 启动命令与服务名称。

    工作区内的 `.venv`/`node_modules` 服务端二进制属于仓库自带代码，只有
    该工作区（Worktree 会话下按主仓 ``trust_root``）被操作员信任后才会被采用，否则回落到 PATH。
    """
    normalized_lang = language.strip().lower()
    custom = _CUSTOM_SERVER_COMMANDS.get(normalized_lang)
    if custom is not None:
        cmd, name = custom
        return (list(cmd), name)

    candidates = _DEFAULT_SERVER_CANDIDATES.get(normalized_lang)
    if not candidates:
        return None

    resolved_root = Path(workspace_root).expanduser().resolve()
    resolved_trust_root = (
        Path(trust_root).expanduser().resolve() if trust_root is not None else resolved_root
    )
    trusted = is_repo_exec_config_trusted(resolved_trust_root)
    for bin_name, extra_args in candidates:
        resolved_bin: str | None = None
        if trusted:
            for candidate in candidate_local_bin_paths(resolved_root, bin_name):
                if candidate.is_file():
                    resolved_bin = str(candidate)
                    break
        if resolved_bin is None:
            resolved_bin = shutil.which(bin_name)
        if resolved_bin:
            return ([resolved_bin, *extra_args], _derive_server_name(bin_name))

    return None


def _is_lsp_error_severity(value: Any) -> bool:
    """判断 LSP Diagnostic.severity 是否明确表示 Error（severity == 1）。"""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value == 1
    if isinstance(value, str):
        return value.strip().lower() in {"error", "err", "1"}
    return False


def _zero_based_to_one_based(value: Any) -> int:
    """将 LSP 0-based 行列坐标安全转换为 1-based 整数。"""
    if isinstance(value, bool):
        return 1
    try:
        return max(1, int(value) + 1)
    except (TypeError, ValueError):
        return 1


def _to_workspace_path_str(target_path: Path, workspace_root: Path) -> str:
    """尽量将路径转换为相对工作区的 POSIX 路径，越界则返回 POSIX 绝对路径。"""
    resolved_target = target_path.expanduser().resolve()
    resolved_root = workspace_root.expanduser().resolve()
    try:
        return resolved_target.relative_to(resolved_root).as_posix()
    except ValueError:
        return resolved_target.as_posix()


def _parse_locations(result: Any, workspace_root: Path) -> list[dict[str, Any]]:
    """统一解析 LSP Location / list[Location] / list[LocationLink] 响应。"""
    if result is None:
        return []
    entries = [result] if isinstance(result, dict) else result
    if not isinstance(entries, list):
        return []

    locations: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_uri = entry.get("targetUri") or entry.get("uri")
        range_obj = (
            entry.get("targetSelectionRange") or entry.get("targetRange") or entry.get("range")
        )
        if not raw_uri or not isinstance(range_obj, dict):
            continue
        start_obj = range_obj.get("start")
        if not isinstance(start_obj, dict):
            continue
        line = _zero_based_to_one_based(start_obj.get("line"))
        col = _zero_based_to_one_based(start_obj.get("character"))
        path_str = _to_workspace_path_str(uri_to_path(str(raw_uri)), workspace_root)
        dedup_key = (path_str, line, col)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        locations.append({"path": path_str, "line": line, "col": col})
    return locations


class LSPClient:
    """基于 stdio 的常驻 JSON-RPC 2.0 Language Server 客户端。"""

    def __init__(
        self,
        workspace_root: Path,
        command: Sequence[str],
        *,
        server_name: str = "",
        language: str = "",
    ) -> None:
        self.workspace_root = Path(workspace_root).expanduser().resolve()
        self.command = [str(part) for part in command]
        self.server_name = server_name.strip() or (
            _derive_server_name(self.command[0]) if self.command else "lsp"
        )
        self.language = language.strip().lower()
        self.last_used_at: float = time.monotonic()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._write_lock = asyncio.Lock()

        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._doc_versions: dict[str, int] = {}
        self._doc_locks: dict[str, asyncio.Lock] = {}

        self._diag_cache: dict[str, list[dict[str, Any]]] = {}
        self._diag_seq: dict[str, int] = {}
        self._diag_conditions: dict[str, asyncio.Condition] = {}

        self._initialized = False
        self._closed = False
        self._stderr_tail: list[str] = []

    @property
    def pid(self) -> int | None:
        """返回关联子进程 PID（未启动或已回收则返回 None）。"""
        return self._process.pid if self._process is not None else None

    def touch(self) -> None:
        """刷新最近活跃时间戳以供空闲回收判断。"""
        self.last_used_at = time.monotonic()

    def is_alive(self) -> bool:
        """判断常驻服务进程与读写通道是否处于可用状态。"""
        if self._closed or not self._initialized or self._process is None:
            return False
        if self._process.returncode is not None:
            return False
        if self._reader_task is not None and self._reader_task.done():
            return False
        return True

    def matches_running_loop(self) -> bool:
        """校验客户端是否绑定在当前正在运行的事件循环上。"""
        if self._loop is None:
            return False
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            return False
        return self._loop is current_loop and not self._loop.is_closed()

    @staticmethod
    def _encode_message(payload: dict[str, Any]) -> bytes:
        """将 JSON-RPC 字典编码为带 `Content-Length` 帧头的字节流。"""
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        return header + body

    @staticmethod
    async def _read_message(reader: asyncio.StreamReader) -> dict[str, Any] | None:
        """按 LSP 协议精确读取单帧消息，严格防粘包、半包与多字节截断。"""
        while True:
            content_length: int | None = None
            while True:
                line_bytes = await reader.readline()
                if not line_bytes:
                    return None
                line = line_bytes.decode("ascii", errors="replace").strip()
                if not line:
                    if content_length is not None:
                        break
                    continue
                if ":" in line:
                    key, value = line.split(":", 1)
                    if key.strip().lower() == "content-length":
                        try:
                            content_length = int(value.strip())
                        except ValueError:
                            content_length = None

            if content_length is None or content_length < 0:
                continue

            try:
                body = await reader.readexactly(content_length)
            except asyncio.IncompleteReadError:
                return None

            try:
                decoded = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                logger.debug("Ignoring malformed LSP JSON payload", exc_info=True)
                continue

            if isinstance(decoded, dict):
                return decoded

    async def _send_raw(self, payload: dict[str, Any]) -> None:
        """线程/协程安全地向服务端 stdin 发送一条 JSON-RPC 消息。"""
        proc = self._process
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise ConnectionError("LSP process is not running")
        if proc.stdin.is_closing():
            raise ConnectionError("LSP stdin is closing")

        frame = self._encode_message(payload)
        async with self._write_lock:
            if proc.stdin is None or proc.stdin.is_closing():
                raise ConnectionError("LSP stdin is closing")
            proc.stdin.write(frame)
            await proc.stdin.drain()

    async def _send_request(
        self,
        method: str,
        params: Any,
        *,
        timeout_s: float = 2.0,
    ) -> Any:
        """发送 JSON-RPC request 并等待对应 id 响应。"""
        loop = asyncio.get_running_loop()
        req_id = self._next_id
        self._next_id += 1
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = future

        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        try:
            await self._send_raw(payload)
            return await asyncio.wait_for(future, timeout=max(0.05, float(timeout_s)))
        finally:
            self._pending.pop(req_id, None)

    async def _send_notification(self, method: str, params: Any = None) -> None:
        """发送无响应要求的 JSON-RPC notification。"""
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            payload["params"] = params
        await self._send_raw(payload)

    def _fail_all_pending(self, exc: BaseException) -> None:
        """在读循环退出或客户端关闭时，立即失败所有未完成请求。"""
        for req_id, future in list(self._pending.items()):
            self._pending.pop(req_id, None)
            if not future.done():
                future.set_exception(exc)

    async def _notify_all_diag_waiters(self) -> None:
        """唤醒所有等待 publishDiagnostics 的协程，避免进程崩溃后干等超时。"""
        for cond in list(self._diag_conditions.values()):
            async with cond:
                cond.notify_all()

    def _parse_published_diagnostics(self, raw_diags: Any) -> list[dict[str, Any]]:
        """解析 `textDocument/publishDiagnostics` 列表，仅保留 Error 级别诊断。"""
        if not isinstance(raw_diags, list):
            return []
        parsed: list[dict[str, Any]] = []
        for entry in raw_diags:
            if not isinstance(entry, dict):
                continue
            if not _is_lsp_error_severity(entry.get("severity")):
                continue
            message = str(entry.get("message") or "").strip()
            if not message:
                continue
            range_obj = entry.get("range") if isinstance(entry.get("range"), dict) else {}
            start_obj = range_obj.get("start") if isinstance(range_obj.get("start"), dict) else {}
            line = _zero_based_to_one_based(start_obj.get("line"))
            col = _zero_based_to_one_based(start_obj.get("character"))
            item: dict[str, Any] = {
                "line": line,
                "col": col,
                "severity": "error",
                "message": message,
                "source": f"lsp:{self.server_name}",
            }
            code = entry.get("code")
            if code is not None and str(code).strip():
                item["code"] = str(code).strip()
            parsed.append(item)
        return parsed

    async def _handle_publish_diagnostics(self, params: Any) -> None:
        """更新规范化 URI 的诊断缓存与递增版本序号，并唤醒等待者。"""
        if not isinstance(params, dict):
            return
        raw_uri = params.get("uri")
        if not raw_uri:
            return
        norm_uri = _normalize_uri(str(raw_uri))
        parsed = self._parse_published_diagnostics(params.get("diagnostics"))
        self._diag_cache[norm_uri] = parsed
        self._diag_seq[norm_uri] = self._diag_seq.get(norm_uri, 0) + 1
        cond = self._diag_conditions.get(norm_uri)
        if cond is not None:
            async with cond:
                cond.notify_all()

    async def _reply_server_request(self, msg_id: Any, method: str, params: Any) -> None:
        """自动应答服务端发来的反向请求，防止 pyright/tsserver 等阻塞。"""
        result: Any = None
        if method == "workspace/configuration":
            items = params.get("items") if isinstance(params, dict) else None
            result = [{} for _ in items] if isinstance(items, list) else []
        elif method == "workspace/workspaceFolders":
            result = [
                {
                    "uri": path_to_uri(self.workspace_root),
                    "name": self.workspace_root.name or "workspace",
                }
            ]

        try:
            await self._send_raw({"jsonrpc": "2.0", "id": msg_id, "result": result})
        except Exception:  # noqa: BLE001
            logger.debug("Failed to reply LSP server request %s", method, exc_info=True)

    async def _reader_loop(self) -> None:
        """后台循环读取 stdout JSON-RPC 帧并分发响应、通知与反向请求。"""
        proc = self._process
        if proc is None or proc.stdout is None:
            return
        try:
            while not self._closed:
                msg = await self._read_message(proc.stdout)
                if msg is None:
                    break

                has_id = "id" in msg
                has_method = "method" in msg

                if has_id and has_method:
                    task = asyncio.create_task(
                        self._reply_server_request(msg["id"], str(msg["method"]), msg.get("params"))
                    )
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
                elif has_id:
                    req_id = msg["id"]
                    future = self._pending.pop(req_id, None)
                    if future is not None and not future.done():
                        if msg.get("error") is not None:
                            future.set_exception(LSPResponseError(msg["error"]))
                        else:
                            future.set_result(msg.get("result"))
                elif has_method:
                    method = str(msg["method"])
                    if method == "textDocument/publishDiagnostics":
                        await self._handle_publish_diagnostics(msg.get("params"))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("LSP reader loop aborted (%s)", self.server_name, exc_info=True)
        finally:
            self._closed = True
            self._fail_all_pending(ConnectionError(f"LSP server exited ({self.server_name})"))
            await self._notify_all_diag_waiters()

    async def _stderr_drain_loop(self) -> None:
        """持续排空子进程 stderr，防止管道缓冲区阻塞并保留末段错误摘要。"""
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self._stderr_tail.append(text)
                    if len(self._stderr_tail) > 20:
                        self._stderr_tail.pop(0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.debug("LSP stderr drain stopped (%s)", self.server_name, exc_info=True)

    async def start(self, *, timeout_s: float = 5.0) -> bool:
        """启动常驻语言服务器并完成 initialize / initialized 握手。"""
        if not self.command:
            return False

        self._loop = asyncio.get_running_loop()
        self._closed = False
        self._initialized = False

        try:
            self._process = await create_subprocess_exec(
                *self.command,
                cwd=str(self.workspace_root),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=build_execution_env(),
            )
        except Exception:  # noqa: BLE001
            logger.debug("Failed to spawn LSP server %s", self.command, exc_info=True)
            self._closed = True
            return False

        self._reader_task = asyncio.create_task(self._reader_loop())
        self._stderr_task = asyncio.create_task(self._stderr_drain_loop())

        root_uri = path_to_uri(self.workspace_root)
        init_params = {
            "processId": os.getpid(),
            "clientInfo": {"name": "CodeHive", "version": "0.1.0"},
            "rootUri": root_uri,
            "rootPath": str(self.workspace_root),
            "workspaceFolders": [
                {"uri": root_uri, "name": self.workspace_root.name or "workspace"}
            ],
            "capabilities": {
                "workspace": {
                    "workspaceFolders": True,
                    "configuration": True,
                },
                "textDocument": {
                    "synchronization": {
                        "dynamicRegistration": False,
                        "willSave": False,
                        "willSaveWaitUntil": False,
                        "didSave": True,
                    },
                    "publishDiagnostics": {
                        "relatedInformation": True,
                        "versionSupport": False,
                    },
                    "definition": {
                        "dynamicRegistration": False,
                        "linkSupport": True,
                    },
                    "references": {
                        "dynamicRegistration": False,
                    },
                },
            },
        }

        try:
            await self._send_request("initialize", init_params, timeout_s=timeout_s)
            await self._send_notification("initialized", {})
            self._initialized = True
            self.touch()
            return True
        except Exception:  # noqa: BLE001
            logger.debug(
                "LSP handshake failed for %s (stderr=%s)",
                self.server_name,
                " | ".join(self._stderr_tail[-5:]),
                exc_info=True,
            )
            await self.shutdown()
            return False

    async def _ensure_document_opened(
        self,
        file_path: Path,
        content: str,
        language_id: str,
    ) -> str:
        """若文档尚未打开则发送 `didOpen`，否则递增版本并发送 `didChange`+`didSave`。"""
        norm_uri = path_to_uri(file_path)
        if norm_uri not in self._doc_versions:
            self._doc_versions[norm_uri] = 1
            await self._send_notification(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "uri": norm_uri,
                        "languageId": language_id,
                        "version": 1,
                        "text": content,
                    }
                },
            )
        else:
            next_version = self._doc_versions[norm_uri] + 1
            self._doc_versions[norm_uri] = next_version
            await self._send_notification(
                "textDocument/didChange",
                {
                    "textDocument": {
                        "uri": norm_uri,
                        "version": next_version,
                    },
                    "contentChanges": [{"text": content}],
                },
            )
            await self._send_notification(
                "textDocument/didSave",
                {
                    "textDocument": {"uri": norm_uri},
                    "text": content,
                },
            )
        return norm_uri

    async def _wait_for_diag_seq(self, norm_uri: str, prev_seq: int, timeout_s: float) -> bool:
        """等待指定 URI 的诊断序号超越 `prev_seq` 或连接断开。"""
        cond = self._diag_conditions.setdefault(norm_uri, asyncio.Condition())
        async with cond:
            try:
                await asyncio.wait_for(
                    cond.wait_for(
                        lambda: self._diag_seq.get(norm_uri, 0) > prev_seq or self._closed
                    ),
                    timeout=max(0.05, float(timeout_s)),
                )
            except TimeoutError:
                return False
        return self._diag_seq.get(norm_uri, 0) > prev_seq

    async def sync_and_get_diagnostics(
        self,
        file_path: Path,
        content: str,
        language_id: str,
        *,
        timeout_s: float = 1.5,
    ) -> list[dict[str, Any]] | None:
        """同步文档内容并等待本轮更新后的 `publishDiagnostics` 结果。"""
        if not self.is_alive():
            return None

        self.touch()
        norm_uri = path_to_uri(file_path)
        doc_lock = self._doc_locks.setdefault(norm_uri, asyncio.Lock())

        async with doc_lock:
            if not self.is_alive():
                return None

            prev_seq = self._diag_seq.get(norm_uri, 0)
            try:
                await self._ensure_document_opened(file_path, content, language_id)
            except Exception:  # noqa: BLE001
                logger.debug("Failed to sync document to LSP: %s", file_path, exc_info=True)
                return None

            arrived = await self._wait_for_diag_seq(norm_uri, prev_seq, timeout_s)
            self.touch()

            if arrived:
                return list(self._diag_cache.get(norm_uri, []))

            if not self.is_alive():
                return None

            # 进程仍在运行但超时未发布新诊断：若此前收到过缓存则返回缓存，否则交由 CLI 兜底。
            if norm_uri in self._diag_cache:
                return list(self._diag_cache[norm_uri])
            return None

    async def _open_disk_if_needed(self, file_path: Path) -> str:
        """在执行 definition/references 前确保目标文件至少已打开。"""
        norm_uri = path_to_uri(file_path)
        if norm_uri not in self._doc_versions and file_path.is_file():
            lang_id = detect_language_id(file_path) or self.language or "plaintext"
            try:
                content = file_path.read_text(encoding="utf-8", errors="replace")
                await self._ensure_document_opened(file_path, content, lang_id)
            except Exception:  # noqa: BLE001
                logger.debug("Failed to pre-open %s for LSP query", file_path, exc_info=True)
        return norm_uri

    async def goto_definition(
        self,
        file_path: Path,
        line: int,
        col: int,
        *,
        timeout_s: float = 2.0,
    ) -> list[dict[str, Any]]:
        """请求 `textDocument/definition`，返回相对路径与 1-based 坐标列表。"""
        if not self.is_alive():
            return []
        self.touch()
        try:
            norm_uri = await self._open_disk_if_needed(file_path)
            result = await self._send_request(
                "textDocument/definition",
                {
                    "textDocument": {"uri": norm_uri},
                    "position": {
                        "line": max(0, int(line) - 1),
                        "character": max(0, int(col) - 1),
                    },
                },
                timeout_s=timeout_s,
            )
            self.touch()
            return _parse_locations(result, self.workspace_root)
        except Exception:  # noqa: BLE001
            logger.debug("LSP goto_definition failed for %s", file_path, exc_info=True)
            return []

    async def find_references(
        self,
        file_path: Path,
        line: int,
        col: int,
        *,
        include_declaration: bool = False,
        timeout_s: float = 2.0,
    ) -> list[dict[str, Any]]:
        """请求 `textDocument/references`，返回相对路径与 1-based 坐标列表。"""
        if not self.is_alive():
            return []
        self.touch()
        try:
            norm_uri = await self._open_disk_if_needed(file_path)
            result = await self._send_request(
                "textDocument/references",
                {
                    "textDocument": {"uri": norm_uri},
                    "position": {
                        "line": max(0, int(line) - 1),
                        "character": max(0, int(col) - 1),
                    },
                    "context": {"includeDeclaration": bool(include_declaration)},
                },
                timeout_s=timeout_s,
            )
            self.touch()
            return _parse_locations(result, self.workspace_root)
        except Exception:  # noqa: BLE001
            logger.debug("LSP find_references failed for %s", file_path, exc_info=True)
            return []

    async def shutdown(self) -> None:
        """优雅关闭常驻子进程并回收后台读写任务与管道句柄。"""
        if self._closed and self._process is None:
            return

        proc = self._process
        was_initialized = self._initialized and not self._closed
        proc_returncode = getattr(proc, "returncode", None) if proc is not None else None

        # 先尝试正常发送 LSP shutdown/exit 握手（此时读循环需保持活跃以接收响应）。
        if proc is not None and proc_returncode is None and was_initialized:
            try:
                await self._send_request("shutdown", None, timeout_s=1.0)
            except Exception:  # noqa: BLE001
                pass
            try:
                await self._send_notification("exit", None)
            except Exception:  # noqa: BLE001
                pass

        self._closed = True
        self._initialized = False
        self._fail_all_pending(ConnectionError("LSP client shut down"))
        await self._notify_all_diag_waiters()

        if proc is not None:
            proc_stdin = getattr(proc, "stdin", None)
            if proc_stdin is not None and not proc_stdin.is_closing():
                try:
                    proc_stdin.close()
                except Exception:  # noqa: BLE001
                    pass

            wait_fn = getattr(proc, "wait", None)
            if wait_fn is not None:
                if getattr(proc, "returncode", None) is None:
                    try:
                        await asyncio.wait_for(wait_fn(), timeout=1.0)
                    except TimeoutError:
                        try:
                            proc.terminate()
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            await asyncio.wait_for(wait_fn(), timeout=0.3)
                        except TimeoutError:
                            try:
                                proc.kill()
                            except Exception:  # noqa: BLE001
                                pass
                            try:
                                await wait_fn()
                            except Exception:  # noqa: BLE001
                                pass
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    try:
                        await wait_fn()
                    except Exception:  # noqa: BLE001
                        pass

        tasks_to_cancel: list[asyncio.Task[None]] = []
        for task in (self._reader_task, self._stderr_task, *list(self._bg_tasks)):
            if task is not None and not task.done():
                task.cancel()
                tasks_to_cancel.append(task)
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        self._reader_task = None
        self._stderr_task = None
        self._bg_tasks.clear()

        if proc is not None:
            transport = getattr(proc, "_transport", None)
            if transport is not None:
                try:
                    transport.close()
                except Exception:  # noqa: BLE001
                    pass
        self._process = None


class LSPManager:
    """按 `(workspace_root, language)` 复用常驻 Language Server 的进程池管理器。"""

    def __init__(self) -> None:
        self._clients: dict[tuple[str, str], LSPClient] = {}
        self._init_locks: dict[tuple[tuple[str, str], int], asyncio.Lock] = {}
        self._failure_counts: dict[tuple[str, str], int] = {}
        self._disabled_until: dict[tuple[str, str], float] = {}

    @staticmethod
    def _make_key(workspace_root: Path | str, language: str) -> tuple[str, str]:
        return (str(Path(workspace_root).expanduser().resolve()), language.strip().lower())

    def _get_lock(self, key: tuple[str, str]) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        lock_key = (key, loop_id)
        lock = self._init_locks.get(lock_key)
        if lock is None:
            lock = asyncio.Lock()
            self._init_locks[lock_key] = lock
        return lock

    def is_circuit_open(self, workspace_root: Path | str, language: str) -> bool:
        """判断指定工作区与语言是否正处于崩溃冷却熔断期。"""
        key = self._make_key(workspace_root, language)
        until = self._disabled_until.get(key)
        if until is None:
            return False
        if time.monotonic() >= until:
            self._disabled_until.pop(key, None)
            self._failure_counts.pop(key, None)
            return False
        return True

    def _record_failure(self, key: tuple[str, str]) -> None:
        count = self._failure_counts.get(key, 0) + 1
        self._failure_counts[key] = count
        if count >= _MAX_FAILURE_ATTEMPTS:
            self._disabled_until[key] = time.monotonic() + _CIRCUIT_COOLDOWN_S
            logger.warning(
                "LSP circuit opened for workspace=%s language=%s after %d failures",
                key[0],
                key[1],
                count,
            )

    def _reset_failure(self, key: tuple[str, str]) -> None:
        self._failure_counts.pop(key, None)
        self._disabled_until.pop(key, None)

    async def _retire_client(self, key: tuple[str, str], client: LSPClient) -> None:
        if self._clients.get(key) is client:
            self._clients.pop(key, None)
        if client.matches_running_loop():
            await client.shutdown()

    async def _get_or_start_client(
        self,
        workspace_root: Path,
        language: str,
        *,
        trust_root: Path | None = None,
    ) -> LSPClient | None:
        resolved_root = Path(workspace_root).expanduser().resolve()
        key = self._make_key(resolved_root, language)

        if self.is_circuit_open(resolved_root, language):
            return None

        # 顺带清理本事件循环中超时的空闲常驻进程，避免长期泄漏。
        idle_limit = float(getattr(settings, "lsp_idle_timeout_s", 300.0))
        if idle_limit > 0:
            await self.cleanup_idle(idle_timeout_s=idle_limit, exclude_key=key)

        lock = self._get_lock(key)
        async with lock:
            if self.is_circuit_open(resolved_root, language):
                return None

            existing = self._clients.get(key)
            if existing is not None:
                if existing.matches_running_loop() and existing.is_alive():
                    existing.touch()
                    return existing
                # 曾存活的常驻进程意外退出，记一次失败后清理旧实例。
                was_dead_in_loop = existing.matches_running_loop() and not existing.is_alive()
                await self._retire_client(key, existing)
                if was_dead_in_loop:
                    self._record_failure(key)
                    if self.is_circuit_open(resolved_root, language):
                        return None

            cmd_info = resolve_server_command(resolved_root, language, trust_root=trust_root)
            if cmd_info is None:
                return None

            argv, server_name = cmd_info
            client = LSPClient(
                resolved_root,
                argv,
                server_name=server_name,
                language=language,
            )
            started = await client.start()
            if not started:
                self._record_failure(key)
                return None

            self._clients[key] = client
            return client

    async def collect_diagnostics(
        self,
        workspace_root: Path,
        file_path: Path,
        content: str,
        *,
        timeout_s: float = 1.5,
        trust_root: Path | None = None,
    ) -> list[dict[str, Any]] | None:
        """同步文档并采集常驻 LSP 发布的 Error 诊断；不可用或崩溃时返回 `None`。"""
        language = detect_language(file_path)
        language_id = detect_language_id(file_path)
        if language is None or language_id is None:
            return None

        resolved_root = Path(workspace_root).expanduser().resolve()
        resolved_file = Path(file_path).expanduser().resolve()
        key = self._make_key(resolved_root, language)

        client = await self._get_or_start_client(resolved_root, language, trust_root=trust_root)
        if client is None:
            return None

        diags = await client.sync_and_get_diagnostics(
            resolved_file,
            content,
            language_id,
            timeout_s=timeout_s,
        )
        if diags is None:
            if not client.is_alive():
                await self._retire_client(key, client)
                self._record_failure(key)
            return None

        self._reset_failure(key)
        return diags

    async def goto_definition(
        self,
        workspace_root: Path,
        file_path: Path,
        line: int,
        col: int,
        *,
        timeout_s: float = 2.0,
        trust_root: Path | None = None,
    ) -> list[dict[str, Any]]:
        """通过常驻 LSP 查询符号定义位置列表。"""
        language = detect_language(file_path)
        if language is None:
            return []
        resolved_root = Path(workspace_root).expanduser().resolve()
        resolved_file = Path(file_path).expanduser().resolve()
        key = self._make_key(resolved_root, language)

        client = await self._get_or_start_client(resolved_root, language, trust_root=trust_root)
        if client is None:
            return []

        locs = await client.goto_definition(resolved_file, line, col, timeout_s=timeout_s)
        if not client.is_alive():
            await self._retire_client(key, client)
            self._record_failure(key)
        return locs

    async def find_references(
        self,
        workspace_root: Path,
        file_path: Path,
        line: int,
        col: int,
        *,
        include_declaration: bool = False,
        timeout_s: float = 2.0,
        trust_root: Path | None = None,
    ) -> list[dict[str, Any]]:
        """通过常驻 LSP 查询符号全部引用位置列表。"""
        language = detect_language(file_path)
        if language is None:
            return []
        resolved_root = Path(workspace_root).expanduser().resolve()
        resolved_file = Path(file_path).expanduser().resolve()
        key = self._make_key(resolved_root, language)

        client = await self._get_or_start_client(resolved_root, language, trust_root=trust_root)
        if client is None:
            return []

        locs = await client.find_references(
            resolved_file,
            line,
            col,
            include_declaration=include_declaration,
            timeout_s=timeout_s,
        )
        if not client.is_alive():
            await self._retire_client(key, client)
            self._record_failure(key)
        return locs

    async def cleanup_idle(
        self,
        idle_timeout_s: float | None = None,
        *,
        exclude_key: tuple[str, str] | None = None,
    ) -> int:
        """回收空闲超过阈值的常驻 LSP 进程，返回被关闭的实例数。"""
        timeout = (
            float(settings.lsp_idle_timeout_s) if idle_timeout_s is None else float(idle_timeout_s)
        )
        now = time.monotonic()
        to_close: list[tuple[tuple[str, str], LSPClient]] = []
        for key, client in list(self._clients.items()):
            if exclude_key is not None and key == exclude_key:
                continue
            if not client.matches_running_loop():
                self._clients.pop(key, None)
                continue
            if not client.is_alive() or (now - client.last_used_at) >= timeout:
                to_close.append((key, client))

        for key, client in to_close:
            await self._retire_client(key, client)
        return len(to_close)

    async def shutdown_workspace(self, workspace_root: Path | str) -> int:
        """关闭指定工作区下的全部 LSP 进程并重置其状态。"""
        root_str = str(Path(workspace_root).expanduser().resolve())
        targets = [
            (key, client) for key, client in list(self._clients.items()) if key[0] == root_str
        ]
        for key, client in targets:
            await self._retire_client(key, client)

        for key in list(self._failure_counts.keys()):
            if key[0] == root_str:
                self._failure_counts.pop(key, None)
        for key in list(self._disabled_until.keys()):
            if key[0] == root_str:
                self._disabled_until.pop(key, None)
        return len(targets)

    async def shutdown_all(self) -> int:
        """关闭进程池中所有活跃的 LSP 进程并清空缓存。"""
        targets = list(self._clients.items())
        self._clients.clear()
        closed_count = 0
        for _key, client in targets:
            if client.matches_running_loop():
                await client.shutdown()
                closed_count += 1
        self._failure_counts.clear()
        self._disabled_until.clear()
        self._init_locks.clear()
        return closed_count


_LSP_MANAGER: LSPManager | None = None


def get_lsp_manager() -> LSPManager:
    """获取全局单例 `LSPManager` 进程池实例。"""
    global _LSP_MANAGER
    if _LSP_MANAGER is None:
        _LSP_MANAGER = LSPManager()
    return _LSP_MANAGER


async def reset_lsp_manager() -> None:
    """关闭全部常驻 LSP 进程并重置全局单例（主要供测试清理使用）。"""
    global _LSP_MANAGER
    if _LSP_MANAGER is not None:
        await _LSP_MANAGER.shutdown_all()
    _LSP_MANAGER = None

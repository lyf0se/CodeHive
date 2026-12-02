"""毫秒级代码静态诊断（L1 AST/JSON + 常驻 LSP 跨文件语义 + 轻量单文件 CLI Linter）。

在模型编辑文件后立即自动执行：
1. 同步 AST / JSON 语法诊断（零进程开销）；
2. 语法通过时，优先通过常驻 LSP（`LSPManager`）获取跨文件语义诊断；
3. 按需补充轻量单文件 CLI 检查器（ruff / eslint，或在无 LSP 时回退 pyright），
   抽取高信噪比 Error 级诊断反馈给模型，引导其在当前轮次自愈修复。
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.agent.tools.lsp_client import get_lsp_manager
from app.core.config import settings
from app.core.security import is_repo_exec_config_trusted
from app.agent.sandbox.execution import build_execution_env

logger = logging.getLogger(__name__)

_MAX_CLI_DIAGNOSTICS = 10
_LIGHTWEIGHT_CLI_TOOLS = frozenset({"ruff", "eslint"})
_WORKSPACE_MARKERS = (".venv", "node_modules", ".git", "pyproject.toml", "package.json")

# 缓存按 (resolved_root_str, tool_name) 探测到的 CLI 可执行文件路径；
# 值为 None 表示该工作区明确无可用工具，避免每次编辑重复扫描 PATH。
_TOOL_BIN_CACHE: dict[tuple[str, str], str | None] = {}

_EXT_TOOL_PRIORITY: dict[str, tuple[str, ...]] = {
    ".py": ("ruff", "pyright"),
    ".ts": ("eslint",),
    ".tsx": ("eslint",),
    ".js": ("eslint",),
    ".jsx": ("eslint",),
}


def clear_diagnostics_cache() -> None:
    """清空 CLI 工具探测缓存（主要供测试隔离清理使用）。"""
    _TOOL_BIN_CACHE.clear()


def _infer_workspace_root(file_path: Path) -> Path:
    """当调用方未显式传 root 时，从目标文件所在目录向上推断工作区根目录。"""
    start_dir = file_path if file_path.is_dir() else file_path.parent
    for candidate in (start_dir, *start_dir.parents):
        if any((candidate / marker).exists() for marker in _WORKSPACE_MARKERS):
            return candidate.resolve()
    return Path.cwd().resolve()


def _candidate_tool_paths(workspace_root: Path, tool_name: str) -> list[Path]:
    """按优先级生成工作区本地虚拟环境与前端依赖中的可执行文件候选路径。"""
    venv_scripts = workspace_root / ".venv" / "Scripts"
    venv_bin = workspace_root / ".venv" / "bin"
    node_bin = workspace_root / "node_modules" / ".bin"
    candidates: list[Path] = [
        venv_scripts / f"{tool_name}.exe",
        venv_scripts / f"{tool_name}.cmd",
        venv_scripts / tool_name,
        venv_bin / tool_name,
    ]
    if os.name == "nt":
        candidates.extend(
            [
                node_bin / f"{tool_name}.cmd",
                node_bin / f"{tool_name}.exe",
                node_bin / tool_name,
            ]
        )
    else:
        candidates.extend(
            [
                node_bin / tool_name,
                node_bin / f"{tool_name}.cmd",
                node_bin / f"{tool_name}.exe",
            ]
        )
    return candidates


def resolve_diagnostic_tool(
    tool_name: str,
    *,
    root: Path | None = None,
    trust_root: Path | None = None,
) -> str | None:
    """按工作区根目录探测并缓存单文件诊断工具路径。

    工作区内的 `.venv`/`node_modules` 二进制等价于仓库自带代码，只有在该
    工作区（Worktree 会话下按主仓 ``trust_root``）被操作员信任后才会被采用；
    否则一律回落到 PATH（审计发现：未信任仓库可通过伪造 ruff/pyright 在宿主执行）。
    """
    workspace_root = Path(root).expanduser().resolve() if root is not None else Path.cwd().resolve()
    resolved_trust_root = (
        Path(trust_root).expanduser().resolve() if trust_root is not None else workspace_root
    )
    trusted = is_repo_exec_config_trusted(resolved_trust_root)
    cache_key = (str(workspace_root), str(resolved_trust_root), tool_name, trusted)
    if cache_key in _TOOL_BIN_CACHE:
        return _TOOL_BIN_CACHE[cache_key]

    resolved: str | None = None
    if trusted:
        for candidate in _candidate_tool_paths(workspace_root, tool_name):
            if candidate.is_file():
                resolved = str(candidate)
                break

    if resolved is None:
        resolved = shutil.which(tool_name)

    _TOOL_BIN_CACHE[cache_key] = resolved
    return resolved


def _positive_int(value: Any, default: int = 1) -> int:
    """将位置行号或列号规范化为至少为 1 的整数。"""
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed >= 1 else default


def _is_error_severity(value: Any, *, default_if_missing: bool) -> bool:
    """判断诊断条目的 severity 是否属于 Error 级别。"""
    if value is None:
        return default_if_missing
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value == 2
    normalized = str(value).strip().lower()
    return normalized in {"error", "err", "2"}


def _build_diag_item(
    *,
    line: int,
    col: int,
    message: str,
    source: str,
    code: Any = None,
) -> dict[str, Any]:
    """构造统一结构的 Error 诊断字典。"""
    item: dict[str, Any] = {
        "line": line,
        "col": col,
        "severity": "error",
        "message": message,
        "source": source,
    }
    if code is not None and str(code).strip():
        item["code"] = str(code).strip()
    return item


def _parse_ruff_json(stdout_text: str) -> list[dict[str, Any]]:
    """解析 ruff `--output-format json` 输出，仅保留 Error 级诊断。"""
    payload = json.loads(stdout_text)
    if not isinstance(payload, list):
        return []
    diagnostics: list[dict[str, Any]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        # 新版 ruff 输出带 severity 字段，旧版/精简输出可能省略该字段；仅显式非 error 时过滤。
        if not _is_error_severity(entry.get("severity"), default_if_missing=True):
            continue
        location = entry.get("location") if isinstance(entry.get("location"), dict) else {}
        line = _positive_int(location.get("row") or entry.get("line") or entry.get("row"))
        col = _positive_int(location.get("column") or entry.get("col") or entry.get("column"))
        message = str(entry.get("message") or "").strip()
        if not message:
            continue
        diagnostics.append(
            _build_diag_item(
                line=line,
                col=col,
                message=message,
                source="ruff",
                code=entry.get("code"),
            )
        )
    return diagnostics


def _parse_pyright_json(stdout_text: str) -> list[dict[str, Any]]:
    """解析 pyright `--outputjson` 输出，提取 generalDiagnostics 中的 error。"""
    payload = json.loads(stdout_text)
    if not isinstance(payload, dict):
        return []
    raw_diags = payload.get("generalDiagnostics")
    if not isinstance(raw_diags, list):
        return []
    diagnostics: list[dict[str, Any]] = []
    for entry in raw_diags:
        if not isinstance(entry, dict):
            continue
        if not _is_error_severity(entry.get("severity"), default_if_missing=False):
            continue
        range_obj = entry.get("range") if isinstance(entry.get("range"), dict) else {}
        start_obj = range_obj.get("start") if isinstance(range_obj.get("start"), dict) else {}
        # Pyright range.start 使用 0-based 坐标，需要统一转换为 1-based。
        if "line" in start_obj and not isinstance(start_obj["line"], bool):
            try:
                line = max(1, int(start_obj["line"]) + 1)
            except (TypeError, ValueError):
                line = 1
        else:
            line = _positive_int(entry.get("line"))
        if "character" in start_obj and not isinstance(start_obj["character"], bool):
            try:
                col = max(1, int(start_obj["character"]) + 1)
            except (TypeError, ValueError):
                col = 1
        else:
            col = _positive_int(entry.get("col") or entry.get("column"))
        message = str(entry.get("message") or "").strip()
        if not message:
            continue
        diagnostics.append(
            _build_diag_item(
                line=line,
                col=col,
                message=message,
                source="pyright",
                code=entry.get("rule") or entry.get("code"),
            )
        )
    return diagnostics


def _parse_eslint_json(stdout_text: str) -> list[dict[str, Any]]:
    """解析 eslint `--format json` 输出，仅保留 severity == 2 的错误诊断。"""
    payload = json.loads(stdout_text)
    if not isinstance(payload, list):
        return []
    diagnostics: list[dict[str, Any]] = []
    for file_entry in payload:
        if not isinstance(file_entry, dict):
            continue
        messages = file_entry.get("messages")
        if not isinstance(messages, list):
            continue
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if not _is_error_severity(msg.get("severity"), default_if_missing=False):
                continue
            message = str(msg.get("message") or "").strip()
            if not message:
                continue
            diagnostics.append(
                _build_diag_item(
                    line=_positive_int(msg.get("line")),
                    col=_positive_int(msg.get("column") or msg.get("col")),
                    message=message,
                    source="eslint",
                    code=msg.get("ruleId") or msg.get("code"),
                )
            )
    return diagnostics


_CLI_RUNNERS: dict[
    str, tuple[Callable[[str, str], list[str]], Callable[[str], list[dict[str, Any]]]]
] = {
    "ruff": (
        lambda bin_path, file_path: [
            bin_path,
            "check",
            "--output-format",
            "json",
            "--no-fix",
            file_path,
        ],
        _parse_ruff_json,
    ),
    "pyright": (
        lambda bin_path, file_path: [bin_path, "--outputjson", file_path],
        _parse_pyright_json,
    ),
    "eslint": (
        lambda bin_path, file_path: [bin_path, "--format", "json", "--no-color", file_path],
        _parse_eslint_json,
    ),
}


async def _run_cli_tool(argv: list[str], *, cwd: Path, timeout_s: float) -> str | None:
    """安全运行单文件 CLI 检查工具，超时或任何系统异常均静默返回 None。"""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=build_execution_env(),
        )
    except Exception:  # noqa: BLE001
        logger.debug("CLI diagnostic tool failed to start: %s", argv[0], exc_info=True)
        return None

    try:
        stdout_bytes, _stderr_bytes = await asyncio.wait_for(
            process.communicate(),
            timeout=max(0.1, float(timeout_s)),
        )
    except TimeoutError:
        try:
            process.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            await process.communicate()
        except Exception:  # noqa: BLE001
            pass
        logger.debug("CLI diagnostic tool timed out after %.2fs: %s", timeout_s, argv[0])
        return None
    except Exception:  # noqa: BLE001
        logger.debug("CLI diagnostic tool failed during wait: %s", argv[0], exc_info=True)
        return None

    if not stdout_bytes:
        return None
    return stdout_bytes.decode("utf-8", errors="replace")


def check_file_diagnostics(path: Path | str, content: str) -> list[dict[str, Any]]:
    """对给定文件内容执行快速静态语法诊断。

    返回诊断项列表，每一项包含 line, col, severity, message, source。
    执行过程绝不外抛异常。
    """
    path_obj = Path(path)
    suffix = path_obj.suffix.lower()
    diagnostics: list[dict[str, Any]] = []

    if suffix == ".py":
        try:
            ast.parse(content, filename=path_obj.as_posix())
        except SyntaxError as exc:
            diagnostics.append(
                {
                    "line": exc.lineno or 1,
                    "col": exc.offset or 1,
                    "severity": "error",
                    "message": f"SyntaxError: {exc.msg}",
                    "source": "ast",
                    "text": (exc.text or "").strip(),
                }
            )
        except Exception as exc:  # noqa: BLE001
            diagnostics.append(
                {
                    "line": 1,
                    "col": 1,
                    "severity": "error",
                    "message": f"ParseError: {type(exc).__name__}: {exc}",
                    "source": "ast",
                }
            )

    elif suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            diagnostics.append(
                {
                    "line": exc.lineno,
                    "col": exc.colno,
                    "severity": "error",
                    "message": f"JSONDecodeError: {exc.msg}",
                    "source": "json",
                }
            )

    return diagnostics


def _merge_diagnostics(
    primary: list[dict[str, Any]],
    secondary: list[dict[str, Any]],
    *,
    limit: int = _MAX_CLI_DIAGNOSTICS,
) -> list[dict[str, Any]]:
    """合并两组 Error 诊断并按 `(line, message)` 去重，保留前置顺序并截断至上限。"""
    merged: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for item in (*primary, *secondary):
        line_num = _positive_int(item.get("line"))
        msg_text = str(item.get("message") or "").strip()
        dedup_key = (line_num, msg_text)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


async def _collect_cli_diagnostics(
    target_path: Path,
    *,
    workspace_root: Path,
    trust_root: Path | None = None,
    timeout_s: float,
    lightweight_only: bool = False,
) -> list[dict[str, Any]]:
    """按优先级探测并运行单个可用 CLI 诊断工具。"""
    candidate_tools = _EXT_TOOL_PRIORITY.get(target_path.suffix.lower())
    if not candidate_tools:
        return []

    if lightweight_only:
        candidate_tools = tuple(t for t in candidate_tools if t in _LIGHTWEIGHT_CLI_TOOLS)
        if not candidate_tools:
            return []

    for tool_name in candidate_tools:
        bin_path = resolve_diagnostic_tool(
            tool_name, root=workspace_root, trust_root=trust_root
        )
        if bin_path is None:
            continue
        runner = _CLI_RUNNERS.get(tool_name)
        if runner is None:
            continue
        argv_builder, parser = runner
        stdout_text = await _run_cli_tool(
            argv_builder(bin_path, str(target_path)),
            cwd=workspace_root,
            timeout_s=timeout_s,
        )
        if not stdout_text or not stdout_text.strip():
            return []
        try:
            parsed = parser(stdout_text)
        except (json.JSONDecodeError, ValueError, TypeError):
            logger.debug("Failed to parse %s JSON output", tool_name, exc_info=True)
            return []
        return parsed[:_MAX_CLI_DIAGNOSTICS]

    return []


async def check_file_diagnostics_async(
    path: Path | str,
    content: str,
    *,
    root: Path | None = None,
    trust_root: Path | None = None,
    timeout_s: float = 2.5,
    enable_cli: bool = True,
    enable_lsp: bool | None = None,
) -> list[dict[str, Any]]:
    """三段式自动静态诊断：语法检查 -> 常驻 LSP 跨文件语义 -> 轻量 CLI 检查器。

    1. 语法错误直接短路返回，不消耗外部进程开销；
    2. 仅当目标真实文件存在于磁盘时触发 LSP/CLI；
    3. 若常驻 LSP 可用则以其诊断为前置结果，并按需补充轻量 CLI（ruff/eslint）去重合并；
       若 LSP 不可用、超时或崩溃，平滑回退至原有单文件 CLI 诊断逻辑；
    4. 最多保留 10 条高信噪比 Error 级诊断；工具缺失、超时或输出异常均静默返回 `[]`。
    """
    try:
        syntax_diags = check_file_diagnostics(path, content)
        if syntax_diags:
            return syntax_diags[:_MAX_CLI_DIAGNOSTICS]

        raw_path = Path(path).expanduser()
        if root is not None:
            workspace_root = Path(root).expanduser().resolve()
            target_path = (
                raw_path.resolve()
                if raw_path.is_absolute()
                else (workspace_root / raw_path).resolve()
            )
        else:
            target_path = (
                raw_path.resolve() if raw_path.is_absolute() else (Path.cwd() / raw_path).resolve()
            )
            workspace_root = _infer_workspace_root(target_path)

        if not target_path.is_file():
            return []

        use_lsp = settings.lsp_enabled if enable_lsp is None else bool(enable_lsp)
        lsp_diags: list[dict[str, Any]] | None = None
        if use_lsp:
            lsp_diags = await get_lsp_manager().collect_diagnostics(
                workspace_root,
                target_path,
                content,
                timeout_s=min(float(timeout_s), 1.5),
                trust_root=trust_root,
            )

        if not enable_cli:
            return (lsp_diags or [])[:_MAX_CLI_DIAGNOSTICS]

        cli_diags = await _collect_cli_diagnostics(
            target_path,
            workspace_root=workspace_root,
            trust_root=trust_root,
            timeout_s=timeout_s,
            lightweight_only=lsp_diags is not None,
        )

        if lsp_diags is not None:
            return _merge_diagnostics(lsp_diags, cli_diags, limit=_MAX_CLI_DIAGNOSTICS)

        return cli_diags[:_MAX_CLI_DIAGNOSTICS]
    except Exception:  # noqa: BLE001
        logger.debug("Unexpected diagnostics failure for %s", path, exc_info=True)
        return []

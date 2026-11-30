"""代码知识库与工作区搜索/补丁扩展（KBToolsExtension）。

能力：
1. 注册只读浏览与搜索工具：``list_dir``、``glob``、``grep``、``explore_code``、``search_code``；
2. 注册结构化补丁工具：``apply_patch``（支持 Unified Diff 与 Star Patch 原子落盘）；
3. ``explore_code`` 自动将已展示源码文件写入会话读前锁，避免随后 ``edit_file`` 重复读取；
4. 写操作（``write_file`` / ``edit_file`` / ``apply_patch``）成功后自动同步热层图谱并标记冷层增量索引脏文件。
"""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.ai.types import ToolCallBlock, ToolResultBlock
from app.core.db import SessionLocal
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    is_write_protected_relative_path,
    redact_secrets,
    resolve_within,
    should_ignore_path,
)
from app.kb.explore import explore as kb_explore
from app.kb.freshness import IndexedFile, check_files as kb_check_files
from app.kb.hot_graph import get_hot_graph, get_index_scheduler
from app.kb.patch import PatchError, apply_patch as apply_unified_patch, strip_code_fence
from app.kb.retrieval import hybrid_search, pack_context, rerank_preferred

from .approval import extract_write_paths
from .guard_ext import record_file_read

logger = logging.getLogger(__name__)

_MAX_DIR_ENTRIES = 200
_MAX_EXPLORE_CHARS = 30_000
_MAX_GREP_FILE_BYTES = 1_000_000


def _resolve_root(ctx: ExtensionContext) -> Path:
    return Path(ctx.workspace_root).resolve()


def _rel_posix(root: Path, target: Path) -> str:
    rel = target.relative_to(root.resolve()).as_posix()
    return "." if not rel else rel


def _is_ignored_or_sensitive(root: Path, item: Path) -> bool:
    rel = _rel_posix(root, item)
    if rel == ".":
        return False
    if is_sensitive_relative_path(rel):
        return True
    parts = [p for p in rel.split("/") if p]
    for idx, part in enumerate(parts):
        is_dir = idx < len(parts) - 1 or item.is_dir()
        suffix = "" if is_dir else Path(part).suffix.lower()
        if should_ignore_path(part, suffix=suffix, is_dir=is_dir):
            return True
    return False


@asynccontextmanager
async def _maybe_db_session(ctx: ExtensionContext):
    if ctx.db is not None:
        yield ctx.db
        return
    async with SessionLocal() as session:
        yield session


async def _exec_list_dir(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        target = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    rel = _rel_posix(root, target)
    if not target.exists():
        return ToolExecutionResult.error_json(f"directory not found: {rel}")
    if target.is_file():
        return ToolExecutionResult.error_json(
            f"path is a file, not a directory: {rel}. Use read_file instead."
        )

    depth = max(1, min(int(args.get("depth") or 1), 4))
    entries: list[dict[str, str]] = []
    truncated = False

    def _walk(curr: Path, curr_depth: int, prefix: str) -> None:
        nonlocal truncated
        if curr_depth > depth or truncated:
            return
        try:
            children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            if _is_ignored_or_sensitive(root, child):
                continue
            display = f"{prefix}/{child.name}" if prefix else child.name
            is_dir = child.is_dir()
            entries.append({"name": display, "type": "dir" if is_dir else "file"})
            if len(entries) >= _MAX_DIR_ENTRIES:
                truncated = True
                return
            if is_dir and curr_depth < depth:
                _walk(child, curr_depth + 1, display)

    _walk(target, 1, "")
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "path": rel,
            "depth": depth,
            "entries": entries,
            "count": len(entries),
            "truncated": truncated,
        }
    )


async def _exec_glob(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return ToolExecutionResult.error_json("pattern is required")
    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        base = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not base.is_dir():
        return ToolExecutionResult.error_json(f"directory not found: {_rel_posix(root, base)}")

    max_results = max(1, min(int(args.get("max_results") or 100), 300))
    files: list[str] = []
    truncated = False
    try:
        iterator = base.glob(pattern)
    except ValueError as exc:
        return ToolExecutionResult.error_json(f"invalid glob pattern: {exc}")

    for match in sorted(iterator, key=lambda p: p.as_posix()):
        if not match.is_file():
            continue
        try:
            resolved = match.resolve()
        except OSError:
            continue
        if resolved != root and root not in resolved.parents:
            continue
        if _is_ignored_or_sensitive(root, resolved):
            continue
        files.append(_rel_posix(root, resolved))
        if len(files) >= max_results:
            truncated = True
            break

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "pattern": pattern,
            "files": files,
            "count": len(files),
            "truncated": truncated,
        }
    )


async def _exec_grep(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return ToolExecutionResult.error_json("pattern is required")
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return ToolExecutionResult.error_json(f"invalid regex pattern: {exc}")

    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        target = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    max_results = max(1, min(int(args.get("max_results") or 50), 200))
    include_glob = str(args.get("include") or "").strip()

    if not target.exists():
        return ToolExecutionResult.error_json(f"path not found: {_rel_posix(root, target)}")

    if target.is_file():
        rel = _rel_posix(root, target)
        if is_sensitive_relative_path(rel):
            return ToolExecutionResult.ok_json(
                {"ok": True, "pattern": pattern, "matches": [], "truncated": False}
            )
        candidates = [target]
    else:
        candidates = sorted(
            (p for p in target.rglob(include_glob or "*") if p.is_file()),
            key=lambda p: p.as_posix(),
        )

    matches: list[dict[str, Any]] = []
    truncated = False

    for file_path in candidates:
        if _is_ignored_or_sensitive(root, file_path):
            continue
        try:
            if file_path.stat().st_size > _MAX_GREP_FILE_BYTES:
                continue
            raw = file_path.read_bytes()
        except OSError:
            continue
        if is_binary_bytes(raw):
            continue
        rel = _rel_posix(root, file_path)
        for lineno, line in enumerate(
            raw.decode("utf-8", errors="replace").splitlines(), start=1
        ):
            if regex.search(line):
                matches.append(
                    {
                        "path": rel,
                        "line": lineno,
                        "text": redact_secrets(line[:400]),
                    }
                )
                if len(matches) >= max_results:
                    truncated = True
                    break
        if truncated:
            break

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "pattern": pattern,
            "matches": matches,
            "count": len(matches),
            "truncated": truncated,
        }
    )


async def _exec_explore_code(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    root = _resolve_root(ctx)
    query = str(args.get("query") or "").strip()
    raw_symbols = args.get("symbols") or []
    symbols = [str(s).strip() for s in raw_symbols if str(s).strip()] if isinstance(raw_symbols, list) else []
    path = str(args.get("path") or "").strip() or None
    depth = max(0, min(int(args.get("depth") if args.get("depth") is not None else 1), 3))

    if ctx.index_job_id is not None:
        try:
            async with _maybe_db_session(ctx) as session:
                res = await kb_explore(
                    session,
                    ctx.index_job_id,
                    root,
                    query=query,
                    symbols=symbols,
                    path=path,
                    depth=depth,
                )
            session_key = ctx.conversation_id or "default"
            for cit in res.citations:
                cpath = str(cit.get("path") or "").strip()
                if not cpath or is_sensitive_relative_path(cpath):
                    continue
                try:
                    target = resolve_within(root, cpath)
                    if target.is_file():
                        record_file_read(session_key, cpath, mtime_ns=target.stat().st_mtime_ns)
                except (PathEscapeError, OSError, ValueError):
                    pass

            context_text = res.context[:_MAX_EXPLORE_CHARS]
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "found": res.found,
                    "context": context_text,
                    "citations": res.citations,
                    "anchors": len(res.citations),
                },
                details={"citations": list(res.citations), "found": res.found},
                max_chars=_MAX_EXPLORE_CHARS + 2000,
            )
        except Exception as exc:
            logger.debug("explore_code db lookup failed, falling back to hot graph: %s", exc)

    # 无数据库索引时退化为 HotGraphOverlay 内存符号检索
    hot = get_hot_graph()
    terms = list(symbols)
    if query and not terms:
        terms.append(query)
    hits: list[dict[str, Any]] = []
    for term in terms[:5]:
        for sym in hot.lookup_symbols(root, term, limit=8):
            hits.append(
                {
                    "path": sym.path,
                    "name": sym.qualified_name or sym.name,
                    "kind": sym.kind,
                    "start_line": sym.start_line,
                    "end_line": sym.end_line,
                }
            )
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "found": bool(hits),
            "mode": "hot_graph",
            "hits": hits,
            "context": "\n".join(
                f"{h['path']}:{h['start_line']}-{h['end_line']} {h['kind']} {h['name']}"
                for h in hits
            ),
        },
        details={"citations": []},
    )


async def _exec_search_code(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolExecutionResult.error_json("query is required")
    if ctx.index_job_id is None:
        return ToolExecutionResult.error_json("workspace has no active index")

    root = _resolve_root(ctx)
    top_k = max(1, min(int(args.get("top_k") or 8), 20))
    async with _maybe_db_session(ctx) as session:
        hits = await hybrid_search(
            session,
            ctx.index_job_id,
            query,
            top_k=top_k,
            rerank=rerank_preferred(),
        )
    indexed_files = [
        IndexedFile(
            path=h.path,
            size_bytes=0,
            content_hash=getattr(h, "content_hash", "") or "",
        )
        for h in hits
        if getattr(h, "content_hash", "")
    ]
    report = await kb_check_files(root, indexed_files) if indexed_files else None
    citations = [
        {
            "path": h.path,
            "start_line": h.start_line,
            "end_line": h.end_line,
            "score": round(float(h.score), 4),
            "symbol_name": h.symbol_name,
        }
        for h in hits
    ]
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "query": query,
            "hits": [h.to_dict() for h in hits],
            "context": pack_context(hits) if hits else "",
            "freshness_notice": report.notice() if report else "",
            "citations": citations,
        },
        details={"citations": citations},
    )


def _apply_star_patch_files(root: Path, patch_text: str) -> list[str]:
    """解析并原子应用 ``*** Begin Patch`` 风格补丁，写前全量校验路径与敏感保护。"""
    lines = patch_text.splitlines()
    ops: list[tuple[str, str, list[str]]] = []
    curr_kind: str | None = None
    curr_path: str | None = None
    curr_body: list[str] = []

    def _flush() -> None:
        nonlocal curr_kind, curr_path, curr_body
        if curr_kind and curr_path:
            ops.append((curr_kind, curr_path, list(curr_body)))
        curr_kind, curr_path, curr_body = None, None, []

    for line in lines:
        if line.startswith("*** Begin Patch") or line.startswith("*** End Patch"):
            continue
        if line.startswith("*** Add File:"):
            _flush()
            curr_kind = "add"
            curr_path = line.split(":", 1)[1].strip()
        elif line.startswith("*** Update File:"):
            _flush()
            curr_kind = "update"
            curr_path = line.split(":", 1)[1].strip()
        elif line.startswith("*** Delete File:"):
            _flush()
            curr_kind = "delete"
            curr_path = line.split(":", 1)[1].strip()
        elif curr_kind is not None:
            curr_body.append(line)
    _flush()

    if not ops:
        raise PatchError("empty patch")

    staged: list[tuple[str, Path, str | None]] = []
    touched: list[str] = []

    for kind, raw_path, body in ops:
        target = resolve_within(root, raw_path)
        rel = target.relative_to(root.resolve()).as_posix()
        if is_sensitive_relative_path(rel) or is_write_protected_relative_path(rel):
            raise PermissionError(f"path is protected from write: {rel}")

        if kind == "add":
            if target.exists():
                raise PatchError(f"new file target already exists: {rel}")
            new_lines = [ln[1:] if ln.startswith("+") else ln for ln in body]
            text = "\n".join(new_lines) + ("\n" if new_lines else "")
            staged.append(("write", target, text))
        elif kind == "delete":
            if not target.is_file():
                raise PatchError(f"delete target does not exist: {rel}")
            staged.append(("delete", target, None))
        else:
            if not target.is_file():
                raise PatchError(f"update target does not exist: {rel}")
            original = target.read_text(encoding="utf-8", errors="replace").splitlines()
            # 支持基于 +/-/空格 的块替换或全行更新
            old_seg = [ln[1:] for ln in body if ln.startswith(("-", " "))]
            new_seg = [ln[1:] for ln in body if ln.startswith(("+", " "))]
            if old_seg:
                orig_joined = "\n".join(original)
                old_joined = "\n".join(old_seg)
                new_joined = "\n".join(new_seg)
                if old_joined not in orig_joined:
                    raise PatchError(f"patch hunk mismatch in {rel}")
                updated_text = orig_joined.replace(old_joined, new_joined, 1) + "\n"
            else:
                add_lines = [ln[1:] if ln.startswith("+") else ln for ln in body if ln]
                updated_text = "\n".join(original + add_lines) + "\n"
            staged.append(("write", target, updated_text))
        if rel not in touched:
            touched.append(rel)

    for action, target, content in staged:
        if action == "delete":
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content or "", encoding="utf-8", newline="\n")
    return touched


async def _exec_apply_patch(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    raw_patch = str(args.get("patch") or "")
    if not raw_patch.strip():
        return ToolExecutionResult.error_json("patch is required")

    root = _resolve_root(ctx)
    paths = extract_write_paths("apply_patch", {"patch": raw_patch})
    if not paths:
        return ToolExecutionResult.error_json("could not parse valid workspace paths from patch")

    for rel in paths:
        try:
            resolve_within(root, rel)
        except (PathEscapeError, ValueError) as exc:
            return ToolExecutionResult.error_json(str(exc))
        if is_sensitive_relative_path(rel) or is_write_protected_relative_path(rel):
            return ToolExecutionResult.error_json(f"path is protected from write: {rel}")

    if ctx.state.get("human_gate_passed") is False:
        return ToolExecutionResult(
            content=redact_secrets(
                ToolExecutionResult.ok_json(
                    {
                        "ok": False,
                        "pending_approval": True,
                        "paths": paths,
                        "error": "apply_patch requires human approval before any disk write",
                    }
                ).content
            ),
            is_error=True,
            details={"pending_approval": True, "paths": paths},
        )

    cleaned = strip_code_fence(raw_patch)
    try:
        if "*** Begin Patch" in cleaned:
            applied = _apply_star_patch_files(root, cleaned)
        else:
            applied = apply_unified_patch(root, cleaned)
    except (PatchError, PathEscapeError, PermissionError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "paths": applied,
            "diff": cleaned[:4000],
        },
        details={"paths": applied, "diff": cleaned[:4000]},
    )


def _notify_file_written(ctx: ExtensionContext, rel_path: str) -> None:
    try:
        hot = get_hot_graph()
        target = resolve_within(ctx.workspace_root, rel_path)
        if target.is_file():
            hot.update_file(ctx.workspace_root, rel_path)
        else:
            hot.remove_file(ctx.workspace_root, rel_path)
        if ctx.workspace_id:
            get_index_scheduler().mark_dirty(ctx.workspace_id, ctx.workspace_root, rel_path)
    except Exception:
        logger.debug("sync hot graph after write failed for %s", rel_path, exc_info=True)


class KBToolsExtension(Extension):
    """知识库检索、工作区浏览、结构化补丁与热层同步扩展。"""

    name = "kb_tools"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="list_dir",
                label="列出目录",
                read_only=True,
                description="列出工作区指定目录下的文件和子目录（自动跳过忽略目录与敏感路径）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "相对工作区根的目录路径，默认 '.'"},
                        "depth": {"type": "integer", "description": "递归深度（1-4），默认 1"},
                    },
                },
                execute=_exec_list_dir,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="glob",
                label="匹配文件",
                read_only=True,
                description="使用通配符模式（如 **/*.py）在工作区中查找匹配的文件路径。",
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "Glob 匹配模式"},
                        "path": {"type": "string", "description": "起始相对目录，默认 '.'"},
                        "max_results": {"type": "integer", "description": "最多返回条数"},
                    },
                    "required": ["pattern"],
                },
                execute=_exec_glob,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="grep",
                label="正则搜索",
                read_only=True,
                description="使用正则表达式在工作区文本文件中搜索匹配行，自动跳过二进制与敏感文件。",
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "正则表达式"},
                        "path": {"type": "string", "description": "搜索目录或单文件路径，默认 '.'"},
                        "include": {"type": "string", "description": "可选文件通配过滤（如 *.py）"},
                        "max_results": {"type": "integer", "description": "最大匹配条数，默认 50"},
                    },
                    "required": ["pattern"],
                },
                execute=_exec_grep,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="explore_code",
                label="图谱探索",
                read_only=True,
                description="基于代码图谱与热层符号索引，一次性返回目标符号带行号的源码、调用路径与影响面。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "自然语言问题或关键字"},
                        "symbols": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "精确符号名列表（如 ['AuthService.login']）",
                        },
                        "path": {"type": "string", "description": "限定范围文件或目录路径"},
                        "depth": {"type": "integer", "description": "图扩展跳数（0-3）"},
                    },
                },
                execute=_exec_explore_code,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="search_code",
                label="语义检索",
                read_only=True,
                description="在当前活动索引快照上执行向量+关键词+图融合检索，返回相关代码片段与新鲜度提示。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "检索查询语句"},
                        "top_k": {"type": "integer", "description": "返回结果条数，默认 8"},
                    },
                    "required": ["query"],
                },
                execute=_exec_search_code,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="apply_patch",
                label="应用补丁",
                read_only=False,
                description=(
                    "将 Unified Diff 或多文件 Patch 原子应用到工作区文件。"
                    "Requires human approval before any disk write（未批准前零副作用）。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "patch": {"type": "string", "description": "Unified Diff 或 Patch 文本"},
                    },
                    "required": ["patch"],
                },
                execute=_exec_apply_patch,
            )
        )

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> None:
            if result.is_error or call.name not in {"write_file", "edit_file", "apply_patch"}:
                return None
            paths = extract_write_paths(call.name, call.arguments) or []
            for rel in paths:
                _notify_file_written(ctx, rel)
            return None

        api.on("tool_result", _on_tool_result, name="sync_hot_graph_after_write")

"""问答里内置的 Agent 工具：检索、读文件、列目录、grep、任务清单、记忆。"""

from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import memory_store as archival_memory
from app.agents.memory import MEMORY_KINDS, MemoryDraft, append_memory
from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    resolve_within,
    should_ignore_path,
)
from app.kb.retrieval import hybrid_search, rerank_preferred

logger = logging.getLogger(__name__)

MAX_READ_LINES = 120
MAX_READ_CHARS = 20_000
MAX_TODO_ITEMS = 12
MAX_GREP_FILES = 2000
MAX_GREP_RESULTS = 50
MAX_GREP_BYTES = 1_000_000

TODO_STATUSES = {"pending", "in_progress", "completed"}

BUILTIN_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "在当前代码知识库中混合检索，返回文件、行号、符号和片段摘要。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读取工作区内文件的一段行（默认前 120 行）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start": {"type": "integer", "minimum": 1},
                    "end": {"type": "integer", "minimum": 1},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "列出工作区内某个目录的直接子项。",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep",
            "description": "在工作区文件里按正则搜索文本，返回文件、行号和命中行。适合找符号、字符串。",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "可选的目录或文件前缀"},
                    "ignore_case": {"type": "boolean"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "todo_write",
            "description": "创建或更新任务清单，用于向用户展示当前计划与进度。",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "content": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "completed"],
                                },
                            },
                            "required": ["content"],
                        },
                    }
                },
                "required": ["items"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": (
                "当信息不足、需要在多个方案之间选择、或需要用户确认偏好时，向用户提问。"
                "不要猜测用户的意图；问题要具体，可以给出 2-4 个选项。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "allow_free_text": {"type": "boolean"},
                },
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remember",
            "description": (
                "把一条长期有效的偏好、约束或事实写入长期记忆。"
                "scope=project 写工作区，scope=global 写用户级；pinned=true 会进入 core memory。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "enum": [
                            kind for kind in MEMORY_KINDS if kind != "episode"
                        ],
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["project", "global"],
                    },
                    "pinned": {"type": "boolean"},
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": (
                "检索项目与全局长期记忆，返回紧凑索引（ID、类型、标题、日期、来源）。"
                "需要完整内容时再用 get_memory 按 ID 读取。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "kind": {"type": "string", "enum": list(MEMORY_KINDS)},
                    "scope": {
                        "type": "string",
                        "enum": ["project", "global"],
                    },
                    "file": {"type": "string", "description": "可选的当前文件路径"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_memory",
            "description": "按 ID 读取完整记忆，最多 5 条；先用 search_memory 获得 ID。",
            "parameters": {
                "type": "object",
                "properties": {
                    "ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "maxItems": 5,
                    }
                },
                "required": ["ids"],
            },
        },
    },
]

BUILTIN_NAMES = {schema["function"]["name"] for schema in BUILTIN_SCHEMAS}

# 子代理工具由 chat_service 单独调度（需要 gateway 与并发），不放进 run_builtin。
SUBAGENT_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "run_subagent",
        "description": (
            "把一个独立的调研/分析任务交给只读子代理，它有自己的上下文，"
            "可以多轮检索与读文件，只把结论返回给你。适合并行核对多个模块；"
            "子代理不能修改文件、不能调用 MCP、也不能向用户提问。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": "一句话说明子任务目标"},
                "prompt": {"type": "string", "description": "子代理需要完成的具体问题"},
            },
            "required": ["description", "prompt"],
        },
    },
}


def tool_summary(output: dict[str, Any]) -> str:
    if not output.get("ok"):
        return str(output.get("error") or "failed")[:160]
    if "hits" in output:
        return f"{len(output['hits'])} hits"
    if "matches" in output:
        return f"{len(output['matches'])} matches"
    if "entries" in output:
        return f"{len(output['entries'])} entries"
    if "path" in output and "content" in output:
        return f"{output.get('start')}-{output.get('end')} of {output.get('total_lines')}"
    if "items" in output:
        return f"{len(output['items'])} items"
    if "content" in output:
        return f"{len(str(output['content']))} chars"
    if "text" in output:
        return "saved"
    return "ok"



def summarize_arguments(raw: str, limit: int = 80) -> str:
    try:
        payload = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return raw[:limit]
    if not isinstance(payload, dict):
        return raw[:limit]
    parts = [f"{key}={value}" for key, value in payload.items()]
    text = ", ".join(parts)
    return text[:limit]


def _iter_source_files(base: Path, root: Path) -> Any:
    """遍历工作区里的源码文件，跳过忽略目录与二进制/锁文件。"""
    if base.is_file():
        yield base
        return
    stack = [base]
    seen = 0
    while stack and seen < MAX_GREP_FILES:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                relative = entry.relative_to(root)
            except ValueError:
                continue
            if entry.is_dir():
                if should_ignore_path(str(relative), is_dir=True):
                    continue
                stack.append(entry)
                continue
            if should_ignore_path(str(relative), suffix=entry.suffix.lower()):
                continue
            yield entry
            seen += 1
            if seen >= MAX_GREP_FILES:
                return


async def run_builtin(
    name: str,
    arguments: dict[str, Any],
    *,
    db: AsyncSession,
    index_job_id: uuid.UUID | None,
    root: Path,
    workspace_id: uuid.UUID | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """返回 (工具结果, 追加的引用)。"""
    if name == "search_code":
        if index_job_id is None:
            return {"ok": False, "error": "workspace has no active index"}, []
        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}, []
        top_k = min(max(int(arguments.get("top_k") or 5), 1), 10)
        hits = await hybrid_search(
            db,
            index_job_id,
            query,
            top_k=top_k,
            rerank=rerank_preferred(),
        )
        citations = [
            {
                "path": hit.path,
                "start_line": hit.start_line,
                "end_line": hit.end_line,
                "score": round(hit.score, 4),
                "symbol_name": hit.symbol_name,
            }
            for hit in hits
        ]
        return {
            "ok": True,
            "hits": [
                {
                    "path": hit.path,
                    "start_line": hit.start_line,
                    "end_line": hit.end_line,
                    "symbol_name": hit.symbol_name,
                    "preview": hit.preview[:400],
                }
                for hit in hits
            ],
        }, citations

    if name == "read_file":
        raw_path = str(arguments.get("path") or arguments.get("file_path") or "").strip()
        if not raw_path:
            return {"ok": False, "error": "path is required"}, []
        try:
            target = resolve_within(root, raw_path)
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []
        if not target.is_file():
            return {"ok": False, "error": f"file not found: {raw_path}"}, []
        try:
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}, []
        start = max(int(arguments.get("start") or arguments.get("start_line") or 1), 1)
        default_end = start + MAX_READ_LINES - 1
        end = min(
            int(arguments.get("end") or arguments.get("end_line") or default_end),
            start + MAX_READ_LINES - 1,
            len(lines),
        )
        selected = "\n".join(lines[start - 1 : end])
        return {
            "ok": True,
            "path": raw_path,
            "start": start,
            "end": end,
            "total_lines": len(lines),
            "content": selected[:MAX_READ_CHARS],
        }, []

    if name == "list_dir":
        raw_path = str(arguments.get("path") or arguments.get("dir") or "").strip()
        try:
            target = resolve_within(root, raw_path or ".")
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []
        if not target.is_dir():
            return {"ok": False, "error": f"not a directory: {raw_path or '.'}"}, []
        try:
            entries = sorted(target.iterdir(), key=lambda item: (item.is_file(), item.name))
        except OSError as exc:
            return {"ok": False, "error": str(exc)}, []
        return {
            "ok": True,
            "path": raw_path or ".",
            "entries": [
                {"name": item.name, "type": "dir" if item.is_dir() else "file"}
                for item in entries[:200]
            ],
        }, []

    if name == "grep":
        raw_pattern = str(arguments.get("pattern") or "").strip()
        if not raw_pattern:
            return {"ok": False, "error": "pattern is required"}, []
        flags = re.IGNORECASE if arguments.get("ignore_case") else 0
        try:
            regex = re.compile(raw_pattern[:200], flags)
        except re.error as exc:
            return {"ok": False, "error": f"invalid pattern: {exc}"}, []
        raw_path = str(arguments.get("path") or "").strip()
        try:
            base = resolve_within(root, raw_path or ".")
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []
        if not base.exists():
            return {"ok": False, "error": f"path not found: {raw_path}"}, []
        limit = min(max(int(arguments.get("max_results") or 20), 1), MAX_GREP_RESULTS)
        matches: list[dict[str, Any]] = []
        truncated = False
        for file_path in _iter_source_files(base, root):
            try:
                data = file_path.read_bytes()
            except OSError:
                continue
            if len(data) > MAX_GREP_BYTES or is_binary_bytes(data):
                continue
            text = data.decode("utf-8", errors="replace")
            relative = file_path.relative_to(root).as_posix()
            for line_no, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    matches.append(
                        {"path": relative, "line": line_no, "text": line.strip()[:200]}
                    )
                    if len(matches) >= limit:
                        truncated = True
                        break
            if truncated:
                break
        return {
            "ok": True,
            "matches": matches,
            "truncated": truncated,
            "pattern": raw_pattern[:200],
        }, []

    if name == "todo_write":
        raw_items = arguments.get("items")
        if not isinstance(raw_items, list):
            return {"ok": False, "error": "items must be an array"}, []
        items: list[dict[str, str]] = []
        for item in raw_items[:MAX_TODO_ITEMS]:
            if not isinstance(item, dict):
                continue
            content = " ".join(str(item.get("content") or "").split()).strip()
            if not content:
                continue
            status = str(item.get("status") or "pending")
            items.append(
                {
                    "content": content[:200],
                    "status": status if status in TODO_STATUSES else "pending",
                }
            )
        return {"ok": True, "items": items}, []

    if name == "remember":
        text = str(arguments.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "text is required"}, []
        kind = str(arguments.get("kind") or "preference").strip().lower()
        scope = str(arguments.get("scope") or "project").strip().lower()
        pinned = bool(arguments.get("pinned", True))
        if kind not in MEMORY_KINDS or kind == "episode":
            return {"ok": False, "error": f"unknown kind: {kind}"}, []
        if scope not in {"project", "global"}:
            return {"ok": False, "error": f"unknown scope: {scope}"}, []
        try:
            path = append_memory(root, text, scope=scope)
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}, []
        entry_id: str | None = None
        if db is not None and workspace_id is not None and settings.memory_v2_enabled:
            try:
                entry = await archival_memory.create_memory(
                    db,
                    workspace_id,
                    MemoryDraft(
                        kind=kind,
                        title=text[:40],
                        content=text[:1500],
                    ),
                    scope=scope,
                    source="user",
                    pinned=pinned,
                )
                await db.commit()
                entry_id = str(entry.id)
                if pinned:
                    try:
                        if scope == "global":
                            await archival_memory.refresh_global_core_memory(
                                db
                            )
                        else:
                            await archival_memory.refresh_core_memory(
                                db, workspace_id, root
                            )
                        await db.commit()
                    except Exception:
                        logger.warning(
                            "could not refresh core memory", exc_info=True
                        )
            except Exception:
                logger.warning(
                    "could not persist remember tool memory", exc_info=True
                )
                await db.rollback()
        return {
            "ok": True,
            "path": str(path),
            "text": text,
            "id": entry_id,
        }, []

    if name == "search_memory":
        if not settings.memory_v2_enabled:
            return {"ok": False, "error": "memory v2 is disabled"}, []
        if db is None or workspace_id is None:
            return {"ok": False, "error": "memory search needs a workspace"}, []
        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}, []
        kind = str(arguments.get("kind") or "").strip().lower() or None
        if kind and kind not in MEMORY_KINDS:
            return {"ok": False, "error": f"unknown kind: {kind}"}, []
        scope = str(arguments.get("scope") or "").strip().lower() or None
        if scope and scope not in {"project", "global"}:
            return {"ok": False, "error": f"unknown scope: {scope}"}, []
        try:
            limit = int(arguments.get("limit") or 8)
        except (TypeError, ValueError):
            limit = 8
        limit = min(max(limit, 1), 20)
        file_path = str(arguments.get("file") or "").strip() or None
        hits = await archival_memory.search_entries(
            db,
            workspace_id,
            query,
            limit=limit,
            kind=kind,
            scope=scope,
            path=file_path,
        )
        rows = [hit.entry for hit in hits]
        return {
            "ok": True,
            "entries": [archival_memory.entry_index_dict(row) for row in rows],
            "index": archival_memory.render_memory_index(rows),
        }, []

    if name == "get_memory":
        if not settings.memory_v2_enabled:
            return {"ok": False, "error": "memory v2 is disabled"}, []
        if db is None or workspace_id is None:
            return {"ok": False, "error": "memory read needs a workspace"}, []
        raw_ids = arguments.get("ids")
        if not isinstance(raw_ids, list) or not raw_ids:
            return {"ok": False, "error": "ids is required"}, []
        if len(raw_ids) > 5:
            return {"ok": False, "error": "at most 5 ids per call"}, []
        ids: list[uuid.UUID] = []
        for raw in raw_ids:
            try:
                ids.append(uuid.UUID(str(raw)))
            except (ValueError, TypeError, AttributeError):
                return {"ok": False, "error": f"invalid id: {raw}"}, []
        rows = await archival_memory.get_entries_by_ids(
            db, workspace_id, ids
        )
        return {
            "ok": True,
            "entries": [archival_memory.entry_full_dict(row) for row in rows],
        }, []

    return {"ok": False, "error": f"unknown tool: {name}"}, []

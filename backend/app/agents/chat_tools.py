"""问答里内置的 Agent 工具：检索、读文件、列目录、grep、任务清单、记忆、apply_patch。"""

from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import memory_store as archival_memory
from app.agents.memory import MEMORY_KINDS, MemoryDraft, append_memory
from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    redact_secrets,
    resolve_within,
    should_ignore_path,
)
from app.harness.chat_tool_bridge import run_search_code_via_pipeline
from app.harness.sandbox import PatchOverlay, ReadOnlyView
from app.harness.write_gate_bridge import run_apply_patch_via_pipeline
from app.kb.explore import explore
from app.kb.freshness import FreshnessReport, check_files
from app.kb.retrieval import hybrid_search, rerank_preferred
from app.models.index import RepoFile

logger = logging.getLogger(__name__)

MAX_READ_LINES = 120
MAX_READ_CHARS = 20_000
MAX_TODO_ITEMS = 12
MAX_GREP_FILES = 2000
MAX_GREP_RESULTS = 50
MAX_GREP_BYTES = 1_000_000

TODO_STATUSES = {"pending", "in_progress", "completed"}

TOOL_OUTPUT_CHARS = {"explore_code": 30000}


def tool_message_content(name: str, output: dict[str, Any]) -> str:
    """工具结果进入模型上下文前的截断；explore_code 需要比普通工具更宽。"""
    text = json.dumps(output, ensure_ascii=False)
    # 工具输出可能携带工作区文件内容（read_file/grep），进上下文前先脱敏。
    return redact_secrets(text)[: TOOL_OUTPUT_CHARS.get(name, 6000)]


BUILTIN_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "explore_code",
            "description": (
                "结构性问题优先用这个工具：一次返回相关符号的带行号源码、调用路径和影响面。"
                "适合“X 在哪 / 怎么工作 / 改它会坏什么 / A 到 B 怎么走”。"
                "返回的源码带行号且来自当前工作区，视为已经读过，不要再用 read_file 验证；"
                "只有它报告文件过期或未返回源码时，才用 read_file 补读。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "自然语言问题，或符号/文件名的组合",
                    },
                    "symbols": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选的精确符号名/限定名，例如 AuthService.login",
                    },
                    "path": {
                        "type": "string",
                        "description": "可选的文件或目录",
                    },
                    "from_symbol": {
                        "type": "string",
                        "description": "可选：调用路径起点",
                    },
                    "to_symbol": {
                        "type": "string",
                        "description": "可选：调用路径终点",
                    },
                    "depth": {
                        "type": "integer",
                        "minimum": 0,
                        "maximum": 3,
                        "default": 2,
                    },
                    "include_source": {"type": "boolean", "default": True},
                    "token_budget": {
                        "type": "integer",
                        "minimum": 1000,
                        "maximum": 16000,
                        "default": 6000,
                    },
                },
                "required": [],
            },
        },
    },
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
                "把一条长期有效的偏好、约束或事实写入本工作区的长期记忆。"
                "pinned=true 会进入 core memory；跨工作区的全局记忆由用户在界面里管理，模型不可写。"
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
                        "enum": ["project"],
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
            "name": "apply_patch",
            "description": (
                "把补丁应用到当前工作区（支持新增文件与整文件替换）。"
                "Requires human approval before any disk write: "
                "调用本工具不会立即写盘——它会先进入待审批状态并返回 request_id，"
                "用户批准（allowed-once）后才会真正落盘；未批准前零副作用。"
                "补丁格式不支持或与当前文件内容冲突时会被直接拒绝。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "patch": {
                        "type": "string",
                        "description": (
                            "补丁全文，格式为 *** Begin Patch / "
                            "*** Update File | *** Add File / *** End Patch"
                        ),
                    },
                },
                "required": ["patch"],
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


async def _freshness_for_paths(
    db: AsyncSession | None,
    index_job_id: uuid.UUID | None,
    paths: list[str],
    root: Path,
) -> FreshnessReport:
    if db is None or index_job_id is None or not paths:
        return FreshnessReport()
    unique = list(dict.fromkeys(path for path in paths if path))
    if not unique:
        return FreshnessReport()
    rows = list(
        (
            await db.execute(
                select(RepoFile).where(
                    RepoFile.index_job_id == index_job_id,
                    RepoFile.path.in_(unique),
                )
            )
        ).scalars()
    )
    return await check_files(root, rows)


def tool_summary(output: dict[str, Any]) -> str:
    if not output.get("ok"):
        return str(output.get("error") or "failed")[:160]
    if "context" in output:
        return str(output.get("summary") or f"{len(str(output['context']))} chars")[:160]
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
        try:
            relative = base.relative_to(root).as_posix()
        except ValueError:
            return
        # 指定单文件时也走同一敏感路径策略，防止 grep(path='.env') 直读。
        if not is_sensitive_relative_path(relative):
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


async def _search_code_core(
    db: AsyncSession | None,
    index_job_id: uuid.UUID | None,
    root: Path | None,
    query: str,
    top_k: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """search_code 的真实检索核心（H3 第二刀抽出，行为与原分支逐行一致）。

    被 ``app.harness.chat_tool_bridge.run_search_code_via_pipeline`` 作为
    executor 的底层调用；签名带 ``db`` / ``index_job_id`` / ``root`` 依赖，
    由 pipeline executor 闭包捕获。
    """
    hits = await hybrid_search(
        db,  # type: ignore[arg-type]
        index_job_id,  # type: ignore[arg-type]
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
    freshness = await _freshness_for_paths(
        db, index_job_id, [hit.path for hit in hits], root  # type: ignore[arg-type]
    )
    output: dict[str, Any] = {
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
    }
    if freshness.stale:
        output["stale"] = freshness.stale[:20]
        output["warning"] = freshness.notice()
    if freshness.unchecked:
        output["unchecked"] = freshness.unchecked[:20]
    return output, citations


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
    if name == "explore_code":
        if index_job_id is None:
            return {"ok": False, "error": "workspace has no active index"}, []
        query = str(arguments.get("query") or "").strip()
        raw_symbols = arguments.get("symbols") or []
        if isinstance(raw_symbols, str):
            raw_symbols = [raw_symbols]
        symbols = [str(item).strip() for item in raw_symbols if str(item).strip()][:12]
        path = str(arguments.get("path") or "").strip() or None
        from_symbol = str(arguments.get("from_symbol") or "").strip() or None
        to_symbol = str(arguments.get("to_symbol") or "").strip() or None
        if not query and not symbols and not path and not (from_symbol and to_symbol):
            return {
                "ok": False,
                "error": "query, symbols, path, or from_symbol+to_symbol is required",
            }, []
        depth = min(max(int(arguments.get("depth") or 2), 0), 3)
        token_budget = min(max(int(arguments.get("token_budget") or 6000), 1000), 16000)
        try:
            result = await explore(
                db,
                index_job_id,
                root,
                query=query,
                symbols=symbols,
                path=path,
                from_symbol=from_symbol,
                to_symbol=to_symbol,
                depth=depth,
                include_source=bool(arguments.get("include_source", True)),
                token_budget=token_budget,
            )
        except Exception as exc:
            logger.exception("explore_code failed")
            return {"ok": False, "error": f"explore failed: {exc}"}, []
        summary = (
            f"{len(result.anchors)} symbols / {len(result.citations)} source ranges"
            if result.found
            else "no matching symbol"
        )
        output: dict[str, Any] = {
            "ok": True,
            "query": query,
            "found": result.found,
            "summary": summary,
            "context": result.context,
            "truncated": result.truncated,
        }
        if result.omitted:
            output["omitted"] = result.omitted[:20]
        if result.freshness.stale:
            output["stale"] = result.freshness.stale[:20]
        if result.freshness.unchecked:
            output["unchecked"] = result.freshness.unchecked[:20]
        return output, result.citations

    if name == "search_code":
        # H3 第二刀：分发路径改为「先评估 effect → 走 ToolPipeline → 取 output」。
        # 前置参数检查保持原顺序与原文案；真实检索只在 pipeline EXECUTE 阶段发生。
        if index_job_id is None:
            return {"ok": False, "error": "workspace has no active index"}, []
        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "query is required"}, []
        output, citations, _frozen = await run_search_code_via_pipeline(
            arguments,
            db=db,
            index_job_id=index_job_id,
            root=root,
            core=_search_code_core,
        )
        return output, citations

    if name == "apply_patch":
        # H3 收口 2：写类工具走「先评估 effect（needs_approval=True）→ 无已决定
        # 审批时不落盘、返回待审批形状」。patch 解析只进内存 PatchOverlay（I7）；
        # 真实落盘不由本分支执行——外部决定流程（后续 /api/v2 刀）在审批
        # allowed-once 后经 write_gate_bridge.execute_approved_apply 进行。
        patch_text = str(arguments.get("patch") or "").strip()
        if not patch_text:
            return {"ok": False, "error": "patch is required"}, []
        try:
            overlay = PatchOverlay(base=ReadOnlyView(root))
        except (ValueError, OSError) as exc:
            return {"ok": False, "error": str(exc)}, []
        try:
            frozen, request_id = await run_apply_patch_via_pipeline(
                patch_text,
                overlay=overlay,
                workspace_root=root,
            )
        except (ValueError, OSError) as exc:
            # UnsupportedPatchError / PatchConflictError（ValueError 子类）、
            # 越界与 base 读取失败（OSError / UnicodeDecodeError）全部 fail-closed。
            return {"ok": False, "error": f"patch rejected: {exc}"}, []
        if frozen.status != "needs_approval":
            # 本分支不持有审批决定：guard 唯一可能的非拒绝终态是 needs_approval；
            # 其它终态（failed 等）按错误返回，绝不落盘。
            return {
                "ok": False,
                "error": frozen.error or f"apply_patch {frozen.status}",
            }, []
        return {
            "ok": False,
            "pending_approval": True,
            "request_id": request_id,
            "tool": "apply_patch",
            "paths": overlay.changed_paths(),
            "error": frozen.error
            or "approval required before apply_patch writes the workspace",
        }, []

    if name == "read_file":
        raw_path = str(arguments.get("path") or arguments.get("file_path") or "").strip()
        if not raw_path:
            return {"ok": False, "error": "path is required"}, []
        try:
            target = resolve_within(root, raw_path)
        except PathEscapeError as exc:
            return {"ok": False, "error": str(exc)}, []
        if is_sensitive_relative_path(raw_path):
            # 与 HTTP 文件 API（file_service._guard）同一策略：VCS 元数据与
            # .env* 不对模型开放（审计发现 ReadFile.SensitivePathPolicyBypass）。
            return {"ok": False, "error": f"sensitive path is not accessible: {raw_path}"}, []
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
        if scope != "project":
            return {
                "ok": False,
                "error": "scope must be 'project': cross-workspace memories are operator-managed",
            }, []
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
                    # 模型发起的写入不再伪装成用户输入；core memory 晋升
                    # 只接受 source="user"（见 memory_store.refresh_core_memory）。
                    source="model",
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

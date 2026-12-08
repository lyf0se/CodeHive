"""分层记忆读写、路径即时召回与异步提取扩展（MemoryExtension）。

能力：
1. 注册 ``remember`` / ``search_memory`` / ``get_memory`` 工具，支持写 Core 文件与 Postgres 归档；
2. 禁止模型侧写入 ``scope="global"``，模型写入固定标记 ``source="model"``（不伪装操作员）；
3. ``before_agent_start`` 将工作区 Core 记忆追加到系统提示末尾；
4. ``tool_result`` 在读写文件后按相对路径即时召回高价值记忆（同一会话去重不刷屏）；
5. ``turn_end`` 启发式触发异步记忆提取任务（无 DB 环境安全降级）。
"""

from __future__ import annotations

import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolResultPatch,
)
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.core.config import settings
from app.core.db import SessionLocal
from app.memory import memory as memory_fs
from app.memory import memory_extract, memory_store
from app.memory.memory import MemoryDraft

logger = logging.getLogger(__name__)

_RECALL_LOCK = threading.RLock()
# key: session_key -> 已展示记忆 ID 集合，保证同会话同条目不重复刷屏
_RECALLED_IDS_BY_SESSION: dict[str, set[str]] = {}


def clear_path_recall_cache(conversation_id: str | None = None) -> None:
    """清理指定或全部会话的路径记忆召回去重缓存。"""
    with _RECALL_LOCK:
        if conversation_id is None:
            _RECALLED_IDS_BY_SESSION.clear()
        else:
            _RECALLED_IDS_BY_SESSION.pop(str(conversation_id), None)


def _parse_uuid(value: Any) -> uuid.UUID | None:
    if isinstance(value, uuid.UUID):
        return value
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


@asynccontextmanager
async def _maybe_db_session(ctx: ExtensionContext):
    if ctx.db is not None:
        yield ctx.db
        return
    async with SessionLocal() as session:
        yield session


async def _exec_remember(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    text = str(args.get("text") or "").strip()
    if not text:
        return ToolExecutionResult.error_json("text is required")

    scope = str(args.get("scope") or "project").strip().lower()
    if scope != "project":
        return ToolExecutionResult.error_json(
            f"invalid scope '{scope}': model memory writes only allow project scope"
        )

    kind = str(args.get("kind") or "fact").strip().lower() or "fact"
    pinned = bool(args.get("pinned", False))
    raw_files = args.get("files")
    files = (
        [str(f).strip() for f in raw_files if str(f).strip()] if isinstance(raw_files, list) else []
    )

    root = Path(ctx.trust_root).resolve()
    try:
        memory_fs.append_memory(root, text)
    except (OSError, ValueError) as exc:
        return ToolExecutionResult.error_json(f"failed to persist memory.md: {exc}")

    entry_id = ""
    ws_uuid = _parse_uuid(ctx.workspace_id)
    if settings.memory_v2_enabled and ws_uuid is not None:
        try:
            async with _maybe_db_session(ctx) as session:
                entry = await memory_store.create_memory(
                    session,
                    ws_uuid,
                    MemoryDraft(
                        kind=kind,
                        title=text[:40],
                        content=text[:1500],
                        files=files,
                    ),
                    source="model",
                    pinned=pinned,
                )
                await session.commit()
                entry_id = str(entry.id)
        except Exception as exc:
            logger.debug("create archival memory failed cleanly: %s", exc)

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "scope": scope,
            "kind": kind,
            "pinned": pinned,
            "entry_id": entry_id,
            "text": text[:200],
        }
    )


async def _exec_search_memory(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolExecutionResult.error_json("query is required")

    ws_uuid = _parse_uuid(ctx.workspace_id)
    if ws_uuid is None:
        return ToolExecutionResult.ok_json({"ok": True, "entries": [], "index": ""})

    kind = str(args.get("kind") or "").strip() or None
    limit = max(1, min(int(args.get("limit") or 5), 20))

    async with _maybe_db_session(ctx) as session:
        hits = await memory_store.search_entries(
            session,
            ws_uuid,
            query,
            kind=kind,
            limit=limit,
        )
    entries = [memory_store.entry_index_dict(hit.entry) for hit in hits]
    index_text = memory_store.render_memory_index([hit.entry for hit in hits])
    return ToolExecutionResult.ok_json(
        {"ok": True, "entries": entries, "index": index_text, "count": len(entries)}
    )


async def _exec_get_memory(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    raw_ids = args.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        return ToolExecutionResult.error_json("ids must be a non-empty list")
    if len(raw_ids) > 5:
        return ToolExecutionResult.error_json("at most 5 memory IDs can be fetched at once")

    ws_uuid = _parse_uuid(ctx.workspace_id)
    if ws_uuid is None:
        return ToolExecutionResult.ok_json({"ok": True, "entries": []})

    async with _maybe_db_session(ctx) as session:
        rows = await memory_store.get_entries_by_ids(
            session, ws_uuid, [str(item) for item in raw_ids]
        )
    entries = [memory_store.entry_full_dict(row) for row in rows]
    return ToolExecutionResult.ok_json({"ok": True, "entries": entries, "count": len(entries)})


def _attach_recalled_memories(content: str, recalled: list[dict[str, Any]]) -> str:
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            parsed["recalled_memories"] = recalled
            return json.dumps(parsed, ensure_ascii=False)
    except json.JSONDecodeError:
        pass
    lines = [
        f"- [{m.get('kind', 'memory')}] {m.get('title', '')}: {m.get('hint', '')}" for m in recalled
    ]
    return f"{content}\n\n[recalled_memories]\n" + "\n".join(lines)


class MemoryExtension(Extension):
    """分层记忆工具与读写路径即时召回/异步提取扩展。"""

    name = "memory"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="remember",
                label="记录记忆",
                read_only=False,
                description="将重要工程决策、约束或项目偏好写入工作区记忆（仅允许 project scope）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "要记住的事实、约束或决策正文"},
                        "kind": {
                            "type": "string",
                            "description": "记忆分类（decision/constraint/bugfix/preference/fact）",
                        },
                        "scope": {"type": "string", "description": "仅支持 project"},
                        "pinned": {"type": "boolean", "description": "是否置顶优先召回"},
                        "files": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "关联的相对文件路径列表",
                        },
                    },
                    "required": ["text"],
                },
                execute=_exec_remember,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="search_memory",
                label="检索记忆",
                read_only=True,
                description="检索项目归档记忆的紧凑索引（不含正文，按需再用 get_memory 取全文）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "关键词或问题描述"},
                        "kind": {"type": "string", "description": "可选分类过滤"},
                        "limit": {"type": "integer", "description": "返回条数上限（默认 5）"},
                    },
                    "required": ["query"],
                },
                execute=_exec_search_memory,
                source="builtin",
            )
        )
        api.register_tool(
            ToolDefinition(
                name="get_memory",
                label="读取记忆详情",
                read_only=True,
                description="按 ID 列表（最多 5 个）读取归档记忆的完整内容。",
                parameters={
                    "type": "object",
                    "properties": {
                        "ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "记忆 ID 或短前缀列表（1-5 个）",
                        },
                    },
                    "required": ["ids"],
                },
                execute=_exec_get_memory,
                source="builtin",
            )
        )

        async def _on_before_agent_start(
            messages: list[AgentMessage], ctx: ExtensionContext
        ) -> list[AgentMessage]:
            if ctx.state.get("core_memory_injected"):
                return messages
            try:
                core_text = memory_fs.load_memory(ctx.trust_root).strip()
            except Exception:
                core_text = ""
            if core_text:
                block = f"工作区核心记忆（.codehive/memory.md）：\n{core_text}"
                ctx.system_prompt = (
                    f"{ctx.system_prompt}\n\n{block}" if ctx.system_prompt else block
                )
            ctx.state["core_memory_injected"] = True
            return messages

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> ToolResultPatch | None:
            if result.is_error or not settings.memory_v2_enabled:
                return None
            if call.name not in {"read_file", "edit_file", "write_file"}:
                return None
            ws_uuid = _parse_uuid(ctx.workspace_id)
            rel_path = str(call.arguments.get("path") or "").strip()
            if ws_uuid is None or not rel_path:
                return None

            session_key = ctx.conversation_id or str(ws_uuid)
            try:
                async with _maybe_db_session(ctx) as session:
                    recalled = await memory_store.recall_for_path(
                        session,
                        ws_uuid,
                        rel_path,
                        stale_paths=ctx.state.get("stale_paths") or (),
                    )
            except Exception:
                logger.debug("recall_for_path skipped", exc_info=True)
                return None

            if not recalled:
                return None

            with _RECALL_LOCK:
                seen = _RECALLED_IDS_BY_SESSION.setdefault(session_key, set())
                fresh = [item for item in recalled if str(item.get("id") or "") not in seen]
                for item in fresh:
                    if item.get("id"):
                        seen.add(str(item["id"]))

            if not fresh:
                return None

            updated = _attach_recalled_memories(result.content, fresh)
            return ToolResultPatch(
                content=updated,
                details={"recalled_memories": fresh},
            )

        async def _on_turn_end(_turn_messages: list[AgentMessage], ctx: ExtensionContext) -> None:
            if not settings.memory_v2_enabled or ctx.plan_mode:
                return None
            ws_uuid = _parse_uuid(ctx.workspace_id)
            conv_uuid = _parse_uuid(ctx.conversation_id)
            if ws_uuid is None or conv_uuid is None:
                return None
            if ctx.state.get("extraction_scheduled"):
                return None
            try:
                async with _maybe_db_session(ctx) as session:
                    if hasattr(memory_extract, "schedule_turn_extraction"):
                        await memory_extract.schedule_turn_extraction(
                            session,
                            workspace_id=ws_uuid,
                            conversation_id=conv_uuid,
                            root=ctx.trust_root,
                        )
                        ctx.state["extraction_scheduled"] = True
            except Exception:
                logger.debug("turn memory extraction skipped", exc_info=True)
            return None

        api.on("before_agent_start", _on_before_agent_start, name="inject_core_memory")
        api.on("tool_result", _on_tool_result, name="recall_memory_on_file_op")
        api.on("turn_end", _on_turn_end, name="schedule_turn_memory_extract")

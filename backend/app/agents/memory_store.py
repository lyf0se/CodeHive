"""归档记忆的存储与渲染。

Phase 1 只实现“纯函数 + 数据库读写”的最小闭环：
- core memory 仍由 `memory.py` 管理；
- 归档记忆写入 `memory_entries`，检索结果渲染成紧凑索引注入上下文。
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.memory import (
    CORE_AUTO_END,
    CORE_AUTO_START,
    CoreMemoryEntry,
    MEMORY_LIMIT,
    MemoryDraft,
    global_memory_path,
    project_memory_path,
)
from app.core.config import settings
from app.kb.embeddings import get_embedder
from app.models.memory import MemoryEntry, MemoryJob

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MemoryHit:
    entry: MemoryEntry
    score: float
    sources: list[str] = field(default_factory=list)


KIND_LABELS = {
    "preference": "偏好",
    "constraint": "约束",
    "decision": "决策",
    "fact": "事实",
    "bugfix": "修复",
    "todo": "待办",
    "episode": "会话",
}

_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[一-鿿]{2,}")


def _normalize(value: Any) -> str:
    return " ".join(str(value or "").split())


def content_hash(title: str, content: str) -> str:
    raw = f"{_normalize(title)}\n{_normalize(content)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _date_text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")


def _entry_id(value: Any) -> str:
    raw = getattr(value, "hex", None)
    if isinstance(raw, str):
        return raw[:8]
    return str(value or "")[:8]


def keyword_terms(query: str, limit: int = 8) -> list[str]:
    """轻量关键词：英文/标识符整词，中文额外补二元组。"""
    terms: list[str] = []
    for raw in _WORD_RE.findall(query or ""):
        value = raw.lower()
        if value not in terms:
            terms.append(value)
        if len(raw) >= 4 and all("一" <= char <= "鿿" for char in raw):
            for index in range(len(raw) - 1):
                bigram = raw[index : index + 2]
                if bigram not in terms:
                    terms.append(bigram)
        if len(terms) >= limit:
            break
    return terms[:limit]


def render_memory_index(
    entries: Sequence[Any], max_chars: int = 1200
) -> str:
    """把记忆渲染成紧凑索引；不包含 content 全文。"""
    if max_chars <= 0:
        return ""
    lines: list[str] = []
    for entry in entries:
        kind = str(getattr(entry, "kind", "") or "")
        label = KIND_LABELS.get(kind, kind or "记忆")
        title = _normalize(getattr(entry, "title", ""))
        if not title:
            continue
        date_text = _date_text(getattr(entry, "created_at", ""))
        files = getattr(entry, "files", None) or []
        file_text = _normalize(files[0]) if files else ""
        line = f"[#{_entry_id(getattr(entry, 'id', ''))}] {label} · {title}"
        if date_text:
            line += f" · {date_text}"
        if file_text:
            line += f" · {file_text}"
        if len(line) > max_chars:
            line = line[:max_chars]
        candidate = "\n".join([*lines, line])
        if len(candidate) > max_chars:
            if not lines:
                lines.append(line)
            break
        lines.append(line)
    return "\n".join(lines)


def _strip_auto_block(text: str) -> str:
    start = text.find(CORE_AUTO_START)
    if start == -1:
        return text
    end = text.find(CORE_AUTO_END, start)
    if end == -1:
        return text[:start]
    return text[:start] + text[end + len(CORE_AUTO_END) :]


def compose_core_memory(
    manual: str,
    entries: Sequence[CoreMemoryEntry],
    *,
    limit: int = MEMORY_LIMIT,
) -> str:
    """保留手工行，只重写自动块；自动条目按内容去重并受总预算限制。"""
    manual_block = _strip_auto_block(manual or "").strip()
    manual_norm = _normalize(manual_block)
    manual_lines = [line for line in manual_block.splitlines() if line.strip()]

    auto_lines: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        title = _normalize(getattr(entry, "title", ""))
        if not title or title in seen:
            continue
        if title.lower() in manual_norm.lower():
            continue
        seen.add(title)
        source = _entry_id(getattr(entry, "id", ""))
        suffix = f"（来源 #{source}）" if source else ""
        auto_lines.append(
            f"- {_date_text(getattr(entry, 'created_at', ''))}: {title}{suffix}"
        )

    built: list[str] = []
    for line in auto_lines:
        candidate_lines = [*built, line]
        auto_block = "\n".join(
            [CORE_AUTO_START, *candidate_lines, CORE_AUTO_END]
        )
        full = f"{manual_block}\n\n{auto_block}" if manual_block else auto_block
        if len(full) > limit:
            break
        built.append(line)

    if built:
        auto_block = "\n".join([CORE_AUTO_START, *built, CORE_AUTO_END])
        text = f"{manual_block}\n\n{auto_block}" if manual_block else auto_block
        return text[:limit]

    if manual_lines:
        return ("\n".join(manual_lines) + "\n")[:limit]
    return ""


def _workspace_clause(workspace_id: uuid.UUID | None) -> Any:
    if workspace_id is None:
        return MemoryEntry.workspace_id.is_(None)
    return MemoryEntry.workspace_id == workspace_id


def _active_scope_filter(workspace_id: uuid.UUID, scope: str | None = None) -> Any:
    if scope == "project":
        return and_(
            MemoryEntry.scope == "project",
            MemoryEntry.workspace_id == workspace_id,
        )
    if scope == "global":
        return and_(
            MemoryEntry.scope == "global",
            MemoryEntry.workspace_id.is_(None),
        )
    return or_(
        and_(
            MemoryEntry.scope == "project",
            MemoryEntry.workspace_id == workspace_id,
        ),
        and_(
            MemoryEntry.scope == "global",
            MemoryEntry.workspace_id.is_(None),
        ),
    )


def _entry_text(draft: MemoryDraft) -> str:
    return f"{draft.title}\n{draft.content}"


async def create_memory(
    db: AsyncSession,
    workspace_id: uuid.UUID | None,
    draft: MemoryDraft,
    *,
    scope: str = "project",
    source: str = "auto",
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    agent_run_id: uuid.UUID | None = None,
    pinned: bool = False,
    embedder: Any | None = None,
    dedupe: bool = True,
) -> MemoryEntry:
    """写入一条归档记忆；完全相同的 hash 或高度相似的向量直接复用。"""
    if scope not in {"project", "global"}:
        raise ValueError(f"unknown memory scope: {scope}")
    if scope == "project" and workspace_id is None:
        raise ValueError("project memory requires workspace_id")
    if scope == "global":
        workspace_id = None

    digest = content_hash(draft.title, draft.content)
    if dedupe:
        existing = (
            await db.scalars(
                select(MemoryEntry)
                .where(
                    MemoryEntry.content_hash == digest,
                    MemoryEntry.scope == scope,
                    _workspace_clause(workspace_id),
                    MemoryEntry.superseded_by.is_(None),
                    MemoryEntry.archived_at.is_(None),
                )
                .limit(1)
            )
        ).first()
        if existing is not None:
            if pinned:
                existing.pinned = True
            existing.importance = max(existing.importance or 1, draft.importance)
            existing.confidence = max(existing.confidence or 0.0, draft.confidence)
            await db.flush()
            return existing

    embedding: list[float] | None = None
    embedding_model: str | None = None
    try:
        active_embedder = embedder or get_embedder()
        vectors = await active_embedder.embed([_entry_text(draft)])
        if vectors:
            embedding = vectors[0]
            embedding_model = active_embedder.name
    except Exception:
        logger.warning("memory embedding failed; storing without vector", exc_info=True)
    if embedding is not None and len(embedding) != settings.embedding_dim:
        logger.warning(
            "memory embedding dimension %s does not match column %s",
            len(embedding),
            settings.embedding_dim,
        )
        embedding = None
        embedding_model = None

    if dedupe and embedding is not None:
        distance = MemoryEntry.embedding.cosine_distance(embedding)
        similar = (
            await db.scalars(
                select(MemoryEntry)
                .where(
                    MemoryEntry.scope == scope,
                    _workspace_clause(workspace_id),
                    MemoryEntry.superseded_by.is_(None),
                    MemoryEntry.archived_at.is_(None),
                    MemoryEntry.embedding.is_not(None),
                    distance < 0.08,
                )
                .order_by(distance)
                .limit(1)
            )
        ).first()
        if similar is not None:
            similar.importance = max(
                similar.importance or 1, draft.importance
            )
            similar.confidence = max(
                similar.confidence or 0.0, draft.confidence
            )
            if pinned:
                similar.pinned = True
            if len(draft.content) > len(similar.content or ""):
                similar.content = draft.content[:1500]
                similar.content_hash = digest
                similar.embedding = embedding
                similar.embedding_model = embedding_model
            await db.flush()
            return similar

    entry = MemoryEntry(
        workspace_id=workspace_id,
        scope=scope,
        kind=draft.kind,
        title=draft.title[:200],
        content=draft.content[:1500],
        files=list(draft.files)[:10],
        tags=list(draft.tags)[:8],
        source=source,
        conversation_id=conversation_id,
        message_id=message_id,
        agent_run_id=agent_run_id,
        importance=max(1, min(5, int(draft.importance))),
        confidence=max(0.0, min(1.0, float(draft.confidence))),
        pinned=pinned,
        embedding=embedding,
        embedding_model=embedding_model,
        content_hash=digest,
    )
    db.add(entry)
    await db.flush()
    return entry


async def persist_observations(
    db: AsyncSession,
    workspace_id: uuid.UUID | None,
    drafts: Sequence[MemoryDraft],
    *,
    source: str = "auto",
    conversation_id: uuid.UUID | None = None,
    message_id: uuid.UUID | None = None,
    agent_run_id: uuid.UUID | None = None,
    embedder: Any | None = None,
) -> list[MemoryEntry]:
    entries: list[MemoryEntry] = []
    for draft in drafts:
        entries.append(
            await create_memory(
                db,
                workspace_id,
                draft,
                source=source,
                conversation_id=conversation_id,
                message_id=message_id,
                agent_run_id=agent_run_id,
                embedder=embedder,
            )
        )
    await db.flush()
    return entries


async def supersede(
    db: AsyncSession, old: MemoryEntry, new_id: uuid.UUID
) -> None:
    old.superseded_by = new_id
    await db.flush()


def _recency(created_at: datetime | None, now: datetime) -> float:
    if created_at is None:
        return 0.0
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    age_days = max(0.0, (now - created_at).total_seconds() / 86400)
    return 0.5 ** (age_days / 30)


def _path_matches(files: Sequence[Any] | None, path: str | None) -> bool:
    if not files or not path:
        return False
    wanted = path.replace("\\", "/").strip()
    return any(str(item).replace("\\", "/").strip() == wanted for item in files)


async def _keyword_search(
    db: AsyncSession, base: Any, query: str, limit: int = 20
) -> list[MemoryEntry]:
    terms = keyword_terms(query)
    if not terms:
        return []
    clauses = []
    for term in terms:
        pattern = f"%{term}%"
        clauses.append(MemoryEntry.title.ilike(pattern))
        clauses.append(MemoryEntry.content.ilike(pattern))
    statement = (
        base.where(or_(*clauses))
        .order_by(MemoryEntry.importance.desc(), MemoryEntry.created_at.desc())
        .limit(limit)
    )
    return list((await db.scalars(statement)).all())


async def retrieve_memories(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    query: str,
    *,
    path: str | None = None,
    limit: int = 8,
    embedder: Any | None = None,
    kinds: Sequence[str] | None = None,
    scopes: Sequence[str] | None = None,
    pinned: bool | None = None,
) -> list[MemoryHit]:
    """项目 + 全局记忆的混合检索；embedding 失败时退化为关键词。"""
    query = (query or "").strip()
    if not query or limit <= 0:
        return []

    base = select(MemoryEntry).where(
        _active_scope_filter(workspace_id),
        MemoryEntry.superseded_by.is_(None),
        MemoryEntry.archived_at.is_(None),
    )
    if kinds:
        base = base.where(MemoryEntry.kind.in_(list(kinds)))
    if scopes:
        base = base.where(MemoryEntry.scope.in_(list(scopes)))
    if pinned is not None:
        base = base.where(MemoryEntry.pinned.is_(pinned))

    vector_rows: list[MemoryEntry] = []
    try:
        active_embedder = embedder or get_embedder()
        vectors = await active_embedder.embed([query])
        if vectors:
            statement = (
                base.where(MemoryEntry.embedding.is_not(None))
                .order_by(MemoryEntry.embedding.cosine_distance(vectors[0]))
                .limit(20)
            )
            vector_rows = list((await db.scalars(statement)).all())
    except Exception:
        logger.warning("memory vector search failed; using keywords", exc_info=True)

    keyword_rows = await _keyword_search(db, base, query, limit=20)

    merged: dict[uuid.UUID, dict[str, Any]] = {}
    for source, rows in (("vector", vector_rows), ("keyword", keyword_rows)):
        for rank, entry in enumerate(rows, start=1):
            info = merged.setdefault(
                entry.id, {"entry": entry, "score": 0.0, "sources": []}
            )
            info["score"] += 1.0 / (60 + rank)
            if source not in info["sources"]:
                info["sources"].append(source)

    now = datetime.now(timezone.utc)
    hits: list[MemoryHit] = []
    seen_hashes: set[str] = set()
    for info in merged.values():
        entry: MemoryEntry = info["entry"]
        if entry.content_hash in seen_hashes:
            continue
        seen_hashes.add(entry.content_hash)
        score = float(info["score"])
        score += 0.15 * (max(1, min(5, int(entry.importance or 3))) / 5)
        score += 0.10 * _recency(entry.created_at, now)
        score += 0.05 * _path_matches(entry.files, path)
        score += 0.05 * (min(entry.use_count or 0, 10) / 10)
        hits.append(
            MemoryHit(entry=entry, score=score, sources=list(info["sources"]))
        )

    hits.sort(key=lambda item: item.score, reverse=True)
    return hits[:limit]


async def mark_used(db: AsyncSession, ids: Sequence[uuid.UUID]) -> None:
    if not ids:
        return
    await db.execute(
        update(MemoryEntry)
        .where(MemoryEntry.id.in_(list(ids)))
        .values(
            use_count=MemoryEntry.use_count + 1,
            last_used_at=datetime.now(timezone.utc),
        )
    )
    await db.flush()


def memory_entry_to_core(entry: MemoryEntry) -> CoreMemoryEntry:
    created = entry.created_at
    if isinstance(created, datetime):
        created = created.date()
    return CoreMemoryEntry(id=entry.id, title=entry.title, created_at=created)


async def write_core_memory(
    root: str | Path,
    entries: Sequence[CoreMemoryEntry],
    *,
    limit: int | None = None,
) -> Path:
    path = project_memory_path(Path(root))
    try:
        manual = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        manual = ""
    text = compose_core_memory(
        manual, entries, limit=limit or settings.memory_core_limit
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def refresh_core_memory(
    db: AsyncSession, workspace_id: uuid.UUID, root: str | Path
) -> Path:
    rows = (
        await db.scalars(
            select(MemoryEntry)
            .where(
                MemoryEntry.workspace_id == workspace_id,
                MemoryEntry.scope == "project",
                MemoryEntry.superseded_by.is_(None),
                MemoryEntry.archived_at.is_(None),
                # core memory 以 role=system 注入提示词，只允许操作员确认过
                # 的内容（审计发现：模型写入/自动抽取不得晋升为 system 指令）。
                MemoryEntry.source == "user",
                or_(
                    MemoryEntry.pinned.is_(True),
                    and_(
                        MemoryEntry.importance >= 4,
                        MemoryEntry.use_count >= 3,
                    ),
                ),
            )
            .order_by(
                MemoryEntry.pinned.desc(),
                MemoryEntry.importance.desc(),
                MemoryEntry.use_count.desc(),
                MemoryEntry.created_at.desc(),
            )
            .limit(30)
        )
    ).all()
    return await write_core_memory(
        root, [memory_entry_to_core(entry) for entry in rows]
    )


async def write_global_core_memory(
    entries: Sequence[CoreMemoryEntry],
    *,
    limit: int | None = None,
) -> Path:
    path = global_memory_path()
    try:
        manual = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        manual = ""
    text = compose_core_memory(
        manual, entries, limit=limit or settings.memory_core_limit
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


async def refresh_global_core_memory(db: AsyncSession) -> Path:
    rows = (
        await db.scalars(
            select(MemoryEntry)
            .where(
                MemoryEntry.workspace_id.is_(None),
                MemoryEntry.scope == "global",
                MemoryEntry.superseded_by.is_(None),
                MemoryEntry.archived_at.is_(None),
                # 与 refresh_core_memory 相同：system 级内容只来自操作员。
                MemoryEntry.source == "user",
                or_(
                    MemoryEntry.pinned.is_(True),
                    and_(
                        MemoryEntry.importance >= 4,
                        MemoryEntry.use_count >= 3,
                    ),
                ),
            )
            .order_by(
                MemoryEntry.pinned.desc(),
                MemoryEntry.importance.desc(),
                MemoryEntry.use_count.desc(),
                MemoryEntry.created_at.desc(),
            )
            .limit(30)
        )
    ).all()
    return await write_global_core_memory(
        [memory_entry_to_core(entry) for entry in rows]
    )


async def list_entries(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    limit: int = 100,
    offset: int = 0,
    kind: str | None = None,
    scope: str | None = None,
    pinned: bool | None = None,
) -> list[MemoryEntry]:
    if limit <= 0:
        return []
    statement = select(MemoryEntry).where(
        _active_scope_filter(workspace_id, scope),
        MemoryEntry.superseded_by.is_(None),
        MemoryEntry.archived_at.is_(None),
    )
    if kind:
        statement = statement.where(MemoryEntry.kind == kind)
    if pinned is not None:
        statement = statement.where(MemoryEntry.pinned.is_(pinned))
    statement = (
        statement.order_by(
            MemoryEntry.pinned.desc(), MemoryEntry.created_at.desc()
        )
        .offset(max(0, offset))
        .limit(limit)
    )
    return list((await db.scalars(statement)).all())


async def count_entries(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    kind: str | None = None,
    scope: str | None = None,
    pinned: bool | None = None,
) -> int:
    statement = select(func.count()).select_from(MemoryEntry).where(
        _active_scope_filter(workspace_id, scope),
        MemoryEntry.superseded_by.is_(None),
        MemoryEntry.archived_at.is_(None),
    )
    if kind:
        statement = statement.where(MemoryEntry.kind == kind)
    if pinned is not None:
        statement = statement.where(MemoryEntry.pinned.is_(pinned))
    return int(await db.scalar(statement) or 0)


async def search_entries(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    query: str,
    *,
    limit: int = 20,
    offset: int = 0,
    kind: str | None = None,
    scope: str | None = None,
    pinned: bool | None = None,
    path: str | None = None,
) -> list[MemoryHit]:
    if limit <= 0:
        return []
    hits = await retrieve_memories(
        db,
        workspace_id,
        query,
        limit=limit + max(0, offset),
        kinds=[kind] if kind else None,
        scopes=[scope] if scope else None,
        pinned=pinned,
        path=path,
    )
    return hits[max(0, offset) : max(0, offset) + limit]


async def get_entries_by_ids(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    ids: Sequence[uuid.UUID | str],
) -> list[MemoryEntry]:
    wanted_full: list[uuid.UUID] = []
    wanted_prefixes: list[str] = []
    order: list[str] = []

    for item in ids:
        if item is None:
            continue
        if isinstance(item, uuid.UUID):
            wanted_full.append(item)
            order.append(str(item))
        else:
            raw = str(item).lstrip('#').strip().lower()
            if not raw:
                continue
            try:
                parsed = uuid.UUID(raw)
                wanted_full.append(parsed)
                order.append(str(parsed))
            except ValueError:
                wanted_prefixes.append(raw)
                order.append(raw)

    if not wanted_full and not wanted_prefixes:
        return []

    rows = (
        await db.scalars(
            select(MemoryEntry).where(
                _active_scope_filter(workspace_id),
                MemoryEntry.superseded_by.is_(None),
                MemoryEntry.archived_at.is_(None),
            )
        )
    ).all()

    found: dict[str, MemoryEntry] = {}
    for row in rows:
        row_uuid_str = str(row.id).lower()
        row_hex = row.id.hex.lower()
        for u in wanted_full:
            if row.id == u:
                found[str(u)] = row
        for prefix in wanted_prefixes:
            if row_hex.startswith(prefix) or row_uuid_str.startswith(prefix):
                found[prefix] = row

    res: list[MemoryEntry] = []
    seen: set[uuid.UUID] = set()
    for key in order:
        if key in found:
            entry = found[key]
            if entry.id not in seen:
                seen.add(entry.id)
                res.append(entry)
    return res


async def update_entry(
    db: AsyncSession,
    entry: MemoryEntry,
    *,
    title: str | None = None,
    content: str | None = None,
    kind: str | None = None,
    files: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
    importance: int | None = None,
    pinned: bool | None = None,
    embedder: Any | None = None,
) -> MemoryEntry:
    text_changed = False
    if title is not None:
        entry.title = title[:200]
        text_changed = True
    if content is not None:
        entry.content = content[:1500]
        text_changed = True
    if kind is not None:
        entry.kind = kind
    if files is not None:
        entry.files = [str(item)[:200] for item in files][:10]
    if tags is not None:
        entry.tags = [str(item)[:100] for item in tags][:8]
    if importance is not None:
        entry.importance = max(1, min(5, int(importance)))
    if pinned is not None:
        entry.pinned = pinned
    if text_changed:
        entry.content_hash = content_hash(entry.title, entry.content)
        embedding: list[float] | None = None
        embedding_model: str | None = None
        try:
            active_embedder = embedder or get_embedder()
            vectors = await active_embedder.embed(
                [f"{entry.title}\n{entry.content}"]
            )
            if vectors:
                embedding = vectors[0]
                embedding_model = active_embedder.name
        except Exception:
            logger.warning(
                "memory embedding failed after update", exc_info=True
            )
        if embedding is not None and len(embedding) == settings.embedding_dim:
            entry.embedding = embedding
            entry.embedding_model = embedding_model
        else:
            entry.embedding = None
            entry.embedding_model = None
    await db.flush()
    return entry


async def archive_entry(db: AsyncSession, entry: MemoryEntry) -> None:
    entry.archived_at = datetime.now(timezone.utc)
    await db.flush()


async def delete_entry(db: AsyncSession, entry: MemoryEntry) -> None:
    await db.delete(entry)
    await db.flush()


def entry_index_dict(entry: MemoryEntry) -> dict[str, Any]:
    return {
        "id": str(entry.id),
        "scope": entry.scope,
        "kind": entry.kind,
        "title": entry.title,
        "created_at": entry.created_at.isoformat() if entry.created_at else "",
        "files": list(entry.files or []),
        "source": entry.source,
        "importance": entry.importance,
    }


def entry_full_dict(entry: MemoryEntry) -> dict[str, Any]:
    data = entry_index_dict(entry)
    data.update(
        {
            "content": entry.content,
            "tags": list(entry.tags or []),
            "confidence": entry.confidence,
            "use_count": entry.use_count,
        }
    )
    return data


async def existing_titles(
    db: AsyncSession, workspace_id: uuid.UUID, *, limit: int = 30
) -> list[str]:
    rows = await db.scalars(
        select(MemoryEntry.title)
        .where(
            or_(
                and_(
                    MemoryEntry.scope == "project",
                    MemoryEntry.workspace_id == workspace_id,
                ),
                and_(
                    MemoryEntry.scope == "global",
                    MemoryEntry.workspace_id.is_(None),
                ),
            ),
            MemoryEntry.superseded_by.is_(None),
            MemoryEntry.archived_at.is_(None),
        )
        .order_by(MemoryEntry.created_at.desc())
        .limit(limit)
    )
    return [str(title) for title in rows.all()]


async def enqueue_job(
    db: AsyncSession,
    workspace_id: uuid.UUID | None,
    kind: str,
    payload: dict[str, Any],
    *,
    dedupe_key: str | None = None,
) -> MemoryJob:
    if dedupe_key:
        existing = (
            await db.scalars(
                select(MemoryJob)
                .where(MemoryJob.dedupe_key == dedupe_key)
                .limit(1)
            )
        ).first()
        if existing is not None:
            return existing
    job = MemoryJob(
        workspace_id=workspace_id,
        kind=kind,
        payload=payload,
        dedupe_key=dedupe_key,
    )
    db.add(job)
    await db.flush()
    return job

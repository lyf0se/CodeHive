from __future__ import annotations

import logging
import operator
import uuid
from dataclasses import dataclass, field
from functools import reduce
from typing import Any, Sequence

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.kb.embeddings import get_embedder, tokenize
from app.models.index import Chunk, Relation, RepoFile, Symbol

logger = logging.getLogger(__name__)

RRF_K = 60
MAX_CONTEXT_TOKENS = 6000


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    path: str
    start_line: int
    end_line: int
    score: float
    sources: list[str] = field(default_factory=list)
    symbol_name: str | None = None
    symbol_id: uuid.UUID | None = None
    content: str = ""

    @property
    def preview(self) -> str:
        return _preview(self.content)

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": str(self.chunk_id),
            "symbol_id": str(self.symbol_id) if self.symbol_id else None,
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "score": round(self.score, 4),
            "sources": list(self.sources),
            "symbol_name": self.symbol_name,
            "preview": self.preview,
        }


def _preview(content: str, limit: int = 400) -> str:
    lines = [
        line
        for line in content.splitlines()
        if not line.startswith(("# file:", "# symbol:", "# signature:", "// file:", "// symbol:", "// signature:"))
    ]
    text = "\n".join(lines).strip()
    return text[:limit] + ("..." if len(text) > limit else "")


def query_terms(query: str, limit: int = 6) -> list[str]:
    seen: list[str] = []
    for token in tokenize(query):
        if len(token) < 2 or token in seen:
            continue
        seen.append(token)
        if len(seen) >= limit:
            break
    return seen


def _fuse(
    fused: dict[uuid.UUID, dict[str, Any]],
    rows: Sequence[Any],
    weight: float,
    source: str,
) -> None:
    for rank, row in enumerate(rows, start=1):
        chunk_id = row[0]
        entry = fused.setdefault(
            chunk_id,
            {"row": row, "score": 0.0, "sources": []},
        )
        entry["score"] += weight / (RRF_K + rank)
        if source not in entry["sources"]:
            entry["sources"].append(source)


def _select_columns():
    return (
        Chunk.id,
        Chunk.content,
        Chunk.start_line,
        Chunk.end_line,
        RepoFile.path,
        Symbol.name,
        Chunk.symbol_id,
    )


async def _fetch_all(db: AsyncSession, statement: Any) -> list[Any]:
    """Run a read query inside a savepoint so a failure cannot poison the session."""
    async with db.begin_nested():
        result = await db.execute(statement)
        return list(result.all())


async def hybrid_search(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    query: str,
    top_k: int = 8,
    embedder: Any | None = None,
) -> list[RetrievedChunk]:
    embedder = embedder or get_embedder()
    fused: dict[uuid.UUID, dict[str, Any]] = {}
    terms = query_terms(query)

    base = (
        select(*_select_columns())
        .join(RepoFile, RepoFile.id == Chunk.file_id)
        .outerjoin(Symbol, Symbol.id == Chunk.symbol_id)
        .where(Chunk.index_job_id == index_job_id)
    )

    try:
        query_vector = (await embedder.embed([query]))[0]
        distance = Chunk.embedding.cosine_distance(query_vector)
        rows = await _fetch_all(
            db, base.where(Chunk.embedding.is_not(None)).order_by(distance).limit(40)
        )
        _fuse(fused, rows, weight=1.0, source="vector")
    except Exception as exc:  # missing pgvector / embedder failure
        logger.warning("vector search failed: %s", exc)

    if terms:
        try:
            patterns = [f"%{term}%" for term in terms]
            match = or_(*[Chunk.content.ilike(pattern) for pattern in patterns])
            score = reduce(
                operator.add,
                [case((Chunk.content.ilike(pattern), 1), else_=0) for pattern in patterns],
            )
            rows = await _fetch_all(
                db,
                base.add_columns(score.label("kw_score"))
                .where(match)
                .order_by(score.desc())
                .limit(40),
            )
            _fuse(fused, rows, weight=1.0, source="keyword")
        except Exception as exc:
            logger.warning("keyword search failed: %s", exc)

    if terms:
        try:
            name_match = or_(
                *[
                    Symbol.name.ilike(f"%{term}%")
                    for term in terms
                ],
                *[
                    Symbol.qualified_name.ilike(f"%{term}%")
                    for term in terms
                ],
            )
            rows = await _fetch_all(
                db,
                base.where(name_match).order_by(Symbol.start_line).limit(30),
            )
            _fuse(fused, rows, weight=1.2, source="symbol")
        except Exception as exc:
            logger.warning("symbol search failed: %s", exc)

    symbol_ids = {
        entry["row"][6]
        for entry in fused.values()
        if entry["row"][6] is not None
    }
    if symbol_ids:
        try:
            neighbor_rows = await _fetch_all(
                db,
                select(Relation.source_symbol_id, Relation.target_symbol_id)
                .where(
                    Relation.index_job_id == index_job_id,
                    or_(
                        Relation.source_symbol_id.in_(symbol_ids),
                        Relation.target_symbol_id.in_(symbol_ids),
                    ),
                )
                .limit(200),
            )
            neighbor_ids = {
                symbol_id
                for source_id, target_id in neighbor_rows
                for symbol_id in (source_id, target_id)
                if symbol_id is not None
            } - symbol_ids
            if neighbor_ids:
                rows = await _fetch_all(
                    db, base.where(Chunk.symbol_id.in_(neighbor_ids)).limit(30)
                )
                _fuse(fused, rows, weight=0.5, source="graph")
        except Exception as exc:
            logger.warning("graph expansion failed: %s", exc)

    ranked = sorted(fused.values(), key=lambda item: item["score"], reverse=True)[:top_k]
    results: list[RetrievedChunk] = []
    for entry in ranked:
        row = entry["row"]
        results.append(
            RetrievedChunk(
                chunk_id=row[0],
                path=row[4],
                start_line=row[2],
                end_line=row[3],
                score=entry["score"],
                sources=entry["sources"],
                symbol_name=row[5],
                symbol_id=row[6],
                content=row[1],
            )
        )
    return results


def pack_context(hits: Sequence[RetrievedChunk], max_tokens: int = MAX_CONTEXT_TOKENS) -> str:
    blocks: list[str] = []
    used = 0
    for hit in hits:
        header = f"### {hit.path}:{hit.start_line}-{hit.end_line}"
        if hit.symbol_name:
            header += f" ({hit.symbol_name})"
        body = hit.content[: max_tokens * 4]
        block = f"{header}\n{body}"
        cost = len(block) // 4
        if used + cost > max_tokens:
            break
        blocks.append(block)
        used += cost
    return "\n\n".join(blocks)


def approximate_tokens(text: str) -> int:
    return max(1, len(text) // 4)

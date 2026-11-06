from __future__ import annotations

import hashlib
import logging
import operator
import uuid
from dataclasses import dataclass, field
from functools import reduce
from typing import Any, Literal, Sequence

from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.kb.embeddings import get_embedder, tokenize
from app.models.index import Chunk, Relation, RepoFile, Symbol

logger = logging.getLogger(__name__)

RRF_K = 60
MAX_CONTEXT_TOKENS = 6000
SEARCH_MODES = ("hybrid", "vector", "keyword")
SearchMode = Literal["hybrid", "vector", "keyword"]
# 开启重排序时的候选窗口，至少是 top_k 的 4 倍。
RERANK_CANDIDATES = 40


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
    # 对应 Chunk.content_hash（models/index.py:137）。build_evidence_pack 把它当
    # artifact_hash 用；空串表示该 hit 未带哈希，由 prepare 侧 resolver 兜底。
    content_hash: str = ""

    @property
    def preview(self) -> str:
        return _preview(self.content)

    def to_dict(self) -> dict[str, Any]:
        # content_hash 刻意不进 to_dict：该字典是 agent-run step payload 的可观察
        # 形状（app/agents/orchestrator.py），R1–R10 未要求改变它。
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
    # content_hash 追加在末尾，保持 row[0..6] 的既有语义不变（第 2 刀 R7）。
    return (
        Chunk.id,
        Chunk.content,
        Chunk.start_line,
        Chunk.end_line,
        RepoFile.path,
        Symbol.name,
        Chunk.symbol_id,
        Chunk.content_hash,
    )


def _row_content_hash(row: Any) -> str:
    """从检索行取 ``Chunk.content_hash``；兼容不含该列的桩行 / 旧形状行。"""
    if len(row) > 7:
        value = row[7]
        if isinstance(value, str) and value:
            return value
    return ""


def _stable_vector_order(rows: Sequence[Any]) -> list[Any]:
    """向量召回的确定性排序：distance 升序，同分按 md5(content)。

    SQL 侧只按 distance 排序（ORDER BY 里加任何次序键都会让 planner 放弃
    pgvector HNSW 的 top-k 索引扫描，退化为全表排序——审计后 CR-03）；
    tie-break 在 Python 侧做，结果序与旧的 SQL `ORDER BY distance, md5()`
    完全一致，评测可复现性不受影响。
    """
    # add_columns 追加的 distance/kw_score 永远是最后一列；用负索引读取，
    # 这样 _select_columns() 增选 content_hash 后该键仍指向同一列。
    return sorted(
        rows,
        key=lambda row: (
            row[-1],
            hashlib.md5(str(row[1]).encode("utf-8")).hexdigest(),
        ),
    )


def rerank_preferred() -> bool:
    """Settings 打开重排序且配置完整时，检索默认带重排。"""
    from app.kb.rerank import Reranker

    return Reranker().enabled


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
    mode: SearchMode = "vector",
    rerank: bool = False,
    reranker: Any | None = None,
) -> list[RetrievedChunk]:
    """在活动索引快照上检索。

    ``mode`` 默认为 ``vector``：30 题 A 组评测（docs/09 12.5、12.7）里
    纯向量在 MRR / Top-1 上稳定优于混合，因此默认关闭关键词与图扩展分支。

    - ``vector``：仅向量召回（默认）
    - ``hybrid``：向量 + 关键词 + 符号名 + 图扩展
    - ``keyword``：仅关键词 + 符号名，不调用 embedding

    ``rerank=True`` 时先取更宽的候选（``RERANK_CANDIDATES``），再交给
    ``app.kb.rerank.Reranker`` 重排后截到 ``top_k``；重排失败自动降级。
    """
    if mode not in SEARCH_MODES:
        raise ValueError(f"unsupported search mode: {mode}")

    fused: dict[uuid.UUID, dict[str, Any]] = {}
    terms = query_terms(query)

    base = (
        select(*_select_columns())
        .join(RepoFile, RepoFile.id == Chunk.file_id)
        .outerjoin(Symbol, Symbol.id == Chunk.symbol_id)
        .where(Chunk.index_job_id == index_job_id)
    )

    if mode in ("hybrid", "vector"):
        embedder = embedder or get_embedder()
        try:
            query_vector = (await embedder.embed([query]))[0]
            distance = Chunk.embedding.cosine_distance(query_vector)
            rows = await _fetch_all(
                db,
                # 只按 distance 排序（CR-03：次序键会击穿 HNSW 索引），
                # 同分 tie-break 由 _stable_vector_order 在 Python 侧完成。
                base.add_columns(distance.label("distance"))
                .where(Chunk.embedding.is_not(None))
                .order_by(distance)
                .limit(40),
            )
            rows = _stable_vector_order(rows)
            _fuse(fused, rows, weight=1.0, source="vector")
        except Exception as exc:  # missing pgvector / embedder failure
            metrics.record("retrieval.vector_fallback")
            logger.warning("vector search failed: %s", exc)

    if mode in ("hybrid", "keyword") and terms:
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
                .order_by(score.desc(), func.md5(Chunk.content))
                .limit(40),
            )
            _fuse(fused, rows, weight=1.0, source="keyword")
        except Exception as exc:
            metrics.record("retrieval.keyword_fallback")
            logger.warning("keyword search failed: %s", exc)

    if mode in ("hybrid", "keyword") and terms:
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
                base.where(name_match)
                .order_by(Symbol.start_line, func.md5(Chunk.content))
                .limit(30),
            )
            _fuse(fused, rows, weight=1.2, source="symbol")
        except Exception as exc:
            metrics.record("retrieval.symbol_fallback")
            logger.warning("symbol search failed: %s", exc)

    if mode == "hybrid":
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
                    .order_by(Relation.source_symbol_id, Relation.target_symbol_id)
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
                        db,
                        base.where(Chunk.symbol_id.in_(neighbor_ids))
                        .order_by(func.md5(Chunk.content))
                        .limit(30),
                    )
                    _fuse(fused, rows, weight=0.5, source="graph")
            except Exception as exc:
                metrics.record("retrieval.graph_fallback")
                logger.warning("graph expansion failed: %s", exc)

    ranked = sorted(fused.values(), key=lambda item: item["score"], reverse=True)
    # 开启重排序时先多留候选，给 reranker 更大的重排空间。
    candidates = ranked[: max(top_k, RERANK_CANDIDATES) if rerank else top_k]
    results: list[RetrievedChunk] = []
    for entry in candidates:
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
                content_hash=_row_content_hash(row),
            )
        )
    if rerank and results:
        results = await _rerank_hits(query, results, top_k, reranker)
    return results[:top_k]


async def _rerank_hits(
    query: str,
    hits: list[RetrievedChunk],
    top_k: int,
    reranker: Any | None = None,
) -> list[RetrievedChunk]:
    """对候选做重排；失败或未启用时原样返回（不中断检索）。"""
    from app.kb.rerank import get_reranker

    ranker = reranker or get_reranker()
    if not getattr(ranker, "available", False):
        return hits
    documents = [_rerank_document(hit) for hit in hits]
    order, scores, status = await ranker.reorder(query, documents, top_k)
    if status != "ok":
        return hits
    reordered = [hits[idx] for idx in order]
    for hit in reordered:
        hit.sources = list(hit.sources) + ["rerank"]
    return reordered


def _rerank_document(hit: RetrievedChunk) -> str:
    """送给 reranker 的文档：保留路径与符号名，正文截断以控制 token。"""
    header = f"{hit.path}:{hit.start_line}-{hit.end_line}"
    if hit.symbol_name:
        header += f" ({hit.symbol_name})"
    return f"{header}\n{hit.content[:1600]}"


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

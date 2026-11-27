"""影响分析：沿符号图做有界遍历，返回上游 / 下游影响与未解析边。

只读，不做推断：每条边带上三态解析状态；解析不到的目标单独放进
``unresolved``，而不是假装它不存在。
"""

from __future__ import annotations

import uuid
from collections import deque
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.kb.relation_meta import relation_confidence, relation_line, relation_origin, relation_sites
from app.models.index import Relation, RepoFile, Symbol

MAX_DEPTH = 3
MAX_NODES = 200

Direction = Literal["in", "out", "both"]


async def analyse(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    symbol_id: uuid.UUID,
    depth: int = 2,
    direction: Direction = "both",
) -> dict[str, Any]:
    root = (
        await db.execute(
            select(Symbol, RepoFile.path)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(Symbol.id == symbol_id, Symbol.index_job_id == index_job_id)
        )
    ).first()
    if root is None:
        raise NotFoundError("symbol_not_found", f"symbol {symbol_id} is not in the active index")

    depth = max(1, min(int(depth), MAX_DEPTH))
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    unresolved: dict[str, dict[str, Any]] = {}
    seen_edges: set[tuple[str, str, str]] = set()
    visited: set[uuid.UUID] = {symbol_id}
    queue: deque[tuple[uuid.UUID, int]] = deque([(symbol_id, 0)])
    truncated = False

    while queue:
        current, level = queue.popleft()
        if level >= depth:
            continue
        if len(nodes) >= MAX_NODES:
            truncated = True
            break

        conditions = []
        if direction in ("in", "both"):
            conditions.append(Relation.target_symbol_id == current)
        if direction in ("out", "both"):
            conditions.append(Relation.source_symbol_id == current)
        relations = (
            (
                await db.execute(
                    select(Relation)
                    .where(Relation.index_job_id == index_job_id, or_(*conditions))
                    .limit(400)
                )
            )
            .scalars()
            .all()
        )
        if not relations:
            continue

        neighbour_ids = {
            other
            for relation in relations
            for other in (
                relation.target_symbol_id
                if relation.source_symbol_id == current
                else relation.source_symbol_id,
            )
            if other is not None
        }
        symbol_rows = {}
        if neighbour_ids:
            symbol_rows = {
                symbol.id: (symbol, path)
                for symbol, path in (
                    await db.execute(
                        select(Symbol, RepoFile.path)
                        .join(RepoFile, RepoFile.id == Symbol.file_id)
                        .where(Symbol.id.in_(neighbour_ids))
                    )
                ).all()
            }

        for relation in relations:
            # 判断这条边相对当前节点是入还是出
            if relation.source_symbol_id == current:
                edge_direction, other_id = "out", relation.target_symbol_id
            else:
                edge_direction, other_id = "in", relation.source_symbol_id

            if other_id is None or other_id not in symbol_rows:
                unresolved.setdefault(
                    str(relation.id),
                    {
                        "source": str(relation.source_symbol_id),
                        "target_name": relation.target_name,
                        "type": relation.type,
                        "resolution_status": relation.resolution_status,
                        "depth": level + 1,
                        "line": relation_line(relation.meta),
                        "origin": relation_origin(relation.meta),
                        "confidence": relation_confidence(relation.meta),
                    },
                )
                continue

            neighbour, path = symbol_rows[other_id]
            edge_key = (
                str(relation.source_symbol_id),
                str(relation.target_symbol_id),
                relation.type,
            )
            if edge_key not in seen_edges:
                seen_edges.add(edge_key)
                edges.append(
                    {
                        "source": str(relation.source_symbol_id),
                        "target": str(relation.target_symbol_id),
                        "type": relation.type,
                        "resolution_status": relation.resolution_status,
                        "depth": level + 1,
                        "line": relation_line(relation.meta),
                        "sites": relation_sites(relation.meta),
                        "origin": relation_origin(relation.meta),
                        "confidence": relation_confidence(relation.meta),
                    }
                )

            key = str(neighbour.id)
            if key not in nodes:
                nodes[key] = {
                    "symbol_id": key,
                    "name": neighbour.name,
                    "qualified_name": neighbour.qualified_name,
                    "kind": neighbour.kind,
                    "path": path or "",
                    "start_line": neighbour.start_line,
                    "end_line": neighbour.end_line,
                    "depth": level + 1,
                    "direction": edge_direction,
                    "relation_type": relation.type,
                    "resolution_status": relation.resolution_status,
                }
            if neighbour.id not in visited:
                visited.add(neighbour.id)
                queue.append((neighbour.id, level + 1))

    return {
        "root": {
            "symbol_id": str(root[0].id),
            "name": root[0].name,
            "qualified_name": root[0].qualified_name,
            "kind": root[0].kind,
            "path": root[1],
            "start_line": root[0].start_line,
            "end_line": root[0].end_line,
        },
        "depth": depth,
        "direction": direction,
        "nodes": sorted(nodes.values(), key=lambda item: (item["depth"], item["qualified_name"])),
        "edges": edges,
        "unresolved": list(unresolved.values()),
        "truncated": truncated,
    }

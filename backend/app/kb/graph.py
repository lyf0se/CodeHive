"""符号图的有界遍历：邻居、最短调用路径与符号路径。

只做只读查询，不在这里做推断。关系本身的三态与 provenance 由索引阶段写入，
调用方按需过滤；图遍历不会把未解析边当成已解析边。
"""

from __future__ import annotations

import uuid
from typing import Iterable, Literal, Sequence

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.index import Relation, RepoFile, Symbol

Direction = Literal["in", "out", "both"]

PATH_TYPES = ("calls", "extends", "implements", "overrides")
NEIGHBOR_TYPES = (*PATH_TYPES, "imports")


async def load_symbols(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    symbol_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, Symbol]:
    ids = list(dict.fromkeys(symbol_ids))
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Symbol).where(
                Symbol.index_job_id == index_job_id,
                Symbol.id.in_(ids),
            )
        )
    ).scalars()
    return {symbol.id: symbol for symbol in rows}


async def symbol_paths(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    symbol_ids: Iterable[uuid.UUID],
) -> dict[uuid.UUID, str]:
    ids = list(dict.fromkeys(symbol_ids))
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Symbol.id, RepoFile.path)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(
                Symbol.index_job_id == index_job_id,
                Symbol.id.in_(ids),
            )
        )
    ).all()
    return {symbol_id: path for symbol_id, path in rows}


async def fetch_relations(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    symbol_ids: Sequence[uuid.UUID],
    *,
    direction: Direction = "both",
    types: Sequence[str] | None = NEIGHBOR_TYPES,
    limit: int = 1000,
) -> list[Relation]:
    ids = list(dict.fromkeys(symbol_ids))
    if not ids:
        return []
    conditions = []
    if direction in ("in", "both"):
        conditions.append(Relation.target_symbol_id.in_(ids))
    if direction in ("out", "both"):
        conditions.append(Relation.source_symbol_id.in_(ids))
    statement = select(Relation).where(
        Relation.index_job_id == index_job_id,
        or_(*conditions),
    )
    if types:
        statement = statement.where(Relation.type.in_(list(types)))
    statement = statement.order_by(
        Relation.source_symbol_id,
        Relation.target_symbol_id,
        Relation.type,
        Relation.id,
    ).limit(limit)
    return list((await db.execute(statement)).scalars())


async def neighbours(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    symbol_ids: Sequence[uuid.UUID],
    *,
    depth: int = 1,
    direction: Direction = "both",
    types: Sequence[str] | None = NEIGHBOR_TYPES,
    limit: int = 800,
) -> tuple[set[uuid.UUID], list[Relation]]:
    """从一批种子做有界 BFS，返回访问到的符号与关系。"""
    visited: set[uuid.UUID] = set(symbol_ids)
    collected: list[Relation] = []
    frontier = set(symbol_ids)
    for _ in range(max(1, depth)):
        if not frontier:
            break
        relations = await fetch_relations(
            db,
            index_job_id,
            sorted(frontier),
            direction=direction,
            types=types,
            limit=limit,
        )
        next_frontier: set[uuid.UUID] = set()
        for relation in relations:
            collected.append(relation)
            if relation.source_symbol_id in frontier and relation.target_symbol_id is not None:
                if relation.target_symbol_id not in visited:
                    next_frontier.add(relation.target_symbol_id)
            if relation.target_symbol_id in frontier:
                if relation.source_symbol_id not in visited:
                    next_frontier.add(relation.source_symbol_id)
        visited.update(next_frontier)
        frontier = next_frontier
    return visited, collected


async def shortest_path(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    *,
    max_depth: int = 6,
    types: Sequence[str] | None = PATH_TYPES,
) -> tuple[list[uuid.UUID], list[Relation]]:
    """有向最短路径；只沿已解析边，找不到就返回空。"""
    if source_id == target_id:
        return [source_id], []

    visited: set[uuid.UUID] = {source_id}
    parent: dict[uuid.UUID, tuple[uuid.UUID, Relation]] = {}
    frontier: set[uuid.UUID] = {source_id}
    for _ in range(max(1, max_depth)):
        relations = await fetch_relations(
            db,
            index_job_id,
            sorted(frontier),
            direction="out",
            types=types,
            limit=2000,
        )
        next_frontier: set[uuid.UUID] = set()
        for relation in relations:
            target = relation.target_symbol_id
            if target is None or target in visited:
                continue
            parent[target] = (relation.source_symbol_id, relation)
            if target == target_id:
                nodes = [target_id]
                edges: list[Relation] = []
                cursor = target_id
                while cursor != source_id:
                    previous, edge = parent[cursor]
                    edges.append(edge)
                    nodes.append(previous)
                    cursor = previous
                nodes.reverse()
                edges.reverse()
                return nodes, edges
            next_frontier.add(target)
        visited.update(next_frontier)
        frontier = next_frontier
        if not frontier:
            break
    return [], []

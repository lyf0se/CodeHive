"""`explore_code` 的检索引擎：一次返回源码、调用路径与影响面。

设计目标（见 docs/23-code-graph-borrowings.md）：

- 一个工具替代 `search_code + read_file` 的循环；
- 返回带行号的**原文**，而不是 400 字摘要；
- 点名符号尽量完整，邻居只给签名，预算不够时在顶部说明；
- 调用路径/影响面来自符号图，未解析边如实单列。

这里是只读逻辑，不修改索引；所有文件读取都走 `resolve_within`。
"""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import PathEscapeError, is_binary_bytes, resolve_within
from app.kb.freshness import FreshnessReport, check_files
from app.kb.graph import (
    NEIGHBOR_TYPES,
    PATH_TYPES,
    fetch_relations,
    load_symbols,
    neighbours,
    shortest_path,
    symbol_paths,
)
from app.kb.hot_graph import (
    HotGraphOverlay,
    HotSymbol,
    _norm_path,
    get_hot_graph,
)
from app.kb.registry import detect_language
from app.kb.relation_meta import relation_confidence, relation_line, relation_origin
from app.kb.retrieval import hybrid_search, query_terms
from app.models.index import Relation, RepoFile, Symbol

MAX_ANCHORS = 40
MAX_FILES = 8
MAX_BLOCKS_PER_FILE = 3
MAX_NEIGHBOUR_BLOCKS = 10
MAX_FULL_LINES = 200
MAX_LINE_CHARS = 500
DEFAULT_BUDGET = 6000

_NOISE_UNRESOLVED = {
    "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple",
    "print", "sum", "min", "max", "any", "all", "enumerate", "range", "zip",
    "sorted", "reversed", "getattr", "setattr", "hasattr", "isinstance",
    "issubclass", "super", "type", "object", "open", "format", "join",
    "append", "extend", "get", "keys", "values", "items", "update",
    "Exception", "ValueError", "RuntimeError", "TypeError", "KeyError",
    "dumps", "loads", "Path",
}

_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{2,}")
_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|java)\b")
_TYPE_WEIGHTS = {
    "calls": 1.0,
    "extends": 0.9,
    "implements": 0.9,
    "overrides": 0.9,
    "imports": 0.45,
}


@dataclass(slots=True)
class Anchor:
    symbol: Symbol | HotSymbol
    path: str
    score: float
    reason: str
    distance: int = 0


@dataclass(slots=True)
class SourceBlock:
    symbol: Symbol | HotSymbol | None
    path: str
    start_line: int
    end_line: int
    score: float
    full: bool
    title: str
    reason: str = ""


@dataclass(slots=True)
class ExploreResult:
    found: bool
    context: str
    citations: list[dict[str, Any]]
    anchors: list[Anchor] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    truncated: bool = False
    freshness: FreshnessReport = field(default_factory=FreshnessReport)


@dataclass(slots=True)
class _FileHit:
    path: str
    start_line: int
    end_line: int
    score: float


def _normalize_symbol_arg(value: Any) -> str:
    return str(value or "").strip().strip("`'\"")


def _query_paths(query: str) -> list[str]:
    return list(dict.fromkeys(match.group(0) for match in _PATH_RE.finditer(query or "")))


def _query_identifiers(query: str, limit: int = 8) -> list[str]:
    values: list[str] = []
    for match in _IDENTIFIER_RE.finditer(query or ""):
        value = match.group(0).strip(".")
        if not value or value.lower() in {"the", "and", "for", "with", "from", "this", "that"}:
            continue
        if value not in values:
            values.append(value)
        if len(values) >= limit:
            break
    return values


async def _lookup_symbols(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    term: str,
    *,
    limit: int = 12,
) -> list[tuple[Symbol, str]]:
    term = _normalize_symbol_arg(term)
    if not term:
        return []
    simple = term.rsplit(".", 1)[-1]
    base = (
        select(Symbol, RepoFile.path)
        .join(RepoFile, RepoFile.id == Symbol.file_id)
        .where(Symbol.index_job_id == index_job_id)
    )
    exact = (
        await db.execute(
            base.where(
                or_(
                    Symbol.qualified_name == term,
                    Symbol.name == simple,
                )
            )
            .order_by(
                case(
                    (Symbol.qualified_name == term, 0),
                    (Symbol.name == simple, 1),
                    else_=2,
                ),
                Symbol.qualified_name,
            )
            .limit(limit)
        )
    ).all()
    if exact:
        return list(exact)
    rows = (
        await db.execute(
            base.where(
                or_(
                    Symbol.name.ilike(f"%{simple}%"),
                    Symbol.qualified_name.ilike(f"%{term}%"),
                )
            )
            .order_by(Symbol.name, Symbol.qualified_name)
            .limit(limit)
        )
    ).all()
    return list(rows)


def _symbol_match_score(symbol: Symbol | HotSymbol, term: str) -> float:
    term = term.strip()
    simple = term.rsplit(".", 1)[-1]
    if symbol.qualified_name == term:
        return 125
    if symbol.qualified_name.endswith("." + term):
        return 120
    if symbol.name == term:
        return 110
    if symbol.name == simple:
        return 95
    return 70


def _is_exact_symbol_match(symbol: Symbol | HotSymbol, term: str) -> bool:
    """判断符号是否精确匹配检索词（全限定名、后缀限定名或短名相等）。"""
    simple = term.rsplit(".", 1)[-1]
    return (
        symbol.qualified_name == term
        or symbol.qualified_name.endswith("." + term)
        or symbol.name == term
        or symbol.name == simple
    )


async def _lookup_symbols_with_hot(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    root: Path,
    hot: HotGraphOverlay,
    term: str,
    *,
    limit: int = 12,
) -> list[tuple[Symbol | HotSymbol, str]]:
    """合并 DB 冷层与热层符号查找结果，热层有效文件完全取代对应 DB 旧符号。"""
    cleaned = _normalize_symbol_arg(term)
    if not cleaned:
        return []
    db_rows = await _lookup_symbols(db, index_job_id, cleaned, limit=limit)
    filtered_db = [
        (sym, sym_path)
        for sym, sym_path in db_rows
        if not hot.has_valid_parsed(root, sym_path)
    ]
    hot_rows = hot.lookup_symbols(root, cleaned, limit=limit)

    has_exact = any(
        _is_exact_symbol_match(sym, cleaned) for sym, _ in filtered_db
    ) or any(_is_exact_symbol_match(sym, cleaned) for sym, _ in hot_rows)
    if has_exact:
        # 存在精确命中时收敛掉热层纯子串模糊匹配，与 DB _lookup_symbols 语义对齐。
        hot_rows = [
            (sym, sym_path)
            for sym, sym_path in hot_rows
            if _is_exact_symbol_match(sym, cleaned)
        ]

    merged: list[tuple[Symbol | HotSymbol, str]] = []
    seen_ids: set[uuid.UUID] = set()
    for sym, sym_path in (*hot_rows, *filtered_db):
        if sym.id in seen_ids:
            continue
        seen_ids.add(sym.id)
        merged.append((sym, sym_path))
    merged.sort(
        key=lambda item: (-_symbol_match_score(item[0], cleaned), item[0].qualified_name)
    )
    return merged[:limit]


def _resolve_hot_target(
    root: Path,
    hot: HotGraphOverlay,
    source_path: str,
    target_name: str,
) -> tuple[HotSymbol, str] | None:
    """在热层同文件或工作区中为热层关系边定位目标符号。"""
    cleaned = target_name.strip()
    if not cleaned:
        return None
    norm_source = _norm_path(source_path)
    for sym, sym_path in hot.symbols_for_path(root, norm_source, limit=200):
        if sym_path != norm_source or sym.kind == "module":
            continue
        if (
            sym.qualified_name == cleaned
            or sym.qualified_name.endswith("." + cleaned)
            or sym.name == cleaned
        ):
            return sym, sym_path

    for sym, sym_path in hot.lookup_symbols(root, cleaned, limit=4):
        if sym.kind == "module":
            continue
        if (
            sym.qualified_name == cleaned
            or sym.qualified_name.endswith("." + cleaned)
            or sym.name == cleaned
        ):
            return sym, sym_path
    return None


def _expand_hot_neighbours(
    root: Path,
    hot: HotGraphOverlay,
    anchors: dict[uuid.UUID, Anchor],
    seeds: Sequence[Anchor],
) -> None:
    """沿热层文件最新出边关系补充 1 跳邻接符号，不依赖冷层 DB 入库。"""
    for seed in seeds:
        if not getattr(seed.symbol, "is_hot", False):
            continue
        for relation in hot.file_relations(root, seed.path):
            if relation.source_qualified_name != seed.symbol.qualified_name:
                continue
            if relation.type not in NEIGHBOR_TYPES:
                continue
            resolved = _resolve_hot_target(root, hot, seed.path, relation.target_name)
            if resolved is None:
                continue
            target_sym, target_path = resolved
            if target_sym.id in anchors:
                continue
            weight = _TYPE_WEIGHTS.get(relation.type, 0.4)
            score = seed.score * 0.55 * weight
            _add_anchor(
                anchors,
                target_sym,
                target_path,
                score,
                "neighbor",
                distance=1,
            )


def _penalized_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{normalized}"
        or normalized.startswith("tests/")
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith("Test.java")
        or "/src/test/" in f"/{normalized}"
        or "/vendor/" in f"/{normalized}"
        or "/node_modules/" in f"/{normalized}"
    )


def _add_anchor(
    anchors: dict[uuid.UUID, Anchor],
    symbol: Symbol | HotSymbol,
    path: str,
    score: float,
    reason: str,
    distance: int = 0,
) -> None:
    if reason in ("query", "search", "neighbor") and _penalized_path(path):
        score *= 0.35
    existing = anchors.get(symbol.id)
    if existing is None or score > existing.score:
        anchors[symbol.id] = Anchor(
            symbol=symbol,
            path=path,
            score=score,
            reason=reason,
            distance=distance,
        )


async def explore(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    root: Path,
    *,
    query: str = "",
    symbols: Sequence[str] = (),
    path: str | None = None,
    from_symbol: str | None = None,
    to_symbol: str | None = None,
    depth: int = 2,
    include_source: bool = True,
    token_budget: int = DEFAULT_BUDGET,
) -> ExploreResult:
    """在活动索引与热层叠加视图上执行一次有预算的结构化探索。"""
    depth = max(0, min(int(depth or 0), 3))
    budget_chars = max(1000, min(int(token_budget or DEFAULT_BUDGET), 16000)) * 4
    hot = get_hot_graph()
    anchors: dict[uuid.UUID, Anchor] = {}
    file_hits: list[_FileHit] = []
    path_edges: list[Relation] = []
    path_note = ""

    explicit_terms = [_normalize_symbol_arg(item) for item in symbols if _normalize_symbol_arg(item)]
    for term in explicit_terms:
        for symbol, symbol_path in await _lookup_symbols_with_hot(
            db, index_job_id, root, hot, term
        ):
            _add_anchor(
                anchors,
                symbol,
                symbol_path,
                _symbol_match_score(symbol, term),
                "named",
            )

    explicit_path = _norm_path(path) if path else ""
    if not explicit_path:
        query_paths = _query_paths(query)
        explicit_path = _norm_path(query_paths[0]) if query_paths else ""
    if explicit_path:
        file_rows = list(
            (
                await db.execute(
                    select(RepoFile)
                    .where(
                        RepoFile.index_job_id == index_job_id,
                        or_(
                            RepoFile.path == explicit_path,
                            RepoFile.path.endswith("/" + explicit_path),
                            RepoFile.path.like(f"{explicit_path.rstrip('/')}/%"),
                        ),
                    )
                    .order_by(RepoFile.path)
                    .limit(40)
                )
            ).scalars()
        )
        file_ids = [row.id for row in file_rows]
        if file_ids:
            symbol_rows = (
                await db.execute(
                    select(Symbol, RepoFile.path)
                    .join(RepoFile, RepoFile.id == Symbol.file_id)
                    .where(Symbol.file_id.in_(file_ids))
                    .order_by(Symbol.start_line)
                    .limit(60)
                )
            ).all()
            for symbol, symbol_path in symbol_rows:
                if hot.has_valid_parsed(root, symbol_path):
                    continue
                _add_anchor(anchors, symbol, symbol_path, 90, "path")
        for hot_symbol, hot_path in hot.symbols_for_path(root, explicit_path):
            _add_anchor(anchors, hot_symbol, hot_path, 90, "path")

    if query:
        for term in query_terms(query, limit=6):
            for symbol, symbol_path in await _lookup_symbols_with_hot(
                db, index_job_id, root, hot, term, limit=5
            ):
                exact = symbol.name.lower() == term.lower()
                _add_anchor(
                    anchors,
                    symbol,
                    symbol_path,
                    80 if exact else 48,
                    "query",
                )
        for term in _query_identifiers(query):
            for symbol, symbol_path in await _lookup_symbols_with_hot(
                db, index_job_id, root, hot, term, limit=5
            ):
                _add_anchor(
                    anchors,
                    symbol,
                    symbol_path,
                    _symbol_match_score(symbol, term),
                    "query",
                )
        try:
            hits = await hybrid_search(
                db,
                index_job_id,
                query,
                top_k=8,
                mode="hybrid",
            )
        except Exception:
            hits = []
        hit_symbol_ids = [hit.symbol_id for hit in hits if hit.symbol_id is not None]
        hit_symbols = await load_symbols(db, index_job_id, hit_symbol_ids)
        hit_paths = await symbol_paths(db, index_job_id, hit_symbol_ids)
        for hit in hits:
            if hit.symbol_id is not None and hit.symbol_id in hit_symbols:
                hit_sym = hit_symbols[hit.symbol_id]
                sym_path = hit_paths.get(hit.symbol_id, hit.path)
                if hot.has_valid_parsed(root, sym_path):
                    hot_sym = hot.find_symbol_in_file(
                        root, sym_path, hit_sym.qualified_name
                    )
                    if hot_sym is not None:
                        _add_anchor(
                            anchors,
                            hot_sym,
                            _norm_path(sym_path),
                            55 + min(hit.score * 100, 20),
                            "search",
                        )
                    continue
                _add_anchor(
                    anchors,
                    hit_sym,
                    sym_path,
                    55 + min(hit.score * 100, 20),
                    "search",
                )
            else:
                file_hits.append(
                    _FileHit(
                        path=hit.path,
                        start_line=hit.start_line,
                        end_line=hit.end_line,
                        score=hit.score,
                    )
                )

    if from_symbol and to_symbol:
        source_rows = await _lookup_symbols_with_hot(
            db, index_job_id, root, hot, from_symbol, limit=1
        )
        target_rows = await _lookup_symbols_with_hot(
            db, index_job_id, root, hot, to_symbol, limit=1
        )
        if source_rows and target_rows:
            source_symbol, source_path = source_rows[0]
            target, target_path = target_rows[0]
            nodes, path_edges = await shortest_path(
                db, index_job_id, source_symbol.id, target.id
            )
            if nodes:
                node_symbols = await load_symbols(db, index_job_id, nodes)
                node_paths = await symbol_paths(db, index_job_id, nodes)
                for node_id in nodes:
                    symbol = node_symbols.get(node_id)
                    if symbol is None:
                        continue
                    node_path = node_paths.get(node_id, source_path or target_path)
                    if hot.has_valid_parsed(root, node_path):
                        hot_node = hot.find_symbol_in_file(
                            root, node_path, symbol.qualified_name
                        )
                        if hot_node is None:
                            continue
                        _add_anchor(
                            anchors,
                            hot_node,
                            _norm_path(node_path),
                            120,
                            "path",
                        )
                        continue
                    _add_anchor(
                        anchors,
                        symbol,
                        node_path,
                        120,
                        "path",
                    )
            else:
                path_note = (
                    f"未找到从 `{from_symbol}` 到 `{to_symbol}` 的有向调用路径"
                    f"（最多 {6} 跳，只沿已解析的 calls/extends/implements/overrides）。"
                )
            _add_anchor(anchors, source_symbol, source_path, 125, "named")
            _add_anchor(anchors, target, target_path, 125, "named")

    if depth > 0 and anchors:
        ranked_seeds = sorted(
            anchors.values(), key=lambda item: item.score, reverse=True
        )[:8]
        db_seed_ids = [
            anchor.symbol.id
            for anchor in ranked_seeds
            if not getattr(anchor.symbol, "is_hot", False)
        ]
        if db_seed_ids:
            visited, relations = await neighbours(
                db,
                index_job_id,
                db_seed_ids,
                depth=depth,
                direction="both",
                types=NEIGHBOR_TYPES,
                limit=800,
            )
            new_ids = [symbol_id for symbol_id in visited if symbol_id not in anchors]
            new_symbols = await load_symbols(db, index_job_id, new_ids)
            new_paths = await symbol_paths(db, index_job_id, new_ids)
            for relation in relations:
                for endpoint, other in (
                    (relation.source_symbol_id, relation.target_symbol_id),
                    (relation.target_symbol_id, relation.source_symbol_id),
                ):
                    if other is None or endpoint not in anchors or other in anchors:
                        continue
                    symbol = new_symbols.get(other)
                    if symbol is None:
                        continue
                    other_path = new_paths.get(other, "")
                    weight = _TYPE_WEIGHTS.get(relation.type, 0.4)
                    score = anchors[endpoint].score * 0.55 * weight
                    if other_path and hot.has_valid_parsed(root, other_path):
                        hot_other = hot.find_symbol_in_file(
                            root, other_path, symbol.qualified_name
                        )
                        if hot_other is not None and hot_other.id not in anchors:
                            _add_anchor(
                                anchors,
                                hot_other,
                                _norm_path(other_path),
                                score,
                                "neighbor",
                                distance=1,
                            )
                        continue
                    _add_anchor(
                        anchors,
                        symbol,
                        other_path,
                        score,
                        "neighbor",
                        distance=1,
                    )
        _expand_hot_neighbours(root, hot, anchors, ranked_seeds)

    ranked = sorted(anchors.values(), key=lambda item: item.score, reverse=True)
    selected = ranked[:MAX_ANCHORS]

    if not selected and not file_hits:
        context = _not_found_context(query, explicit_terms)
        return ExploreResult(found=False, context=context, citations=[])

    blocks = _build_blocks(selected, file_hits)
    lines_cache: dict[str, list[str] | None] = {}
    render_ids = [
        anchor.symbol.id
        for anchor in selected
        if not getattr(anchor.symbol, "is_hot", False)
    ] + [edge.source_symbol_id for edge in path_edges] + [
        edge.target_symbol_id for edge in path_edges if edge.target_symbol_id
    ]
    rendered_symbols: dict[uuid.UUID, Symbol | HotSymbol] = dict(
        await load_symbols(db, index_job_id, render_ids)
    )
    rendered_paths: dict[uuid.UUID, str] = dict(
        await symbol_paths(db, index_job_id, render_ids)
    )
    for anchor in selected:
        if getattr(anchor.symbol, "is_hot", False):
            rendered_symbols[anchor.symbol.id] = anchor.symbol
            rendered_paths[anchor.symbol.id] = anchor.path

    context, citations, omitted, truncated = _render(
        query=query,
        blocks=blocks,
        root=root,
        lines_cache=lines_cache,
        budget_chars=budget_chars,
        include_source=include_source,
        path_edges=path_edges,
        path_note=path_note,
        symbols=rendered_symbols,
        paths=rendered_paths,
        impact=await _impact_context(db, index_job_id, selected, root=root, hot=hot),
    )

    freshness = await _freshness(
        root, db, index_job_id, [block.path for block in blocks], hot=hot
    )
    notice = freshness.notice()
    if notice:
        context = notice + "\n\n" + context
    return ExploreResult(
        found=True,
        context=context,
        citations=citations,
        anchors=selected,
        omitted=omitted,
        truncated=truncated,
        freshness=freshness,
    )


def _build_blocks(anchors: Sequence[Anchor], file_hits: Sequence[_FileHit]) -> list[SourceBlock]:
    blocks: list[SourceBlock] = []
    neighbour_blocks = 0
    for anchor in anchors:
        symbol = anchor.symbol
        if symbol.kind in ("module", "package"):
            # 显式点名模块（没有同名符号时）等价于“看这个文件”，但 import 邻居不展开整文件。
            if anchor.reason == "neighbor":
                continue
            blocks.append(
                SourceBlock(
                    symbol=None,
                    path=anchor.path,
                    start_line=1,
                    end_line=max(1, symbol.end_line),
                    score=anchor.score,
                    full=True,
                    title=f"{symbol.name} (module)",
                    reason=anchor.reason,
                )
            )
            continue
        if anchor.reason == "neighbor":
            neighbour_blocks += 1
            if neighbour_blocks > MAX_NEIGHBOUR_BLOCKS:
                continue
        full = anchor.reason in ("named", "path") or anchor.score >= 80
        blocks.append(
            SourceBlock(
                symbol=symbol,
                path=anchor.path,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                score=anchor.score,
                full=full,
                title=f"{symbol.name} ({symbol.kind})",
                reason=anchor.reason,
            )
        )
    for hit in file_hits:
        blocks.append(
            SourceBlock(
                symbol=None,
                path=hit.path,
                start_line=hit.start_line,
                end_line=hit.end_line,
                score=hit.score,
                full=True,
                title="检索命中片段",
                reason="search",
            )
        )
    return _drop_covered(blocks)


def _drop_covered(blocks: list[SourceBlock]) -> list[SourceBlock]:
    """同一个文件里，完整块覆盖的较小块不再重复渲染。"""
    result: list[SourceBlock] = []
    for block in sorted(blocks, key=lambda item: (-item.score, item.path, item.start_line)):
        covered = any(
            other.full
            and other.path == block.path
            and other.start_line <= block.start_line
            and other.end_line >= block.end_line
            for other in result
        )
        if not covered:
            result.append(block)
    return result


def _read_lines(root: Path, path: str, cache: dict[str, list[str] | None]) -> list[str] | None:
    if path in cache:
        return cache[path]
    try:
        target = resolve_within(root, path)
    except (PathEscapeError, OSError, ValueError):
        cache[path] = None
        return None
    if not target.is_file():
        cache[path] = None
        return None
    try:
        data = target.read_bytes()[: settings.max_file_bytes]
    except OSError:
        cache[path] = None
        return None
    if is_binary_bytes(data):
        cache[path] = None
        return None
    cache[path] = data.decode("utf-8", "replace").splitlines()
    return cache[path]


def _numbered(lines: Sequence[str], start: int, end: int) -> tuple[str, int, int]:
    start = max(1, start)
    end = min(max(start, end), len(lines))
    selected = lines[start - 1 : end]
    rendered = "\n".join(
        f"{start + index}\t{line[:MAX_LINE_CHARS]}"
        for index, line in enumerate(selected)
    )
    return rendered, start, end


def _fence_language(path: str) -> str:
    language = detect_language(path)
    return "python" if language == "python" else "java" if language == "java" else ""


def _render_block(
    block: SourceBlock,
    lines: list[str] | None,
) -> tuple[str, int | None, int | None]:
    if block.symbol is None:
        if lines is None:
            return "", None, None
        end_line = block.end_line
        clipped = False
        if end_line - block.start_line + 1 > MAX_FULL_LINES:
            end_line = block.start_line + MAX_FULL_LINES - 1
            clipped = True
        body, start, end = _numbered(lines, block.start_line, end_line)
        header = f"### {block.path}:{start}-{end} — {block.title}\n"
        if clipped:
            header += (
                f"> 文件超过 {MAX_FULL_LINES} 行，只渲染前 {MAX_FULL_LINES} 行；"
                "其余部分用 read_file 或更具体的 `symbols` 查看。\n"
            )
        fence = _fence_language(block.path)
        return f"{header}```{fence}\n{body}\n```\n", start, end

    symbol = block.symbol
    if not block.full:
        signature = (symbol.signature or f"{symbol.kind} {symbol.name}").strip()
        signature = signature.replace("\n", " ")[:MAX_LINE_CHARS]
        fence = _fence_language(block.path)
        header = (
            f"### {block.path}:{symbol.start_line} — {block.title}（仅签名）\n"
        )
        return f"{header}```{fence}\n{symbol.start_line}\t{signature}\n```\n", symbol.start_line, symbol.start_line

    if lines is None:
        return "", None, None
    end_line = symbol.end_line
    clipped = False
    if end_line - symbol.start_line + 1 > MAX_FULL_LINES:
        end_line = symbol.start_line + MAX_FULL_LINES - 1
        clipped = True
    body, start, end = _numbered(lines, symbol.start_line, end_line)
    header = f"### {block.path}:{start}-{end} — {block.title}\n"
    if clipped:
        header += (
            f"> 该符号超过 {MAX_FULL_LINES} 行，只渲染前 {MAX_FULL_LINES} 行；"
            f"其余部分用 `explore_code(symbols=[\"{symbol.name}\"])` 或 read_file 查看。\n"
        )
    fence = _fence_language(block.path)
    return f"{header}```{fence}\n{body}\n```\n", start, end


def _render(
    *,
    query: str,
    blocks: Sequence[SourceBlock],
    root: Path,
    lines_cache: dict[str, list[str] | None],
    budget_chars: int,
    include_source: bool,
    path_edges: Sequence[Relation],
    path_note: str,
    symbols: dict[uuid.UUID, Symbol | HotSymbol],
    paths: dict[uuid.UUID, str],
    impact: str,
) -> tuple[str, list[dict[str, Any]], list[str], bool]:
    header = f"## 探索：{query or '代码上下文'}\n"
    parts: list[str] = [header]
    used = len(header)
    citations: list[dict[str, Any]] = []
    omitted: list[str] = []
    truncated = False

    groups: dict[str, list[SourceBlock]] = {}
    order: list[str] = []
    for block in blocks:
        if block.path not in groups:
            groups[block.path] = []
            order.append(block.path)
        groups[block.path].append(block)

    rendered_files = 0
    for path in order:
        if rendered_files >= MAX_FILES:
            omitted.extend(order[order.index(path) :])
            truncated = True
            break
        file_blocks = sorted(
            groups[path][:MAX_BLOCKS_PER_FILE], key=lambda block: block.start_line
        )
        lines = _read_lines(root, path, lines_cache)
        file_parts: list[str] = []
        file_citations: list[dict[str, Any]] = []
        if include_source:
            for block in file_blocks:
                text, start, end = _render_block(block, lines)
                if not text:
                    continue
                file_parts.append(text)
                if start is not None and end is not None:
                    file_citations.append(
                        {
                            "path": path,
                            "start_line": start,
                            "end_line": end,
                            "score": round(block.score, 4),
                            "symbol_name": block.symbol.name if block.symbol else None,
                        }
                    )
        body = "".join(file_parts)
        if not body:
            continue
        group_text = f"## `{path}`\n\n{body}"
        if used + len(group_text) > budget_chars:
            # 先尝试只保留签名；仍放不下就跳过这个文件。
            signature_parts: list[str] = []
            signature_citations: list[dict[str, Any]] = []
            for block in file_blocks:
                if block.symbol is None:
                    continue
                signature = (block.symbol.signature or block.symbol.name).replace("\n", " ")[:300]
                signature_parts.append(
                    f"### {path}:{block.symbol.start_line} — {block.symbol.name}（仅签名）\n"
                    f"```{_fence_language(path)}\n{block.symbol.start_line}\t{signature}\n```\n"
                )
                signature_citations.append(
                    {
                        "path": path,
                        "start_line": block.symbol.start_line,
                        "end_line": block.symbol.start_line,
                        "score": round(block.score, 4),
                        "symbol_name": block.symbol.name,
                    }
                )
            signature_text = f"## `{path}`\n\n{''.join(signature_parts)}"
            if signature_parts and used + len(signature_text) <= budget_chars:
                parts.append(signature_text)
                used += len(signature_text)
                citations.extend(signature_citations)
                rendered_files += 1
                truncated = True
                continue
            omitted.append(path)
            truncated = True
            continue
        parts.append(group_text)
        used += len(group_text)
        citations.extend(file_citations)
        rendered_files += 1

    if path_edges:
        lines: list[str] = ["## 调用路径"]
        for edge in path_edges:
            source = symbols.get(edge.source_symbol_id)
            target = symbols.get(edge.target_symbol_id) if edge.target_symbol_id else None
            if source is None or target is None:
                continue
            site = relation_line(edge.meta)
            origin = relation_origin(edge.meta) or "extracted"
            confidence = relation_confidence(edge.meta)
            suffix = f", {confidence:.2f}" if origin == "inferred" and confidence else ""
            site_text = f"{paths.get(source.id, '')}:{site}" if site else paths.get(source.id, "")
            lines.append(
                f"- `{source.name}` ({site_text}) → `{target.name}`"
                f" [{edge.type}, {origin}{suffix}]"
            )
        if len(lines) > 1:
            parts.append("\n".join(lines) + "\n")
    if path_note:
        parts.append(path_note + "\n")

    if impact:
        parts.append(impact)

    if truncated or omitted:
        notice = (
            "> ⚠ 输出已按预算截断"
            + (f"，未渲染：{', '.join(dict.fromkeys(omitted))}" if omitted else "")
            + "。可以缩小 `symbols` / `query`，或提高 `token_budget`。\n\n"
        )
        parts.insert(0, notice)

    return "".join(parts), citations, omitted, truncated


def _not_found_context(query: str, symbols: Sequence[str]) -> str:
    hints = "、".join(f"`{item}`" for item in symbols[:5]) or "未提供符号名"
    return (
        f"## 未找到与“{query or hints}”匹配的符号\n\n"
        "没有在当前索引里定位到精确符号。可以：\n"
        f"- 用更具体的 `symbols`（当前：{hints}）重试；\n"
        "- 提供 `path` 限定文件或目录；\n"
        "- 先用 `search_code` 做关键词检索，再用 `explore_code` 取上下文。\n"
    )


async def _impact_context(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    anchors: Sequence[Anchor],
    *,
    root: Path | None = None,
    hot: HotGraphOverlay | None = None,
    limit: int = 3,
) -> str:
    """紧凑影响面：反向 1 跳的调用方 + 正向未解析边 + 热层实时出边。"""
    top_anchors = anchors[:limit]
    if not top_anchors:
        return ""
    # 合成的热层 HotSymbol.id 不存在于 DB 中，只用冷层真实符号 ID 查询关系表。
    db_roots = [
        anchor.symbol.id
        for anchor in top_anchors
        if not getattr(anchor.symbol, "is_hot", False)
    ]
    result = ""
    seen_unresolved: set[tuple[str, str, str]] = set()
    if db_roots:
        incoming = await fetch_relations(
            db,
            index_job_id,
            db_roots,
            direction="in",
            types=PATH_TYPES,
            limit=200,
        )
        if incoming:
            source_ids = {relation.source_symbol_id for relation in incoming}
            source_symbols = await load_symbols(db, index_job_id, source_ids)
            source_paths = await symbol_paths(db, index_job_id, source_ids)
            root_names = {
                anchor.symbol.id: anchor.symbol.name for anchor in top_anchors
            }
            grouped: dict[uuid.UUID, list[Relation]] = {}
            for relation in incoming:
                if relation.target_symbol_id is not None:
                    grouped.setdefault(relation.target_symbol_id, []).append(relation)
            lines = ["## 影响面（反向 1 跳）"]
            for root_id, relations in grouped.items():
                lines.append(
                    f"- `{root_names.get(root_id, str(root_id))}`：{len(relations)} 个调用方"
                )
                for relation in relations[:5]:
                    source = source_symbols.get(relation.source_symbol_id)
                    if source is None:
                        continue
                    site = relation_line(relation.meta)
                    path = source_paths.get(source.id, "")
                    where = f"{path}:{site}" if site else path
                    lines.append(f"  - `{source.name}`（{where}）")
            result = "\n".join(lines) + "\n"

        unresolved = await fetch_relations(
            db,
            index_job_id,
            db_roots,
            direction="out",
            types=PATH_TYPES,
            limit=200,
        )
        unresolved = [
            relation for relation in unresolved if relation.target_symbol_id is None
        ]
        if unresolved:
            lines = ["## 未解析引用"]
            shown = 0
            for relation in unresolved:
                simple = relation.target_name.rsplit(".", 1)[-1]
                if simple.startswith("__") or simple in _NOISE_UNRESOLVED:
                    continue
                site = relation_line(relation.meta)
                source = next(
                    (
                        anchor.symbol
                        for anchor in anchors
                        if anchor.symbol.id == relation.source_symbol_id
                    ),
                    None,
                )
                where = (
                    f"{source.name}（{site}）"
                    if source and site
                    else (source.name if source else "")
                )
                if source is not None:
                    seen_unresolved.add(
                        (source.name, relation.target_name, relation.type)
                    )
                lines.append(f"- `{where}` → `{relation.target_name}`（{relation.type}）")
                shown += 1
                if shown >= 10:
                    break
            if shown:
                result += "\n".join(lines) + "\n"

    if hot is not None and root is not None:
        hot_lines: list[str] = []
        seen_hot_edges: set[tuple[str, str, str, int]] = set()
        for anchor in top_anchors:
            if not getattr(anchor.symbol, "is_hot", False):
                continue
            for rel in hot.file_relations(root, anchor.path):
                if rel.source_qualified_name != anchor.symbol.qualified_name:
                    continue
                if rel.type not in PATH_TYPES:
                    continue
                simple = rel.target_name.rsplit(".", 1)[-1]
                if simple.startswith("__") or simple in _NOISE_UNRESOLVED:
                    continue
                if (anchor.symbol.name, rel.target_name, rel.type) in seen_unresolved:
                    continue
                key = (rel.source_qualified_name, rel.target_name, rel.type, rel.line)
                if key in seen_hot_edges:
                    continue
                seen_hot_edges.add(key)
                where = (
                    f"{anchor.symbol.name}（{rel.line}）"
                    if rel.line
                    else anchor.symbol.name
                )
                hot_lines.append(f"- `{where}` → `{rel.target_name}`（{rel.type}）")
                if len(hot_lines) >= 10:
                    break
            if len(hot_lines) >= 10:
                break
        if hot_lines:
            result += "\n".join(["## 实时调用与引用（热层）", *hot_lines]) + "\n"
    return result


def _collect_fresh_hot_paths(
    hot: HotGraphOverlay,
    root: Path,
    paths: Sequence[str],
) -> set[str]:
    """在工作线程中校验哪些路径拥有与当前磁盘一致且无语法错的热层快照。"""
    return {_norm_path(path) for path in paths if hot.is_snapshot_fresh(root, path)}


async def _freshness(
    root: Path,
    db: AsyncSession,
    index_job_id: uuid.UUID,
    paths: Sequence[str],
    *,
    hot: HotGraphOverlay | None = None,
) -> FreshnessReport:
    unique_paths = list(dict.fromkeys(path for path in paths if path))
    if not unique_paths:
        return FreshnessReport()
    rows = list(
        (
            await db.execute(
                select(RepoFile).where(
                    RepoFile.index_job_id == index_job_id,
                    RepoFile.path.in_(unique_paths),
                )
            )
        ).scalars()
    )
    fresh_hot_paths: set[str] = set()
    if hot is not None:
        fresh_hot_paths = await asyncio.to_thread(
            _collect_fresh_hot_paths, hot, root, unique_paths
        )
    if not fresh_hot_paths:
        return await check_files(root, rows)

    # 已被热层实时覆盖且无语法错的文件不再按冷层旧快照报 stale。
    cold_rows = [row for row in rows if _norm_path(row.path) not in fresh_hot_paths]
    report = await check_files(root, cold_rows)
    if report.stale:
        report.stale = [
            item for item in report.stale if _norm_path(item) not in fresh_hot_paths
        ]
    report.checked += len(fresh_hot_paths)
    return report

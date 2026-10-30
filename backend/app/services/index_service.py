from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import ConflictError
from app.core.security import is_binary_bytes, should_ignore_path
from app.kb.chunking import build_chunks, build_window_chunks
from app.kb.embeddings import get_embedder
from app.kb.registry import plugin_for_path
from app.models.enums import IndexStatus, ResolutionStatus
from app.models.index import (
    Chunk,
    EmbeddingCache,
    FileImport,
    IndexJob,
    Relation,
    RepoFile,
    Symbol,
)
from app.models.workspace import Workspace
from app.services import git_service

logger = logging.getLogger(__name__)

_MAX_EMBED_CHUNKS = 5000
_COMMIT_EVERY_FILES = 25
_EMBED_BATCH = 32
_EMBED_CONCURRENCY = 4
_PARSE_BATCH = 24


def _now() -> datetime:
    return datetime.now(timezone.utc)


def iter_source_files(root: Path, max_files: int) -> Iterator[tuple[str, Path]]:
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        relative_dir = os.path.relpath(dirpath, root)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if not should_ignore_path(
                name if relative_dir == "." else os.path.join(relative_dir, name),
                is_dir=True,
            )
        )
        for filename in sorted(filenames):
            relative = filename if relative_dir == "." else os.path.join(relative_dir, filename)
            relative = relative.replace(os.sep, "/")
            if should_ignore_path(relative):
                continue
            if plugin_for_path(relative) is None:
                continue
            yield relative, Path(dirpath) / filename
            count += 1
            if count >= max_files:
                return


def _read_text(path: Path, max_bytes: int) -> tuple[str | None, int, str | None]:
    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, 0, f"stat error: {exc}"
    if size > max_bytes:
        return None, size, "file too large"
    try:
        data = path.read_bytes()
    except OSError as exc:
        return None, size, f"read error: {exc}"
    if is_binary_bytes(data):
        return None, size, "binary"
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding), size, None
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace"), size, None


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stat_source(absolute: Path) -> tuple[int, int | None]:
    try:
        stat = absolute.stat()
    except OSError:
        return 0, None
    return stat.st_size, stat.st_mtime_ns


def _read_source(
    absolute: Path, max_bytes: int
) -> tuple[str | None, int, str | None, str | None, int | None]:
    """同步读文件 + 哈希；放到线程里执行，避免阻塞事件循环。"""
    text, size, skip_reason = _read_text(absolute, max_bytes)
    try:
        mtime_ns: int | None = absolute.stat().st_mtime_ns
    except OSError:
        mtime_ns = None
    return text, size, skip_reason, (_hash(text) if text is not None else None), mtime_ns


@dataclass(slots=True)
class _PendingFile:
    relative: str
    absolute: Path
    size: int
    mtime_ns: int | None
    language: str | None
    text: str | None = None
    skip_reason: str | None = None
    digest: str | None = None
    indexable: bool = False
    reuse: bool = False
    parsed: Any = None
    chunks: list[Any] | None = None


def _can_shortcut(
    previous: RepoFile | None, size: int, mtime_ns: int | None, language: str | None
) -> bool:
    """mtime + size + 语言都没变时不必读文件，直接复用上一快照的解析结果。"""
    if previous is None or mtime_ns is None or not previous.indexed:
        return False
    meta = previous.meta or {}
    return (
        meta.get("mtime_ns") == mtime_ns
        and previous.size_bytes == size
        and (previous.language or None) == (language or None)
    )


def _parse_source(relative: str, text: str, strategy: str) -> tuple[Any, list[Any]]:
    """同步解析 + 切块（tree-sitter 是 CPU 活）；同样放到线程里。"""
    plugin = plugin_for_path(relative)
    if plugin is None:
        raise ValueError(f"no parser registered for {relative}")
    parsed = plugin.parse(relative, text)
    chunks = (
        build_chunks(parsed, text)
        if strategy == "ast"
        else build_window_chunks(relative, plugin.name, text)
    )
    return parsed, chunks


async def start_index(
    db: AsyncSession,
    workspace: Workspace,
    force: bool = False,
    chunk_strategy: str | None = None,
) -> IndexJob:
    running = await db.scalar(
        select(IndexJob).where(
            IndexJob.workspace_id == workspace.id,
            IndexJob.status.in_([IndexStatus.PENDING.value, IndexStatus.RUNNING.value]),
        )
    )
    if running is not None:
        raise ConflictError(
            "index_running", "an index job is already running for this workspace"
        )

    job = IndexJob(
        workspace_id=workspace.id,
        status=IndexStatus.PENDING.value,
        stats={
            "phase": "queued",
            "force": force,
            "chunk_strategy": chunk_strategy or "ast",
        },
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


async def get_job(db: AsyncSession, job_id: uuid.UUID) -> IndexJob | None:
    return await db.get(IndexJob, job_id)


async def list_jobs(db: AsyncSession, workspace_id: uuid.UUID, limit: int = 20) -> list[IndexJob]:
    result = await db.execute(
        select(IndexJob)
        .where(IndexJob.workspace_id == workspace_id)
        .order_by(IndexJob.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def run_index_job(job_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        job = await db.get(IndexJob, job_id)
        if job is None:
            return
        workspace = await db.get(Workspace, job.workspace_id)
        if workspace is None:
            job.status = IndexStatus.FAILED.value
            job.error_message = "workspace not found"
            await db.commit()
            return

        job.status = IndexStatus.RUNNING.value
        job.started_at = _now()
        job.stats = {**(job.stats or {}), "phase": "scanning"}
        workspace.status = "indexing"
        await db.commit()

        try:
            await _index_workspace(db, job, workspace)
        except Exception as exc:  # keep the previous active snapshot intact
            logger.exception("index job %s failed", job_id)
            await db.rollback()
            failed = await db.get(IndexJob, job_id)
            if failed is not None:
                failed.status = IndexStatus.FAILED.value
                failed.error_message = str(exc)[:4000]
                failed.finished_at = _now()
                failed.stats = {**(failed.stats or {}), "phase": "failed"}
            reloaded = await db.get(Workspace, workspace.id)
            if reloaded is not None:
                reloaded.status = "ready"
            await db.commit()


async def _index_workspace(db: AsyncSession, job: IndexJob, workspace: Workspace) -> None:
    root = Path(workspace.root_path)
    if not root.is_dir():
        raise RuntimeError(f"workspace root is missing: {root}")

    # 增量基线：上一次成功的快照。force=True 或换切块策略时强制全量重建。
    force = bool((job.stats or {}).get("force"))
    strategy = str((job.stats or {}).get("chunk_strategy") or "ast")
    baseline_job_id: uuid.UUID | None = None
    baseline: dict[str, RepoFile] = {}
    if not force and workspace.active_index_job_id is not None:
        previous_job = await db.get(IndexJob, workspace.active_index_job_id)
        previous_strategy = str((previous_job.stats or {}).get("chunk_strategy") or "ast") if previous_job else "ast"
        if (
            previous_job is not None
            and previous_job.status == IndexStatus.COMPLETED.value
            and previous_strategy == strategy
        ):
            baseline_job_id = previous_job.id
            rows = (
                await db.execute(select(RepoFile).where(RepoFile.index_job_id == baseline_job_id))
            ).scalars()
            baseline = {row.path: row for row in rows}

    job.commit_sha = await git_service.current_commit(root)
    files = list(iter_source_files(root, settings.max_workspace_files))
    job.file_count = len(files)
    job.stats = {
        "phase": "parsing",
        "total_files": len(files),
        "incremental": bool(baseline),
        "chunk_strategy": strategy,
    }
    await db.commit()

    language_counts: dict[str, int] = {}
    qualified: dict[str, uuid.UUID] = {}
    by_name: dict[str, list[uuid.UUID]] = {}
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID] = {}
    pending_relations: list[tuple[uuid.UUID, uuid.UUID, str, str, dict[str, Any]]] = []
    symbol_id_map: dict[uuid.UUID, uuid.UUID] = {}
    reused_files: dict[uuid.UUID, uuid.UUID] = {}
    chunk_count = 0
    symbol_count = 0
    indexed_files = 0
    reused_count = 0
    parsed_count = 0
    shortcut_count = 0

    position = 0
    for batch_start in range(0, len(files), _PARSE_BATCH):
        batch = files[batch_start : batch_start + _PARSE_BATCH]
        stats = await asyncio.gather(
            *(asyncio.to_thread(_stat_source, absolute) for _, absolute in batch)
        )

        pending: list[_PendingFile] = []
        read_jobs: list[_PendingFile] = []
        for (relative, absolute), (size, mtime_ns) in zip(batch, stats):
            plugin = plugin_for_path(relative)
            entry = _PendingFile(
                relative=relative,
                absolute=absolute,
                size=size,
                mtime_ns=mtime_ns,
                language=plugin.name if plugin else None,
            )
            previous = baseline.get(relative)
            if _can_shortcut(previous, size, mtime_ns, entry.language):
                assert previous is not None
                shortcut_count += 1
                entry.reuse = True
                entry.digest = previous.content_hash
                entry.skip_reason = previous.skip_reason
                entry.indexable = True
            else:
                read_jobs.append(entry)
            pending.append(entry)

        if read_jobs:
            reads = await asyncio.gather(
                *(
                    asyncio.to_thread(_read_source, entry.absolute, settings.max_file_bytes)
                    for entry in read_jobs
                )
            )
            for entry, (text, size, skip_reason, digest, mtime_ns) in zip(read_jobs, reads):
                entry.text = text
                entry.size = size
                entry.skip_reason = skip_reason
                entry.digest = digest
                entry.mtime_ns = mtime_ns
                entry.indexable = text is not None and plugin_for_path(entry.relative) is not None
                entry.reuse = _should_reuse(
                    baseline.get(entry.relative),
                    digest,
                    size,
                    skip_reason,
                    entry.language,
                    entry.indexable,
                )

        to_parse = [entry for entry in pending if not entry.reuse and entry.indexable]
        if to_parse:
            parsed_results = await asyncio.gather(
                *(
                    asyncio.to_thread(_parse_source, entry.relative, entry.text or "", strategy)
                    for entry in to_parse
                )
            )
            for entry, (parsed, chunks) in zip(to_parse, parsed_results):
                entry.parsed = parsed
                entry.chunks = chunks

        for entry in pending:
            position += 1
            if entry.reuse:
                previous = baseline.get(entry.relative)
                assert previous is not None
                reused_symbols, reused_chunks = await _reuse_file_snapshot(
                    db,
                    job,
                    workspace,
                    previous,
                    entry.relative,
                    entry.language,
                    qualified,
                    by_name,
                    by_file_name,
                    symbol_id_map,
                    reused_files,
                    entry.mtime_ns,
                )
                symbol_count += reused_symbols
                chunk_count += reused_chunks
                if entry.indexable:
                    indexed_files += 1
                if entry.language:
                    language_counts[entry.language] = language_counts.get(entry.language, 0) + 1
                reused_count += 1
            else:
                parsed_count += 1
                text = entry.text or ""
                line_count = text.count("\n") + 1 if text else 0
                file_meta: dict[str, Any] = {}
                if entry.mtime_ns is not None:
                    file_meta["mtime_ns"] = entry.mtime_ns
                repo_file = RepoFile(
                    index_job_id=job.id,
                    workspace_id=workspace.id,
                    path=entry.relative,
                    language=entry.language,
                    size_bytes=entry.size,
                    line_count=line_count,
                    content_hash=entry.digest,
                    is_binary=entry.skip_reason == "binary",
                    indexed=entry.indexable,
                    skip_reason=entry.skip_reason,
                    meta=file_meta,
                )
                db.add(repo_file)
                await db.flush()

                parsed = entry.parsed
                chunks = entry.chunks or []
                if entry.indexable and parsed is not None:
                    if parsed.error:
                        repo_file.meta = {**file_meta, "parse_error": parsed.error}
                    language = entry.language or ""
                    if entry.language:
                        language_counts[entry.language] = language_counts.get(entry.language, 0) + 1

                    symbol_map: dict[str, uuid.UUID] = {}
                    for parsed_symbol in parsed.symbols:
                        symbol = Symbol(
                            index_job_id=job.id,
                            file_id=repo_file.id,
                            name=parsed_symbol.name,
                            qualified_name=parsed_symbol.qualified_name,
                            kind=parsed_symbol.kind,
                            language=language,
                            start_line=parsed_symbol.start_line,
                            end_line=parsed_symbol.end_line,
                            signature=parsed_symbol.signature,
                            docstring=parsed_symbol.docstring,
                            meta=parsed_symbol.meta,
                        )
                        db.add(symbol)
                        await db.flush()
                        symbol_map[parsed_symbol.qualified_name] = symbol.id
                        qualified.setdefault(parsed_symbol.qualified_name, symbol.id)
                        by_name.setdefault(parsed_symbol.name, []).append(symbol.id)
                        by_file_name[(repo_file.id, parsed_symbol.name)] = symbol.id
                        symbol_count += 1

                    for parsed_import in parsed.imports:
                        db.add(
                            FileImport(
                                index_job_id=job.id,
                                file_id=repo_file.id,
                                imported_name=parsed_import.imported_name,
                                resolution_status=ResolutionStatus.UNRESOLVED.value,
                            )
                        )

                    for relation in parsed.relations:
                        source_id = symbol_map.get(relation.source_qualified_name)
                        if source_id is None:
                            continue
                        pending_relations.append(
                            (source_id, repo_file.id, relation.target_name, relation.type, relation.meta)
                        )

                    for chunk in chunks:
                        db.add(
                            Chunk(
                                index_job_id=job.id,
                                file_id=repo_file.id,
                                symbol_id=symbol_map.get(chunk.symbol_qualified_name or ""),
                                content=chunk.content,
                                start_line=chunk.start_line,
                                end_line=chunk.end_line,
                                token_count=chunk.token_count,
                                content_hash=chunk.content_hash,
                                meta={"kind": chunk.kind},
                            )
                        )
                        chunk_count += 1
                    indexed_files += 1

            if position % _COMMIT_EVERY_FILES == 0:
                job.indexed_file_count = indexed_files
                job.symbol_count = symbol_count
                job.chunk_count = chunk_count
                job.stats = {
                    **(job.stats or {}),
                    "phase": "parsing",
                    "processed_files": position,
                    "reused_files": reused_count,
                    "shortcut_files": shortcut_count,
                    "parsed_files": parsed_count,
                    "total_files": len(files),
                }
                await db.commit()

    await db.commit()

    # 未变文件的调用关系也复用，但目标要重新解析——目标可能搬到了新文件。
    if baseline_job_id is not None and reused_files:
        relation_rows = (
            await db.execute(
                select(
                    Relation.source_symbol_id,
                    Relation.source_file_id,
                    Relation.target_name,
                    Relation.type,
                    Relation.meta,
                ).where(
                    Relation.index_job_id == baseline_job_id,
                    Relation.source_file_id.in_(list(reused_files)),
                )
            )
        ).all()
        for row in relation_rows:
            new_source = symbol_id_map.get(row.source_symbol_id)
            new_file = reused_files.get(row.source_file_id)
            if new_source is None or new_file is None:
                continue
            pending_relations.append(
                (new_source, new_file, row.target_name, row.type, row.meta or {})
            )

    job.stats = {**(job.stats or {}), "phase": "embedding"}
    job.indexed_file_count = indexed_files
    job.symbol_count = symbol_count
    job.chunk_count = chunk_count
    await db.commit()
    await _embed_chunks(db, job.id)

    job.stats = {**(job.stats or {}), "phase": "resolving"}
    await db.commit()
    resolved, ambiguous, unresolved = await _persist_relations(
        db, job, pending_relations, qualified, by_name, by_file_name
    )

    job.symbol_count = await db.scalar(
        select(func.count()).select_from(Symbol).where(Symbol.index_job_id == job.id)
    ) or 0
    job.chunk_count = await db.scalar(
        select(func.count()).select_from(Chunk).where(Chunk.index_job_id == job.id)
    ) or 0
    job.relation_count = resolved + ambiguous + unresolved
    job.resolved_count = resolved
    job.ambiguous_count = ambiguous
    job.unresolved_count = unresolved
    job.status = IndexStatus.COMPLETED.value
    job.finished_at = _now()
    job.error_message = None
    job.stats = {
        **(job.stats or {}),
        "phase": "completed",
        "languages": language_counts,
        "chunk_strategy": strategy,
        "reused_files": reused_count,
        "shortcut_files": shortcut_count,
        "parsed_files": parsed_count,
        "removed_files": max(0, len(baseline) - reused_count),
    }

    workspace.active_index_job_id = job.id
    workspace.status = "ready"
    workspace.languages = sorted(language_counts, key=language_counts.get, reverse=True)
    if language_counts:
        workspace.primary_language = max(language_counts, key=language_counts.get)
    await db.commit()


def _should_reuse(
    previous: RepoFile | None,
    digest: str | None,
    size: int,
    skip_reason: str | None,
    language: str | None,
    indexable: bool,
) -> bool:
    """内容、大小、跳过原因与语言都没变时，复用上一快照的解析结果。"""
    if previous is None:
        return False
    return (
        previous.content_hash == digest
        and previous.size_bytes == size
        and (previous.skip_reason or None) == (skip_reason or None)
        and (previous.language or None) == (language or None)
        and previous.indexed == indexable
    )


async def _reuse_file_snapshot(
    db: AsyncSession,
    job: IndexJob,
    workspace: Workspace,
    previous: RepoFile,
    relative: str,
    language: str | None,
    qualified: dict[str, uuid.UUID],
    by_name: dict[str, list[uuid.UUID]],
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID],
    symbol_id_map: dict[uuid.UUID, uuid.UUID],
    reused_files: dict[uuid.UUID, uuid.UUID],
    mtime_ns: int | None = None,
) -> tuple[int, int]:
    """把上一快照里某个未变文件的文件、符号、分块与导入拷进新快照。"""
    new_file_id = uuid.uuid4()
    file_meta = dict(previous.meta or {})
    if mtime_ns is not None:
        # 老快照没有 mtime 时也顺手补上，下一次就能走 stat 短路。
        file_meta["mtime_ns"] = mtime_ns
    await db.execute(
        insert(RepoFile).values(
            id=new_file_id,
            index_job_id=job.id,
            workspace_id=workspace.id,
            path=relative,
            language=language,
            size_bytes=previous.size_bytes,
            line_count=previous.line_count,
            content_hash=previous.content_hash,
            is_binary=previous.is_binary,
            indexed=previous.indexed,
            skip_reason=previous.skip_reason,
            meta=file_meta,
        )
    )
    reused_files[previous.id] = new_file_id

    symbol_rows = (
        await db.execute(
            select(
                Symbol.id,
                Symbol.name,
                Symbol.qualified_name,
                Symbol.kind,
                Symbol.language,
                Symbol.start_line,
                Symbol.end_line,
                Symbol.signature,
                Symbol.docstring,
                Symbol.meta,
            ).where(Symbol.file_id == previous.id)
        )
    ).all()
    if symbol_rows:
        values: list[dict[str, Any]] = []
        for row in symbol_rows:
            new_symbol_id = uuid.uuid4()
            symbol_id_map[row.id] = new_symbol_id
            qualified.setdefault(row.qualified_name, new_symbol_id)
            by_name.setdefault(row.name, []).append(new_symbol_id)
            by_file_name[(new_file_id, row.name)] = new_symbol_id
            values.append(
                {
                    "id": new_symbol_id,
                    "index_job_id": job.id,
                    "file_id": new_file_id,
                    "name": row.name,
                    "qualified_name": row.qualified_name,
                    "kind": row.kind,
                    "language": row.language,
                    "start_line": row.start_line,
                    "end_line": row.end_line,
                    "signature": row.signature,
                    "docstring": row.docstring,
                    "meta": row.meta or {},
                }
            )
        await db.execute(insert(Symbol).values(values))

    chunk_rows = (
        await db.execute(
            select(
                Chunk.symbol_id,
                Chunk.content,
                Chunk.start_line,
                Chunk.end_line,
                Chunk.token_count,
                Chunk.content_hash,
                Chunk.meta,
            ).where(Chunk.file_id == previous.id)
        )
    ).all()
    if chunk_rows:
        await db.execute(
            insert(Chunk).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "index_job_id": job.id,
                        "file_id": new_file_id,
                        "symbol_id": symbol_id_map.get(row.symbol_id) if row.symbol_id else None,
                        "content": row.content,
                        "start_line": row.start_line,
                        "end_line": row.end_line,
                        "token_count": row.token_count,
                        "content_hash": row.content_hash,
                        "meta": row.meta or {},
                    }
                    for row in chunk_rows
                ]
            )
        )

    import_names = (
        await db.execute(select(FileImport.imported_name).where(FileImport.file_id == previous.id))
    ).scalars()
    names = list(import_names)
    if names:
        await db.execute(
            insert(FileImport).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "index_job_id": job.id,
                        "file_id": new_file_id,
                        "imported_name": name,
                        "target_file_id": None,
                        "resolution_status": ResolutionStatus.UNRESOLVED.value,
                    }
                    for name in names
                ]
            )
        )

    return len(symbol_rows), len(chunk_rows)


async def _embed_chunks(db: AsyncSession, job_id: uuid.UUID) -> None:
    rows = (
        await db.execute(
            select(Chunk.id, Chunk.content, Chunk.content_hash)
            .where(Chunk.index_job_id == job_id, Chunk.embedding.is_(None))
            .order_by(Chunk.id)
            .limit(_MAX_EMBED_CHUNKS)
        )
    ).all()
    if not rows:
        return

    embedder = get_embedder()
    unique: dict[str, str] = {}
    chunk_ids_by_hash: dict[str, list[uuid.UUID]] = {}
    for chunk_id, content, content_hash in rows:
        unique.setdefault(content_hash, content)
        chunk_ids_by_hash.setdefault(content_hash, []).append(chunk_id)

    hashes = list(unique)
    existing: dict[str, list[float]] = {}
    for start in range(0, len(hashes), 500):
        batch_hashes = hashes[start : start + 500]
        cached = (
            await db.execute(
                select(EmbeddingCache.content_hash, EmbeddingCache.embedding).where(
                    EmbeddingCache.content_hash.in_(batch_hashes),
                    EmbeddingCache.model == embedder.name,
                )
            )
        ).all()
        for content_hash, vector in cached:
            existing[content_hash] = list(vector)

    missing = [content_hash for content_hash in hashes if content_hash not in existing]
    batches = [
        missing[index : index + _EMBED_BATCH]
        for index in range(0, len(missing), _EMBED_BATCH)
    ]
    semaphore = asyncio.Semaphore(_EMBED_CONCURRENCY)

    async def _embed_batch(batch_hashes: list[str]) -> tuple[list[str], list[list[float]]]:
        async with semaphore:
            vectors = await embedder.embed([unique[hash] for hash in batch_hashes])
            return batch_hashes, vectors

    for batch_hashes, vectors in await asyncio.gather(*(_embed_batch(batch) for batch in batches)):
        for content_hash, vector in zip(batch_hashes, vectors):
            existing[content_hash] = vector
        if vectors:
            await db.execute(
                pg_insert(EmbeddingCache)
                .values(
                    [
                        {
                            "content_hash": content_hash,
                            "model": embedder.name,
                            "dimension": len(vector),
                            "embedding": vector,
                        }
                        for content_hash, vector in zip(batch_hashes, vectors)
                    ]
                )
                .on_conflict_do_nothing(index_elements=["content_hash", "model"])
            )
        await db.commit()

    # 按内容哈希批量写入：增量索引下大量分块直接命中缓存，逐条 get 太慢。
    for content_hash, vector in existing.items():
        if content_hash not in chunk_ids_by_hash:
            continue
        await db.execute(
            update(Chunk)
            .where(
                Chunk.index_job_id == job_id,
                Chunk.content_hash == content_hash,
                Chunk.embedding.is_(None),
            )
            .values(embedding=vector)
        )
    await db.commit()


async def _persist_relations(
    db: AsyncSession,
    job: IndexJob,
    pending: list[tuple[uuid.UUID, uuid.UUID, str, str, dict[str, Any]]],
    qualified: dict[str, uuid.UUID],
    by_name: dict[str, list[uuid.UUID]],
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID],
) -> tuple[int, int, int]:
    resolved = ambiguous = unresolved = 0
    seen: set[tuple[uuid.UUID, str, str]] = set()
    batch: list[Relation] = []

    for source_id, source_file_id, target_name, relation_type, meta in pending:
        key = (source_id, target_name, relation_type)
        if key in seen:
            continue
        seen.add(key)

        target_id, status = _resolve_target(
            target_name, source_file_id, qualified, by_name, by_file_name
        )
        if status == ResolutionStatus.RESOLVED.value:
            resolved += 1
        elif status == ResolutionStatus.AMBIGUOUS.value:
            ambiguous += 1
        else:
            unresolved += 1

        batch.append(
            Relation(
                index_job_id=job.id,
                source_symbol_id=source_id,
                target_symbol_id=target_id,
                target_name=target_name,
                type=relation_type,
                resolution_status=status,
                source_file_id=source_file_id,
                meta=meta,
            )
        )
        if len(batch) >= 500:
            db.add_all(batch)
            await db.commit()
            batch = []

    if batch:
        db.add_all(batch)
        await db.commit()
    return resolved, ambiguous, unresolved


def _resolve_target(
    target_name: str,
    source_file_id: uuid.UUID,
    qualified: dict[str, uuid.UUID],
    by_name: dict[str, list[uuid.UUID]],
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID],
) -> tuple[uuid.UUID | None, str]:
    exact = qualified.get(target_name)
    if exact is not None:
        return exact, ResolutionStatus.RESOLVED.value

    simple = target_name.split(".")[-1]
    same_file = by_file_name.get((source_file_id, simple))
    if same_file is not None:
        return same_file, ResolutionStatus.RESOLVED.value

    candidates = by_name.get(simple, [])
    if len(candidates) == 1:
        return candidates[0], ResolutionStatus.RESOLVED.value
    if len(candidates) > 1:
        return None, ResolutionStatus.AMBIGUOUS.value
    return None, ResolutionStatus.UNRESOLVED.value

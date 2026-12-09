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

from sqlalchemy import func, insert, select, update, bindparam
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import ConflictError
from app.core.security import is_binary_bytes, should_ignore_path
from app.kb.chunking import build_chunks, build_window_chunks
from app.kb.embeddings import get_embedder
from app.kb.hot_graph import get_hot_graph
from app.kb.insights import compute_insights
from app.kb.languages.java_lang import package_or_path
from app.kb.languages.python_lang import module_name_for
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
# 单个 job 最多补算的 chunk 总量（页大小 × 循环）；超出部分计入
# stats["embedding_missing"] 并告警，不再静默截断（审计后 CR-04）。
_MAX_EMBED_TOTAL = 50_000
_COMMIT_EVERY_FILES = 25
_EMBED_BATCH = 32
_EMBED_CONCURRENCY = 4
_PARSE_BATCH = 24
_REFRESH_TASKS: set[asyncio.Task[Any]] = set()


@dataclass(slots=True)
class ImportBinding:
    """源文件里的本地名到目标文件/符号的绑定，用于优先解析跨文件调用。"""

    target_file_id: uuid.UUID
    target_symbol_id: uuid.UUID | None = None
    target_qualified_name: str | None = None
    kind: str = "module"  # module | type | symbol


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
        raise ConflictError("index_running", "an index job is already running for this workspace")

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


def _log_refresh_task(task: asyncio.Task[Any]) -> None:
    _REFRESH_TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("防抖增量冷层刷新后台任务失败", exc_info=exc)


async def trigger_incremental_refresh(
    workspace_id: uuid.UUID,
    root: Path,
    dirty_paths: set[str],
) -> bool:
    """防抖到期后对已有索引的工作区触发一次增量冷层刷新（绝不阻塞主流程）。"""
    if not dirty_paths:
        return False
    try:
        resolved_root = Path(root).expanduser().resolve()
    except OSError:
        return False

    try:
        async with SessionLocal() as db:
            workspace = await db.get(Workspace, workspace_id)
            if workspace is None or workspace.active_index_job_id is None:
                return False
            try:
                ws_root = Path(workspace.root_path).expanduser().resolve()
            except OSError:
                return False
            # worktree 隔离分支写盘不应污染主工作区冷层快照
            if ws_root != resolved_root:
                return False
            try:
                job = await start_index(db, workspace, force=False)
            except ConflictError:
                return False
    except Exception:
        logger.debug("防抖触发冷层增量刷新前校验失败", exc_info=True)
        return False

    task = asyncio.create_task(run_index_job(job.id))
    _REFRESH_TASKS.add(task)
    task.add_done_callback(_log_refresh_task)
    return True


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

        # 提前缓存标量 id：若 _index_workspace 失败并执行 db.rollback()，
        # ORM 实例属性会被标记为过期，后续直接访问 workspace.id 会触发 MissingGreenlet。
        workspace_id = workspace.id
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
                failed.error_message = (str(exc) or exc.__class__.__name__)[:4000]
                failed.finished_at = _now()
                failed.stats = {**(failed.stats or {}), "phase": "failed"}
            reloaded = await db.get(Workspace, workspace_id)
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
        previous_strategy = (
            str((previous_job.stats or {}).get("chunk_strategy") or "ast")
            if previous_job
            else "ast"
        )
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
    files = list(
        await asyncio.to_thread(lambda: list(iter_source_files(root, settings.max_workspace_files)))
    )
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
        for (relative, absolute), (size, mtime_ns) in zip(batch, stats, strict=False):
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
            for entry, (text, size, skip_reason, digest, mtime_ns) in zip(
                read_jobs, reads, strict=False
            ):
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
            for entry, (parsed, chunks) in zip(to_parse, parsed_results, strict=False):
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
                    # 批量插入：先 add 全部符号，再一次 flush 拿回所有 id
                    # （审计后 CR-05：此前每个符号一次 flush，数千次往返）。
                    pending_symbols: list[Symbol] = []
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
                        pending_symbols.append(symbol)
                    if pending_symbols:
                        await db.flush()
                    for symbol, parsed_symbol in zip(pending_symbols, parsed.symbols, strict=False):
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
                                module=parsed_import.module,
                                local_name=parsed_import.bound_name,
                                resolution_status=ResolutionStatus.UNRESOLVED.value,
                            )
                        )

                    for relation in parsed.relations:
                        source_id = symbol_map.get(relation.source_qualified_name)
                        if source_id is None:
                            continue
                        meta = dict(relation.meta or {})
                        if relation.line:
                            meta.setdefault("line", relation.line)
                        if relation.column:
                            meta.setdefault("col", relation.column)
                        meta.setdefault("origin", "extracted")
                        meta.setdefault("confidence", 1.0)
                        pending_relations.append(
                            (source_id, repo_file.id, relation.target_name, relation.type, meta)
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
            meta = dict(row.meta or {})
            meta.setdefault("origin", "extracted")
            meta.setdefault("confidence", 1.0)
            pending_relations.append((new_source, new_file, row.target_name, row.type, meta))

    # import 解析必须在所有文件与符号落库之后、关系解析之前：
    # 它既回填 file_imports.target_file_id，也生成“本地名 -> 目标符号”的绑定。
    import_bindings, imported_symbols, import_stats = await _resolve_imports(db, job)
    job.stats = {**(job.stats or {}), **import_stats, "phase": "embedding"}
    job.indexed_file_count = indexed_files
    job.symbol_count = symbol_count
    job.chunk_count = chunk_count
    await db.commit()
    unembedded = await _embed_chunks(db, job.id)
    if unembedded:
        # CR-04：超过总量上限的剩余 chunk 显式记入 stats，不再静默丢失。
        job.stats = {**(job.stats or {}), "embedding_missing": unembedded}

    job.stats = {**(job.stats or {}), "phase": "resolving"}
    await db.commit()
    resolved, ambiguous, unresolved = await _persist_relations(
        db,
        job,
        pending_relations,
        qualified,
        by_name,
        by_file_name,
        import_bindings,
        imported_symbols,
    )

    job.symbol_count = (
        await db.scalar(
            select(func.count()).select_from(Symbol).where(Symbol.index_job_id == job.id)
        )
        or 0
    )
    job.chunk_count = (
        await db.scalar(select(func.count()).select_from(Chunk).where(Chunk.index_job_id == job.id))
        or 0
    )
    job.relation_count = resolved + ambiguous + unresolved
    job.resolved_count = resolved
    job.ambiguous_count = ambiguous
    job.unresolved_count = unresolved
    try:
        job.stats = {
            **(job.stats or {}),
            "insights": await _compute_job_insights(db, job),
        }
    except Exception:
        logger.warning("graph insights failed for job %s", job.id, exc_info=True)
        job.stats = {**(job.stats or {}), "insights_error": "insights_failed"}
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
    # 冷层新快照落库后清理对应工作区的内存热层，避免旧热层快照继续遮蔽最新冷层
    try:
        get_hot_graph().clear_workspace(root)
    except Exception:
        logger.debug("clear hot graph after index job failed", exc_info=True)


async def _compute_job_insights(db: AsyncSession, job: IndexJob) -> dict[str, Any]:
    files = list(
        (await db.execute(select(RepoFile).where(RepoFile.index_job_id == job.id))).scalars()
    )
    imports = list(
        (await db.execute(select(FileImport).where(FileImport.index_job_id == job.id))).scalars()
    )
    relations = list(
        (await db.execute(select(Relation).where(Relation.index_job_id == job.id))).scalars()
    )
    symbols = list(
        (await db.execute(select(Symbol).where(Symbol.index_job_id == job.id))).scalars()
    )
    return await asyncio.to_thread(compute_insights, files, imports, relations, symbols)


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

    import_rows = (
        await db.execute(
            select(
                FileImport.imported_name,
                FileImport.module,
                FileImport.local_name,
            ).where(FileImport.file_id == previous.id)
        )
    ).all()
    if import_rows:
        await db.execute(
            insert(FileImport).values(
                [
                    {
                        "id": uuid.uuid4(),
                        "index_job_id": job.id,
                        "file_id": new_file_id,
                        "imported_name": imported_name,
                        "module": module or imported_name,
                        "local_name": local_name or imported_name.rsplit(".", 1)[-1],
                        "target_file_id": None,
                        "resolution_status": ResolutionStatus.UNRESOLVED.value,
                    }
                    for imported_name, module, local_name in import_rows
                ]
            )
        )

    return len(symbol_rows), len(chunk_rows)


async def _embed_chunks(db: AsyncSession, job_id: uuid.UUID) -> int:
    """为缺失向量的 chunk 补算 embedding，返回仍缺向量的 chunk 数。

    `_MAX_EMBED_CHUNKS` 是页大小：按页循环直到补完或触及 `_MAX_EMBED_TOTAL`
    总量上限（审计后 CR-04——旧实现只取前 5000 条，其余 chunk 永远没有
    向量，job 却照常 COMPLETED）。超限时调用方把剩余数量写进 job.stats。
    """
    remaining = 0
    embedded_total = 0
    while True:
        rows = (
            await db.execute(
                select(Chunk.id, Chunk.content, Chunk.content_hash)
                .where(Chunk.index_job_id == job_id, Chunk.embedding.is_(None))
                .order_by(Chunk.id)
                .limit(_MAX_EMBED_CHUNKS)
            )
        ).all()
        if not rows:
            break
        await _embed_rows(db, job_id, rows)
        embedded_total += len(rows)
        if embedded_total >= _MAX_EMBED_TOTAL:
            remaining = (
                await db.scalar(
                    select(func.count())
                    .select_from(Chunk)
                    .where(Chunk.index_job_id == job_id, Chunk.embedding.is_(None))
                )
                or 0
            )
            if remaining:
                logger.warning(
                    "embedding cap reached for job %s: %s chunks remain without vectors",
                    job_id,
                    remaining,
                )
            break
    return remaining


async def _embed_rows(db: AsyncSession, job_id: uuid.UUID, rows: list[Any]) -> None:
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
        missing[index : index + _EMBED_BATCH] for index in range(0, len(missing), _EMBED_BATCH)
    ]
    semaphore = asyncio.Semaphore(_EMBED_CONCURRENCY)

    async def _embed_batch(batch_hashes: list[str]) -> tuple[list[str], list[list[float]]]:
        async with semaphore:
            vectors = await embedder.embed([unique[hash] for hash in batch_hashes])
            return batch_hashes, vectors

    for batch_hashes, vectors in await asyncio.gather(*(_embed_batch(batch) for batch in batches)):
        for content_hash, vector in zip(batch_hashes, vectors, strict=False):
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
                        for content_hash, vector in zip(batch_hashes, vectors, strict=False)
                    ]
                )
                .on_conflict_do_nothing(index_elements=["content_hash", "model"])
            )
        await db.commit()

    # 按内容哈希批量回填：executemany 一次往返（审计后 CR-05，此前逐 hash 一条 UPDATE）。
    updates = [
        {"content_hash": content_hash, "embedding": vector}
        for content_hash, vector in existing.items()
        if content_hash in chunk_ids_by_hash
    ]
    if updates:
        # 用 Core 表级 update（而非 ORM 实体）：executemany 批量回填 + 附加
        # WHERE 条件在 ORM 模式下不被支持（bulk update by primary key）。
        # bindparam 名不能用列名本身（SQLAlchemy 保留），加 b_ 前缀。
        await db.execute(
            update(Chunk.__table__)
            .where(
                Chunk.__table__.c.index_job_id == job_id,
                Chunk.__table__.c.content_hash == bindparam("b_content_hash"),
                Chunk.__table__.c.embedding.is_(None),
            )
            .values(embedding=bindparam("b_embedding", type_=Chunk.embedding.type)),
            [{"b_content_hash": u["content_hash"], "b_embedding": u["embedding"]} for u in updates],
        )
    await db.commit()


def _module_keys(path: str, language: str | None) -> list[str]:
    """文件在 import 命名空间里的可匹配键（Python 模块名 / Java 全限定类名）。

    Python 项目常见的布局是仓库根下再套一层源码根（backend/、server/ 等），
    而源码里的 import 往往从源码根开始写（``from app.services import x``）。
    因此同时登记完整模块名和去掉前导段后的后缀，匹配时优先最长前缀。
    """
    if language == "python":
        module = module_name_for(path)
        parts = module.split(".")
        keys = [module]
        for index in range(1, len(parts)):
            suffix = ".".join(parts[index:])
            if suffix:
                keys.append(suffix)
        return list(dict.fromkeys(keys))
    if language == "java":
        package = package_or_path(path)
        stem = Path(path).stem
        return [f"{package}.{stem}" if package else stem]
    return []


def _absolute_python_import(raw: str, source_path: str) -> str:
    """把相对 import（. / ..）转成以工作区根为基准的绝对模块名。"""
    if not raw.startswith("."):
        return raw
    source_module = module_name_for(source_path)
    is_package_init = source_path.replace("\\", "/").endswith("__init__.py")
    base = source_module if is_package_init else source_module.rsplit(".", 1)[0]
    dots = len(raw) - len(raw.lstrip("."))
    rest = raw[dots:]
    parts = [part for part in base.split(".") if part]
    up = max(0, dots - 1)
    if up:
        parts = parts[:-up] if up <= len(parts) else []
    if rest:
        parts.extend(part for part in rest.split(".") if part)
    return ".".join(parts)


def _import_candidates(full: str) -> list[str]:
    """从完整名字逐级去掉尾部，优先匹配最长模块前缀。"""
    parts = [part for part in full.split(".") if part]
    return [".".join(parts[:index]) for index in range(len(parts), 0, -1)]


def _import_sites(meta: dict[str, Any]) -> list[dict[str, int]]:
    raw = meta.get("sites")
    sites: list[dict[str, int]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            line = int(item.get("line") or 0)
            if line <= 0:
                continue
            sites.append({"line": line, "col": int(item.get("col") or 0)})
            if len(sites) >= 20:
                break
    if sites:
        return sites
    line = int(meta.get("line") or 0)
    if line > 0:
        return [{"line": line, "col": int(meta.get("col") or 0)}]
    return []


def _merge_site(meta: dict[str, Any], incoming: dict[str, Any]) -> None:
    """把同一关系的多个调用点合并进 meta，保留原关系行去重。"""
    existing = _import_sites(meta)
    seen = {(site["line"], site["col"]) for site in existing}
    for site in _import_sites(incoming):
        key = (site["line"], site["col"])
        if key in seen:
            continue
        seen.add(key)
        if len(existing) < 20:
            existing.append(site)
    meta["sites"] = existing
    incoming_count = int(incoming.get("site_count") or len(_import_sites(incoming)) or 1)
    meta["site_count"] = int(meta.get("site_count") or 0) + max(1, incoming_count)


def _find_imported_symbol(
    symbols: list[Symbol],
    remainder: str,
    target_file: RepoFile,
    kind: str,
) -> tuple[uuid.UUID | None, str | None, str]:
    """在 import 目标文件里找被导入的符号；找不到就退化为模块绑定。"""
    name = remainder.rsplit(".", 1)[-1] if remainder else Path(target_file.path).stem
    matches = [symbol for symbol in symbols if symbol.name == name]
    if not matches:
        return None, None, "module"
    if kind == "type" or (remainder and matches[0].kind in ("class", "interface", "enum")):
        matches.sort(key=lambda symbol: (symbol.qualified_name.count("."), symbol.start_line))
    if len(matches) == 1:
        symbol = matches[0]
        if symbol.kind == "module":
            return None, symbol.qualified_name, "module"
        return (
            symbol.id,
            symbol.qualified_name,
            ("type" if symbol.kind in ("class", "interface", "enum") else "symbol"),
        )
    shortest = min(symbol.qualified_name.count(".") for symbol in matches)
    preferred = [symbol for symbol in matches if symbol.qualified_name.count(".") == shortest]
    if len(preferred) == 1:
        symbol = preferred[0]
        if symbol.kind == "module":
            return None, symbol.qualified_name, "module"
        return (
            symbol.id,
            symbol.qualified_name,
            ("type" if symbol.kind in ("class", "interface", "enum") else "symbol"),
        )
    return None, None, "module"


async def _resolve_imports(
    db: AsyncSession,
    job: IndexJob,
) -> tuple[
    dict[tuple[uuid.UUID, str], ImportBinding],
    dict[uuid.UUID, list[Symbol]],
    dict[str, Any],
]:
    """两遍解析：先回填 file_imports.target_file_id，再构造本地名绑定。"""
    files = list(
        (await db.execute(select(RepoFile).where(RepoFile.index_job_id == job.id))).scalars()
    )
    file_by_id = {file.id: file for file in files}
    module_to_files: dict[str, list[RepoFile]] = {}
    for file in files:
        if not file.indexed or not file.path:
            continue
        for key in _module_keys(file.path, file.language):
            module_to_files.setdefault(key, []).append(file)

    imports = list(
        (await db.execute(select(FileImport).where(FileImport.index_job_id == job.id))).scalars()
    )
    decisions: list[tuple[FileImport, RepoFile, str, str]] = []
    target_file_ids: set[uuid.UUID] = set()
    counts = {"resolved": 0, "ambiguous": 0, "unresolved": 0}
    for row in imports:
        source = file_by_id.get(row.file_id)
        if source is None:
            counts["unresolved"] += 1
            continue
        # imported_name 包含 from-import 的具体符号（app.models.User），
        # module 只到命名空间；Python 相对导入必须用前者才能定位到 models。
        raw = row.imported_name or row.module
        full = _absolute_python_import(raw, source.path) if source.language == "python" else raw
        matches: list[RepoFile] = []
        matched_key = ""
        remainder = ""
        for candidate in _import_candidates(full):
            candidate_matches = module_to_files.get(candidate) or []
            if candidate_matches:
                matches = candidate_matches
                matched_key = candidate
                remainder = full[len(candidate) :].strip(".")
                break
        if len(matches) == 1:
            target = matches[0]
            row.target_file_id = target.id
            row.resolution_status = ResolutionStatus.RESOLVED.value
            counts["resolved"] += 1
            target_file_ids.add(target.id)
            decisions.append((row, target, remainder, matched_key))
        elif len(matches) > 1:
            row.target_file_id = None
            row.resolution_status = ResolutionStatus.AMBIGUOUS.value
            counts["ambiguous"] += 1
        else:
            row.target_file_id = None
            row.resolution_status = ResolutionStatus.UNRESOLVED.value
            counts["unresolved"] += 1

    symbols_by_file: dict[uuid.UUID, list[Symbol]] = {}
    if target_file_ids:
        symbol_rows = list(
            (
                await db.execute(
                    select(Symbol).where(
                        Symbol.index_job_id == job.id,
                        Symbol.file_id.in_(target_file_ids),
                    )
                )
            ).scalars()
        )
        for symbol in symbol_rows:
            symbols_by_file.setdefault(symbol.file_id, []).append(symbol)

    bindings: dict[tuple[uuid.UUID, str], ImportBinding] = {}
    for row, target, remainder, _matched_key in decisions:
        kind = "type" if target.language == "java" else "module"
        symbol_id, qualified_name, resolved_kind = _find_imported_symbol(
            symbols_by_file.get(target.id, []), remainder, target, kind
        )
        local_name = row.local_name or row.imported_name.rsplit(".", 1)[-1]
        if local_name:
            bindings[(row.file_id, local_name)] = ImportBinding(
                target_file_id=target.id,
                target_symbol_id=symbol_id,
                target_qualified_name=qualified_name,
                kind=resolved_kind,
            )

    await db.commit()
    return bindings, symbols_by_file, {"imports": counts}


def _lookup_bound_symbol(
    binding: ImportBinding,
    target_name: str,
    symbols_by_file: dict[uuid.UUID, list[Symbol]],
) -> tuple[uuid.UUID | None, str]:
    simple = target_name.split(".")[-1]
    symbols = symbols_by_file.get(binding.target_file_id, [])
    matches = [symbol for symbol in symbols if symbol.name == simple]
    if not matches:
        return None, ResolutionStatus.UNRESOLVED.value
    if binding.kind != "module" and binding.target_qualified_name:
        preferred = [
            symbol
            for symbol in matches
            if symbol.qualified_name.startswith(binding.target_qualified_name + ".")
        ]
        if len(preferred) == 1:
            return preferred[0].id, ResolutionStatus.RESOLVED.value
        if len(preferred) > 1:
            return None, ResolutionStatus.AMBIGUOUS.value
    if binding.kind == "module":
        shortest = min(symbol.qualified_name.count(".") for symbol in matches)
        preferred = [symbol for symbol in matches if symbol.qualified_name.count(".") == shortest]
        if len(preferred) == 1:
            return preferred[0].id, ResolutionStatus.RESOLVED.value
        if len(preferred) > 1:
            return None, ResolutionStatus.AMBIGUOUS.value
    if len(matches) == 1:
        return matches[0].id, ResolutionStatus.RESOLVED.value
    return None, ResolutionStatus.AMBIGUOUS.value


async def _persist_relations(
    db: AsyncSession,
    job: IndexJob,
    pending: list[tuple[uuid.UUID, uuid.UUID, str, str, dict[str, Any]]],
    qualified: dict[str, uuid.UUID],
    by_name: dict[str, list[uuid.UUID]],
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID],
    import_bindings: dict[tuple[uuid.UUID, str], ImportBinding],
    symbols_by_file: dict[uuid.UUID, list[Symbol]],
) -> tuple[int, int, int]:
    resolved = ambiguous = unresolved = 0
    seen: dict[tuple[uuid.UUID, str, str], dict[str, Any]] = {}
    batch: list[Relation] = []

    for source_id, source_file_id, target_name, relation_type, raw_meta in pending:
        key = (source_id, target_name, relation_type)
        meta = dict(raw_meta or {})
        existing = seen.get(key)
        if existing is not None:
            _merge_site(existing, meta)
            continue
        meta.setdefault("origin", "extracted")
        meta.setdefault("confidence", 1.0)
        meta["sites"] = _import_sites(meta)
        meta["site_count"] = max(1, int(meta.get("site_count") or 1))
        seen[key] = meta

        target_id, status = _resolve_target(
            target_name,
            source_file_id,
            meta,
            qualified,
            by_name,
            by_file_name,
            import_bindings,
            symbols_by_file,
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
    meta: dict[str, Any],
    qualified: dict[str, uuid.UUID],
    by_name: dict[str, list[uuid.UUID]],
    by_file_name: dict[tuple[uuid.UUID, str], uuid.UUID],
    import_bindings: dict[tuple[uuid.UUID, str], ImportBinding],
    symbols_by_file: dict[uuid.UUID, list[Symbol]],
) -> tuple[uuid.UUID | None, str]:
    exact = qualified.get(target_name)
    if exact is not None:
        return exact, ResolutionStatus.RESOLVED.value

    simple = target_name.split(".")[-1]

    # 1) 被调用的名字本身就是 import 进来的本地名（构造器 / 直接引用）。
    binding = import_bindings.get((source_file_id, target_name)) or import_bindings.get(
        (source_file_id, simple)
    )
    if binding is not None:
        if binding.target_symbol_id is not None:
            return binding.target_symbol_id, ResolutionStatus.RESOLVED.value
        bound_id, bound_status = _lookup_bound_symbol(binding, simple, symbols_by_file)
        if bound_id is not None:
            return bound_id, bound_status

    # 2) 接收者是通过 import 绑定的模块 / 类型：obj.method() / Class.method()。
    receiver = str(meta.get("receiver") or "").strip()
    if receiver:
        receiver_binding = import_bindings.get((source_file_id, receiver)) or import_bindings.get(
            (source_file_id, receiver.rsplit(".", 1)[-1])
        )
        if receiver_binding is not None:
            bound_id, bound_status = _lookup_bound_symbol(receiver_binding, simple, symbols_by_file)
            if bound_id is not None:
                return bound_id, bound_status
            if bound_status == ResolutionStatus.AMBIGUOUS.value:
                return None, bound_status

    same_file = by_file_name.get((source_file_id, simple))
    if same_file is not None:
        return same_file, ResolutionStatus.RESOLVED.value

    candidates = by_name.get(simple, [])
    if len(candidates) == 1:
        return candidates[0], ResolutionStatus.RESOLVED.value
    if len(candidates) > 1:
        return None, ResolutionStatus.AMBIGUOUS.value
    return None, ResolutionStatus.UNRESOLVED.value

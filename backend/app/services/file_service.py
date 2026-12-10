from __future__ import annotations

import mimetypes
import os
import uuid
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError, NotFoundError
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    resolve_within,
    should_ignore_path,
)
from app.kb.registry import detect_language
from app.kb.relation_meta import relation_confidence, relation_origin, relation_sites
from app.models.index import Relation, RepoFile, Symbol
from app.models.workspace import Workspace
from app.schemas.file import (
    FileContent,
    FileEntry,
    ReferenceOut,
    ReferenceSite,
    SymbolOut,
    TreeNode,
)

MAX_EDITOR_CHARS = 400_000
MAX_RAW_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PREVIEW_FILE_BYTES = 20 * 1024 * 1024
PREVIEWABLE_IMAGE_MIMES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
    ".avif": "image/avif",
}
PREVIEWABLE_STATIC_MIMES: dict[str, str] = {
    **PREVIEWABLE_IMAGE_MIMES,
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json; charset=utf-8",
    ".wasm": "application/wasm",
}


def _guard(workspace: Workspace, relative: str) -> Path:
    try:
        path = resolve_within(Path(workspace.root_path), relative)
    except PathEscapeError as exc:
        raise AppError(400, "path_escape", str(exc)) from exc
    relative_normalized = path.relative_to(Path(workspace.root_path).resolve()).as_posix()
    if is_sensitive_relative_path(relative_normalized):
        raise AppError(
            403,
            "path_forbidden",
            "sensitive path is not accessible (VCS metadata or environment files)",
        )
    return path


def _node_for(path: Path, relative: str) -> TreeNode:
    is_dir = path.is_dir()
    size = 0
    if not is_dir:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
    return TreeNode(
        name=path.name or relative,
        path=relative,
        type="dir" if is_dir else "file",
        language=None if is_dir else detect_language(relative),
        size_bytes=size,
        children=[] if is_dir else None,
    )


def _list_children(
    directory: Path, root: Path, depth: int, counter: list[int], max_entries: int
) -> list[TreeNode]:
    entries: list[TreeNode] = []
    try:
        children = sorted(
            os.scandir(directory),
            key=lambda item: (not item.is_dir(), item.name.lower()),
        )
    except OSError as exc:
        raise AppError(400, "directory_unreadable", str(exc)) from exc

    for entry in children:
        if counter[0] >= max_entries:
            break
        relative = str(Path(entry.path).relative_to(root)).replace(os.sep, "/")
        if entry.is_dir():
            if should_ignore_path(relative, is_dir=True):
                continue
        else:
            suffix = Path(entry.name).suffix.lower()
            is_previewable_image = (
                suffix in PREVIEWABLE_IMAGE_MIMES and not is_sensitive_relative_path(relative)
            )
            if not is_previewable_image and should_ignore_path(relative, is_dir=False):
                continue
        node = _node_for(Path(entry.path), relative)
        counter[0] += 1
        if entry.is_dir() and depth > 0:
            node.children = _list_children(Path(entry.path), root, depth - 1, counter, max_entries)
        elif entry.is_dir():
            node.children = None
        entries.append(node)
    return entries


async def build_tree(
    workspace: Workspace,
    relative: str = "",
    depth: int = 2,
    max_entries: int = 3000,
) -> TreeNode:
    root = Path(workspace.root_path).resolve()
    base = _guard(workspace, relative)
    if not base.is_dir():
        raise AppError(400, "not_a_directory", f"{relative or '.'} is not a directory")
    normalized = str(base.relative_to(root)).replace(os.sep, "/")
    node = TreeNode(
        name=base.name or workspace.name,
        path="" if normalized == "." else normalized,
        type="dir",
        children=[],
    )
    node.children = _list_children(base, root, max(depth, 0), [0], max_entries)
    return node


async def resolve_raw_image(workspace: Workspace, relative: str) -> tuple[Path, str]:
    """解析并返回可预览图片的磁盘路径与 MIME 类型（受路径逃逸与体积限制保护）。"""
    path = _guard(workspace, relative)
    if not path.is_file():
        raise NotFoundError("file_not_found", f"file not found: {relative}")
    mime_type = PREVIEWABLE_IMAGE_MIMES.get(path.suffix.lower())
    if not mime_type:
        raise AppError(400, "unsupported_preview_type", "仅支持预览常见图片与 SVG 文件")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise AppError(400, "file_unreadable", str(exc)) from exc
    if size > MAX_RAW_IMAGE_BYTES:
        raise AppError(413, "file_too_large", "图片体积超过 20MB 预览上限")
    return path, mime_type


async def resolve_preview_file(workspace: Workspace, relative: str) -> tuple[Path, str]:
    """解析工作区内可预览静态文件（HTML/JS/CSS/图片等），严格执行路径与敏感文件守卫。"""
    path = _guard(workspace, relative)
    if not path.is_file():
        raise NotFoundError("file_not_found", f"file not found: {relative}")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise AppError(400, "file_unreadable", str(exc)) from exc
    if size > MAX_PREVIEW_FILE_BYTES:
        raise AppError(413, "file_too_large", "预览文件体积超过 20MB 上限")
    suffix = path.suffix.lower()
    mime_type = PREVIEWABLE_STATIC_MIMES.get(suffix)
    if not mime_type:
        guessed, _ = mimetypes.guess_type(path.name)
        mime_type = guessed or "application/octet-stream"
    return path, mime_type


async def read_file(workspace: Workspace, relative: str) -> FileContent:
    path = _guard(workspace, relative)
    if not path.is_file():
        raise NotFoundError("file_not_found", f"file not found: {relative}")
    try:
        size = path.stat().st_size
        data = path.read_bytes()
    except OSError as exc:
        raise AppError(400, "file_unreadable", str(exc)) from exc

    if is_binary_bytes(data):
        return FileContent(
            path=relative,
            language=detect_language(relative),
            content="",
            size_bytes=size,
            line_count=0,
            truncated=False,
            is_binary=True,
        )

    truncated = False
    if len(data) > settings.max_file_bytes:
        data = data[: settings.max_file_bytes]
        truncated = True
    text = data.decode("utf-8", "replace")
    if len(text) > MAX_EDITOR_CHARS:
        text = text[:MAX_EDITOR_CHARS]
        truncated = True
    return FileContent(
        path=relative.replace(os.sep, "/"),
        language=detect_language(relative),
        content=text,
        size_bytes=size,
        line_count=text.count("\n") + 1,
        truncated=truncated,
    )


async def file_symbols(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    path: str,
    *,
    root: Path | str | None = None,
) -> list[SymbolOut]:
    from app.kb.hot_graph import _norm_path, get_hot_graph

    norm_rel = _norm_path(path)
    hot = get_hot_graph()

    # 若热层存在该文件的最新脏快照，优先返回热层实时 AST 符号。
    if root is not None and norm_rel and hot.get_file(root, norm_rel) is not None:
        hot_pairs = hot.symbols_for_path(root, norm_rel, limit=500)
        if hot_pairs:
            return [
                SymbolOut(
                    id=sym.id,
                    name=sym.name,
                    qualified_name=sym.qualified_name,
                    kind=sym.kind,
                    language=sym.language,
                    path=file_path,
                    start_line=sym.start_line,
                    end_line=sym.end_line,
                    signature=sym.signature,
                    docstring=sym.docstring,
                )
                for sym, file_path in hot_pairs
                if sym.kind != "module"
            ]

    rows = (
        await db.execute(
            select(Symbol, RepoFile.path)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(Symbol.index_job_id == index_job_id, RepoFile.path == path)
            .order_by(Symbol.start_line)
        )
    ).all()
    if rows:
        return [
            SymbolOut(
                id=symbol.id,
                name=symbol.name,
                qualified_name=symbol.qualified_name,
                kind=symbol.kind,
                language=symbol.language,
                path=file_path,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                signature=symbol.signature,
                docstring=symbol.docstring,
            )
            for symbol, file_path in rows
        ]

    # 若快照库中尚无该文件（如 Coding Agent 刚新建的文件），即时用热层解析返回符号大纲。
    if root is not None and norm_rel:
        hot.update_file(root, norm_rel)
        hot_pairs = hot.symbols_for_path(root, norm_rel, limit=500)
        return [
            SymbolOut(
                id=sym.id,
                name=sym.name,
                qualified_name=sym.qualified_name,
                kind=sym.kind,
                language=sym.language,
                path=file_path,
                start_line=sym.start_line,
                end_line=sym.end_line,
                signature=sym.signature,
                docstring=sym.docstring,
            )
            for sym, file_path in hot_pairs
            if sym.kind != "module"
        ]
    return []


async def references_for(
    db: AsyncSession, index_job_id: uuid.UUID, symbol_id: uuid.UUID, direction: str = "in"
) -> list[ReferenceOut]:
    filter_column = Relation.target_symbol_id if direction == "in" else Relation.source_symbol_id
    other_column = Relation.source_symbol_id if direction == "in" else Relation.target_symbol_id

    rows = (
        await db.execute(
            select(Relation, Symbol, RepoFile.path)
            .join(Symbol, Symbol.id == other_column)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(Relation.index_job_id == index_job_id, filter_column == symbol_id)
            .limit(200)
        )
    ).all()
    result: list[ReferenceOut] = []
    for relation, symbol, path in rows:
        sites = [ReferenceSite(**site) for site in relation_sites(relation.meta)]
        result.append(
            ReferenceOut(
                relation_type=relation.type,
                resolution_status=relation.resolution_status,
                path=path,
                symbol_name=symbol.name,
                qualified_name=symbol.qualified_name,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                line=sites[0].line if sites else None,
                sites=sites,
                origin=relation_origin(relation.meta),
                confidence=relation_confidence(relation.meta),
            )
        )
    return result


async def search_symbols(
    db: AsyncSession, index_job_id: uuid.UUID, query: str, limit: int = 30
) -> list[SymbolOut]:
    pattern = f"%{query}%"
    rows = (
        await db.execute(
            select(Symbol, RepoFile.path)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(
                Symbol.index_job_id == index_job_id,
                or_(Symbol.name.ilike(pattern), Symbol.qualified_name.ilike(pattern)),
            )
            .order_by(Symbol.name)
            .limit(limit)
        )
    ).all()
    return [
        SymbolOut(
            id=symbol.id,
            name=symbol.name,
            qualified_name=symbol.qualified_name,
            kind=symbol.kind,
            language=symbol.language,
            path=path,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            signature=symbol.signature,
            docstring=symbol.docstring,
        )
        for symbol, path in rows
    ]


async def search_files(
    db: AsyncSession, index_job_id: uuid.UUID, query: str, limit: int = 40
) -> list[FileEntry]:
    """快速打开用的文件检索：按路径子串匹配已索引文件。"""
    statement = select(RepoFile.path, RepoFile.language).where(
        RepoFile.index_job_id == index_job_id
    )
    value = query.strip()
    if value:
        escaped = value.replace("%", r"\%").replace("_", r"\_")
        statement = statement.where(RepoFile.path.ilike(f"%{escaped}%", escape="\\"))
    statement = statement.order_by(RepoFile.path).limit(limit)
    rows = (await db.execute(statement)).all()
    return [FileEntry(path=path, language=language) for path, language in rows]


async def write_file(workspace: Workspace, relative: str, content: str) -> FileContent:
    """保存编辑器内容；只允许写普通文本文件，路径沿用读取时的守卫。"""
    if len(content) > MAX_EDITOR_CHARS:
        raise AppError(413, "file_too_large", f"内容超过 {MAX_EDITOR_CHARS} 字符上限")
    path = _guard(workspace, relative)
    if not path.is_file():
        raise NotFoundError("file_not_found", f"file not found: {relative}")
    try:
        if is_binary_bytes(path.read_bytes()[:8192]):
            raise AppError(400, "binary_file", "不能保存二进制文件")
        path.write_text(content, encoding="utf-8", newline="")
    except AppError:
        raise
    except OSError as exc:
        raise AppError(400, "file_unwritable", str(exc)) from exc
    return await read_file(workspace, relative)

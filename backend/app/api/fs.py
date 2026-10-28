from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import IGNORED_DIRS, validate_workspace_path
from app.schemas.fs import FsEntry, FsListResponse, FsRoot

router = APIRouter(prefix="/fs", tags=["filesystem"])


def _has_children(path: Path) -> bool:
    try:
        with os.scandir(path) as iterator:
            for entry in iterator:
                if entry.is_dir() and not entry.name.startswith("."):
                    return True
    except OSError:
        return False
    return False


@router.get("/roots", response_model=list[FsRoot])
async def list_roots() -> list[FsRoot]:
    roots: list[FsRoot] = []
    for root in settings.workspace_root_paths:
        resolved = root.expanduser()
        if resolved.exists() and resolved.is_dir():
            roots.append(FsRoot(path=str(resolved.resolve()), label=resolved.name or str(resolved)))
    return roots


@router.get("/list", response_model=FsListResponse)
async def list_directory(path: str | None = None) -> FsListResponse:
    roots = [root.expanduser().resolve() for root in settings.workspace_root_paths]

    if not path:
        entries = [
            FsEntry(
                name=root.name or str(root),
                path=str(root),
                is_dir=True,
                has_children=_has_children(root),
            )
            for root in roots
            if root.exists() and root.is_dir()
        ]
        return FsListResponse(path="", parent=None, entries=entries)

    try:
        base = validate_workspace_path(path, roots)
    except (ValueError, FileNotFoundError) as exc:
        raise AppError(400, "invalid_path", str(exc)) from exc

    entries: list[FsEntry] = []
    try:
        with os.scandir(base) as iterator:
            candidates = sorted(iterator, key=lambda item: item.name.lower())
    except OSError as exc:
        raise AppError(400, "directory_unreadable", str(exc)) from exc

    for entry in candidates:
        if not entry.is_dir():
            continue
        if entry.name.startswith(".") or entry.name in IGNORED_DIRS:
            continue
        target = Path(entry.path)
        entries.append(
            FsEntry(
                name=entry.name,
                path=str(target),
                is_dir=True,
                has_children=_has_children(target),
            )
        )

    parent: str | None = None
    if not any(base == root for root in roots):
        candidate = base.parent
        if any(candidate == root or root in candidate.parents for root in roots):
            parent = str(candidate)

    return FsListResponse(path=str(base), parent=parent, entries=entries)

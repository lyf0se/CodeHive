from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, Query, Response

from app.core.errors import AppError
from app.core.security import IGNORED_DIRS, validate_workspace_path
from app.core.trusted_roots import (
    add_trusted_root,
    is_filesystem_root,
    is_local_mode,
    is_path_trusted,
    list_allowed_root_entries,
    list_system_browse_roots,
    remove_trusted_root,
)
from app.schemas.fs import FsEntry, FsListResponse, FsRoot, FsRootCreate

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
    return [
        FsRoot(
            path=str(entry.path),
            label=entry.label,
            source=entry.source,
            removable=entry.removable,
        )
        for entry in list_allowed_root_entries()
    ]


@router.post("/roots", response_model=FsRoot, status_code=201)
async def create_trusted_root(payload: FsRootCreate) -> FsRoot:
    """在本地模式下新增持久化信任根目录。"""
    entry = add_trusted_root(payload.path)
    return FsRoot(
        path=str(entry.path),
        label=entry.label,
        source=entry.source,
        removable=entry.removable,
    )


@router.delete("/roots", status_code=204)
async def delete_trusted_root(path: str = Query(..., min_length=1, max_length=4096)) -> Response:
    """在本地模式下移除由用户添加的信任根目录。"""
    remove_trusted_root(path)
    return Response(status_code=204)


@router.get("/list", response_model=FsListResponse)
async def list_directory(
    path: str | None = None,
    scope: str = Query("roots"),
) -> FsListResponse:
    local_mode = is_local_mode()
    free_browse = local_mode and scope == "all"

    if not path:
        if free_browse:
            entries = [
                FsEntry(
                    name=label,
                    path=str(root),
                    is_dir=True,
                    has_children=_has_children(root),
                )
                for label, root in list_system_browse_roots()
            ]
            return FsListResponse(
                path="",
                parent=None,
                entries=entries,
                trusted=False,
                can_browse_all=True,
                is_fs_root=False,
            )

        entries = [
            FsEntry(
                name=entry.label,
                path=str(entry.path),
                is_dir=True,
                has_children=_has_children(entry.path),
            )
            for entry in list_allowed_root_entries()
        ]
        return FsListResponse(
            path="",
            parent=None,
            entries=entries,
            trusted=bool(entries),
            can_browse_all=local_mode,
            is_fs_root=False,
        )

    if free_browse:
        try:
            base = Path(path).expanduser().resolve(strict=True)
        except (OSError, ValueError) as exc:
            raise AppError(400, "invalid_path", f"目录不存在或无法访问：{exc}") from exc
        if not base.is_dir():
            raise AppError(400, "invalid_path", "所选路径不是有效目录")
        parent: str | None = str(base.parent) if base != base.parent else None
        trusted = is_path_trusted(base)
        fs_root = is_filesystem_root(base)
    else:
        roots = [entry.path for entry in list_allowed_root_entries()]
        try:
            base = validate_workspace_path(path, roots)
        except (ValueError, FileNotFoundError) as exc:
            raise AppError(400, "invalid_path", str(exc)) from exc
        parent = None
        if not any(base == root for root in roots):
            candidate = base.parent
            if any(candidate == root or root in candidate.parents for root in roots):
                parent = str(candidate)
        trusted = True
        fs_root = is_filesystem_root(base)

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

    return FsListResponse(
        path=str(base),
        parent=parent,
        entries=entries,
        trusted=trusted,
        can_browse_all=local_mode,
        is_fs_root=fs_root,
    )

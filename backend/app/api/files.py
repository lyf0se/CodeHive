from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.runtime import current
from app.core.db import get_db
from app.core.errors import ConflictError
from app.kb.retrieval import SearchMode, hybrid_search
from app.models.workspace import Workspace
from app.schemas.file import (
    FileContent,
    FileEntry,
    FileWrite,
    ReferenceOut,
    SearchHit,
    SymbolOut,
    TreeNode,
)
from app.schemas.impact import ImpactOut
from app.services import file_service, impact_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["code"])


def _active_index(workspace: Workspace) -> uuid.UUID:
    if workspace.active_index_job_id is None:
        raise ConflictError(
            "index_missing", "workspace has no active index; build an index first"
        )
    return workspace.active_index_job_id


@router.get("/tree", response_model=TreeNode)
async def tree(
    workspace_id: uuid.UUID,
    path: str = Query(default=""),
    depth: int = Query(default=2, ge=0, le=5),
    db: AsyncSession = Depends(get_db),
) -> TreeNode:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.build_tree(workspace, path, depth)


@router.get("/file", response_model=FileContent)
async def file_content(
    workspace_id: uuid.UUID,
    path: str,
    db: AsyncSession = Depends(get_db),
) -> FileContent:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.read_file(workspace, path)


@router.put("/file", response_model=FileContent)
async def save_file(
    workspace_id: uuid.UUID,
    path: str,
    payload: FileWrite,
    db: AsyncSession = Depends(get_db),
) -> FileContent:
    """保存编辑器里的文本内容；路径经过工作区守卫。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.write_file(workspace, path, payload.content)


@router.get("/symbols", response_model=list[SymbolOut])
async def symbols_in_file(
    workspace_id: uuid.UUID,
    path: str,
    db: AsyncSession = Depends(get_db),
) -> list[SymbolOut]:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.file_symbols(
        db, _active_index(workspace), path, root=workspace.root_path
    )


@router.get("/symbols/search", response_model=list[SymbolOut])
async def search_symbols(
    workspace_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=200),
    db: AsyncSession = Depends(get_db),
) -> list[SymbolOut]:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.search_symbols(db, _active_index(workspace), q)


@router.get("/symbols/{symbol_id}/references", response_model=list[ReferenceOut])
async def symbol_references(
    workspace_id: uuid.UUID,
    symbol_id: uuid.UUID,
    direction: Literal["in", "out"] = "in",
    db: AsyncSession = Depends(get_db),
) -> list[ReferenceOut]:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.references_for(
        db, _active_index(workspace), symbol_id, direction
    )


@router.get("/symbols/{symbol_id}/impact", response_model=ImpactOut)
async def symbol_impact(
    workspace_id: uuid.UUID,
    symbol_id: uuid.UUID,
    depth: int = Query(default=2, ge=1, le=3),
    direction: Literal["in", "out", "both"] = "both",
    db: AsyncSession = Depends(get_db),
) -> ImpactOut:
    """沿符号图做有界遍历，返回上游/下游影响与未解析边。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return ImpactOut.model_validate(
        await impact_service.analyse(db, _active_index(workspace), symbol_id, depth, direction)
    )


@router.get("/files", response_model=list[FileEntry])
async def list_files(
    workspace_id: uuid.UUID,
    q: str = Query(default="", max_length=200),
    limit: int = Query(default=40, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> list[FileEntry]:
    """快速打开：按路径子串返回已索引文件。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await file_service.search_files(db, _active_index(workspace), q, limit)


@router.get("/search", response_model=list[SearchHit])
async def search_code(
    workspace_id: uuid.UUID,
    q: str = Query(min_length=1, max_length=500),
    top_k: int = Query(default=8, ge=1, le=30),
    mode: SearchMode = Query(default="vector"),
    rerank: bool | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> list[SearchHit]:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    # 不传 rerank 时跟随 Settings 里的开关；显式传 true/false 则覆盖开关。
    use_rerank = current().rerank_enabled if rerank is None else rerank
    hits = await hybrid_search(
        db, _active_index(workspace), q, top_k=top_k, mode=mode, rerank=use_rerank
    )
    return [
        SearchHit(
            chunk_id=hit.chunk_id,
            path=hit.path,
            start_line=hit.start_line,
            end_line=hit.end_line,
            score=round(hit.score, 4),
            sources=hit.sources,
            symbol_name=hit.symbol_name,
            preview=hit.preview,
        )
        for hit in hits
    ]

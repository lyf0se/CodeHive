from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.security import (
    PathEscapeError,
    assert_public_clone_host,
    is_repo_exec_config_trusted,
    should_ignore_path,
    trust_marker_content,
    validate_workspace_path,
)
from app.core.trusted_roots import add_trusted_root, is_filesystem_root, is_local_mode
from app.kb.registry import detect_languages
from app.models.chat import Conversation
from app.models.enums import WorkspaceSource, WorkspaceStatus
from app.models.workspace import Workspace
from app.schemas.workspace import WorkspaceCloneCreate, WorkspaceLocalCreate
from app.services import git_service

logger = logging.getLogger(__name__)


async def list_workspaces(db: AsyncSession) -> list[Workspace]:
    result = await db.execute(select(Workspace).order_by(Workspace.updated_at.desc()))
    return list(result.scalars().all())


async def get_workspace(db: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFoundError("workspace_not_found", f"workspace {workspace_id} not found")
    return workspace


def scan_languages(root: Path, cap: int = 5000) -> dict[str, int]:
    paths: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        relative_dir = os.path.relpath(dirpath, root)
        dirnames[:] = [
            name
            for name in dirnames
            if not should_ignore_path(
                name if relative_dir == "." else os.path.join(relative_dir, name),
                is_dir=True,
            )
        ]
        for filename in filenames:
            relative = filename if relative_dir == "." else os.path.join(relative_dir, filename)
            if should_ignore_path(relative):
                continue
            paths.append(relative)
            if len(paths) >= cap:
                break
        if len(paths) >= cap:
            break
    return detect_languages(paths)


def _slug(value: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-").lower()
    return slug[:60] or "workspace"


def _clone_target(git_url: str) -> Path:
    repo_name = urlparse(git_url).path.rstrip("/").split("/")[-1] or "repo"
    if repo_name.endswith(".git"):
        repo_name = repo_name[:-4]
    return Path(settings.clone_root).resolve() / f"{_slug(repo_name)}-{uuid.uuid4().hex[:8]}"


async def open_worktree(
    db: AsyncSession,
    parent: Workspace,
    path: str,
    worktree_root: Path | None = None,
) -> Workspace:
    """把 CodeHive 管理的 worktree 注册成普通工作区，便于建索引和跑 AgentRun。"""
    target = Path(path).expanduser().resolve()
    managed = (worktree_root or settings.worktree_root).expanduser().resolve()
    if not target.is_dir() or not target.is_relative_to(managed):
        raise AppError(400, "invalid_worktree_path", "只能打开 CodeHive 管理的 worktree")
    existing = await db.scalar(select(Workspace).where(Workspace.root_path == str(target)))
    if existing is not None:
        return existing
    languages = await asyncio.to_thread(scan_languages, target)
    workspace = Workspace(
        name=f"{parent.name} · {target.name}"[:120],
        root_path=str(target),
        source_type=WorkspaceSource.LOCAL.value,
        status=WorkspaceStatus.READY.value,
        primary_language=max(languages, key=languages.get) if languages else None,
        languages=sorted(languages, key=languages.get, reverse=True),
        last_opened_at=datetime.now(timezone.utc),
    )
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def create_local(db: AsyncSession, payload: WorkspaceLocalCreate) -> Workspace:
    try:
        resolved = Path(payload.path).expanduser().resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise AppError(400, "invalid_workspace_path", f"目录不存在或无法访问：{exc}") from exc
    if not resolved.is_dir():
        raise AppError(400, "invalid_workspace_path", "所选路径不是有效目录")
    if is_filesystem_root(resolved):
        raise AppError(400, "invalid_workspace_path", "不能将磁盘或文件系统根目录直接作为工作区")

    try:
        root = validate_workspace_path(resolved, settings.workspace_root_paths)
    except PathEscapeError as exc:
        if is_local_mode() and payload.trust_root:
            target_root = (
                resolved.parent
                if payload.trust_parent and not is_filesystem_root(resolved.parent)
                else resolved
            )
            add_trusted_root(target_root)
            root = validate_workspace_path(resolved, settings.workspace_root_paths)
        else:
            raise AppError(
                403,
                "untrusted_workspace_root",
                f"目录尚未加入信任根目录：{resolved}",
            ) from exc
    except (ValueError, FileNotFoundError) as exc:
        raise AppError(400, "invalid_workspace_path", str(exc)) from exc

    existing = await db.scalar(select(Workspace).where(Workspace.root_path == str(root)))
    if existing is not None:
        raise ConflictError("workspace_exists", f"workspace already registered: {existing.name}")

    # 允许空目录或非 Python/Java 项目直接接入，与 Git 克隆分支保持一致。
    languages = await asyncio.to_thread(scan_languages, root)
    workspace = Workspace(
        name=payload.name or root.name,
        root_path=str(root),
        source_type=WorkspaceSource.LOCAL.value,
        status=WorkspaceStatus.READY.value,
        primary_language=max(languages, key=languages.get) if languages else None,
        languages=sorted(languages, key=languages.get, reverse=True),
        last_opened_at=datetime.now(timezone.utc),
    )
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def create_clone(db: AsyncSession, payload: WorkspaceCloneCreate) -> Workspace:
    destination = _clone_target(payload.git_url)
    try:
        # 审计发现 6：词法校验之外的解析级私网复查（fake-IP 代理可通过
        # clone_resolve_hosts=false 关闭解析检查，IP 字面量仍被拒绝）。
        assert_public_clone_host(
            payload.git_url,
            resolve_hosts=settings.clone_resolve_hosts,
            private_allowlist=settings.clone_private_host_allowlist.split(","),
        )
    except ValueError as exc:
        shutil.rmtree(destination, ignore_errors=True)
        raise AppError(400, "clone_host_forbidden", str(exc)) from exc
    try:
        await git_service.clone_repo(payload.git_url, destination, payload.branch)
    except AppError:
        shutil.rmtree(destination, ignore_errors=True)
        raise

    # 仓库内容不得自带信任标记：合法标记只能由操作员端点写入签名，这里兜底
    # 清掉克隆携带的 `.codehive/TRUSTED`（含历史纯文本变体）。
    _strip_cloned_trust_markers(destination)

    languages = await asyncio.to_thread(scan_languages, destination)
    workspace = Workspace(
        name=payload.name or destination.name.rsplit("-", 1)[0],
        root_path=str(destination),
        source_type=WorkspaceSource.GIT.value,
        git_url=payload.git_url,
        git_branch=payload.branch,
        status=WorkspaceStatus.READY.value,
        primary_language=max(languages, key=languages.get) if languages else None,
        languages=sorted(languages, key=languages.get, reverse=True),
        last_opened_at=datetime.now(timezone.utc),
    )
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def delete_workspace(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    workspace = await get_workspace(db, workspace_id)
    root = Path(workspace.root_path)
    # 级联关闭旗下会话的缓存预热：WarmRequest 闭包持有旧凭据/旧模型的
    # Provider，若不取消会在工作区删除后继续用旧配置发后台请求（S2-P1-3）。
    from app.agent.cache import close_cache_manager

    conversation_ids = (
        (await db.execute(select(Conversation.id).where(Conversation.workspace_id == workspace_id)))
        .scalars()
        .all()
    )
    for conversation_id in conversation_ids:
        try:
            close_cache_manager(str(conversation_id))
        except Exception:  # noqa: BLE001 - 清理旁路，绝不影响工作区删除
            logger.warning(
                "关闭会话缓存预热失败：workspace=%s conversation=%s",
                workspace_id,
                conversation_id,
                exc_info=True,
            )
    await db.delete(workspace)
    await db.commit()
    if workspace.source_type == WorkspaceSource.GIT.value:
        clone_root = Path(settings.clone_root).resolve()
        try:
            root.resolve().relative_to(clone_root)
        except ValueError:
            return
        shutil.rmtree(root, ignore_errors=True)


async def touch(db: AsyncSession, workspace: Workspace) -> None:
    workspace.last_opened_at = datetime.now(timezone.utc)
    await db.commit()


# ------------------------------------------------- 仓库执行配置信任门（7/8/9）


_CLONED_TRUST_MARKER_NAMES = ("TRUSTED", "trusted", "Trusted")


def _strip_cloned_trust_markers(destination: Path) -> None:
    """清掉克隆内容自带的信任标记（签名校验已能拒绝，此处做纵深防御）。"""
    codehive_dir = destination / ".codehive"
    for name in _CLONED_TRUST_MARKER_NAMES:
        try:
            (codehive_dir / name).unlink()
        except OSError:
            continue


def is_exec_trusted(root: str | Path) -> bool:
    """该工作区的仓库级执行配置（hooks/mcp/skills）是否被信任。"""
    return is_repo_exec_config_trusted(root)


def set_exec_trust(root: str | Path, trusted: bool) -> bool:
    """创建/删除 `.codehive/TRUSTED` 标记；返回操作后的实际信任状态。

    全局 WORKSPACE_EXEC_CONFIG=allow 时始终返回 True（信任门整体放开）。
    标记内容是对工作区绝对路径的 HMAC 签名（见 trust_marker_content），
    因此克隆来的仓库自带一份同名文件也无法冒充操作员确认。
    标记文件本身对文件 API、agent 工具与模型 diff 都不可写（见
    is_sensitive_relative_path 与 patch._clean_path），只有操作员
    能改变它。
    """
    marker = Path(root) / ".codehive" / "TRUSTED"
    if trusted:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(trust_marker_content(root), encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)
    return is_exec_trusted(root)

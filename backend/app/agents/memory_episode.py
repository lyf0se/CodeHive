"""AgentRun episodic memory（Phase 3）。

一次运行结束后，把目标、结论、评审和涉及文件压成一条 `kind=episode` 的
归档记忆，供后续相似任务召回。这里不调用 LLM，避免给每次运行再加一次成本。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from app.agents import memory_store
from app.agents.memory import MemoryDraft
from app.core.config import settings
from app.core.db import SessionLocal
from app.models.agent import AgentRun
from app.models.memory import MemoryJob
from app.models.workspace import Workspace

logger = logging.getLogger(__name__)

TITLE_CHARS = 80
CONTENT_CHARS = 1500
MAX_FILES = 10
TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _add_file(files: list[str], value: Any) -> None:
    if isinstance(value, str):
        text = value.strip()
        if text and text not in files:
            files.append(text[:300])


def _collect_files(run: AgentRun, result: dict[str, Any]) -> list[str]:
    files: list[str] = []
    for item in result.get("citations") or []:
        if isinstance(item, dict):
            _add_file(files, item.get("path") or item.get("file_path"))
    for key in ("applied_files", "changed_files", "files"):
        value = result.get(key)
        if isinstance(value, list):
            for item in value:
                _add_file(files, item)
    patch = result.get("patch")
    if isinstance(patch, dict):
        for key in ("files", "changed_files"):
            value = patch.get(key)
            if isinstance(value, list):
                for item in value:
                    _add_file(files, item)
    for step in run.plan or []:
        if not isinstance(step, dict):
            continue
        step_files = step.get("files")
        if isinstance(step_files, dict):
            for value in step_files.values():
                if isinstance(value, list):
                    for item in value:
                        _add_file(files, item)
        elif isinstance(step_files, list):
            for item in step_files:
                _add_file(files, item)
    return files[:MAX_FILES]


def build_episode_draft(run: AgentRun) -> MemoryDraft:
    result = dict(run.result or {})
    blackboard = dict(run.blackboard or {})
    status = str(run.status or "")
    goal = _clip(run.goal, 300)
    answer = _clip(result.get("answer"), 900)
    error = _clip(result.get("error"), 400)
    review = result.get("review")
    verdict = (
        _clip(review.get("verdict"), 40)
        if isinstance(review, dict)
        else ""
    )
    files = _collect_files(run, result)
    findings = blackboard.get("findings")
    finding_text = ""
    if isinstance(findings, list) and findings:
        last = findings[-1]
        if isinstance(last, dict):
            finding_text = _clip(last.get("summary"), 300)

    lines = [f"目标：{goal}", f"状态：{status or 'unknown'}"]
    if run.task_type:
        lines.append(f"任务类型：{run.task_type} / {run.agent_mode}")
    if answer:
        lines.append(f"结论：{answer}")
    elif finding_text:
        lines.append(f"结论：{finding_text}")
    if verdict:
        lines.append(f"评审：{verdict}")
    if files:
        lines.append("涉及文件：" + "、".join(files))
    if error:
        lines.append(f"错误：{error}")
    content = "\n".join(lines)[:CONTENT_CHARS]
    title = f"AgentRun · {goal[:TITLE_CHARS]}"[:200] if goal else "AgentRun"
    tags = [item for item in (run.task_type, run.agent_mode, status) if item]
    return MemoryDraft(
        kind="episode",
        title=title,
        content=content,
        files=files,
        tags=tags,
        confidence=0.9,
        importance=4 if status == "completed" else 3,
    )


async def _finish_job(
    db: Any,
    job: MemoryJob,
    status: str,
    *,
    error: str = "",
    attempts: int | None = None,
) -> None:
    job.status = status
    job.error = (error or "")[:2000]
    job.finished_at = datetime.now(timezone.utc)
    if attempts is not None:
        job.attempts = attempts
    await db.commit()


async def run_episode_job(job_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        job = await db.get(MemoryJob, job_id)
        if job is None or job.status not in {"pending", "running"}:
            return
        job.status = "running"
        job.started_at = job.started_at or datetime.now(timezone.utc)
        await db.commit()

        try:
            payload = dict(job.payload or {})
            try:
                run_id = uuid.UUID(str(payload.get("agent_run_id")))
            except (TypeError, ValueError, AttributeError):
                await _finish_job(db, job, "skipped", error="invalid run id")
                return
            run = await db.get(AgentRun, run_id)
            workspace = (
                await db.get(Workspace, job.workspace_id)
                if job.workspace_id is not None
                else None
            )
            if run is None or workspace is None:
                await _finish_job(db, job, "skipped", error="missing run")
                return
            if run.status not in TERMINAL_STATUSES:
                await _finish_job(
                    db, job, "skipped", error="run_not_finished"
                )
                return

            draft = build_episode_draft(run)
            await memory_store.create_memory(
                db,
                workspace.id,
                draft,
                source="auto",
                agent_run_id=run.id,
            )
            await db.commit()
            try:
                await memory_store.refresh_core_memory(
                    db, workspace.id, workspace.root_path
                )
                await db.commit()
            except Exception:
                logger.warning("could not refresh core memory", exc_info=True)
            await _finish_job(db, job, "done")
        except Exception as exc:
            logger.exception("memory episode job %s failed", job_id)
            await db.rollback()
            failed = await db.get(MemoryJob, job_id)
            if failed is not None:
                await _finish_job(
                    db,
                    failed,
                    "failed",
                    error=str(exc),
                    attempts=(failed.attempts or 0) + 1,
                )


async def schedule_run_episode(run_id: uuid.UUID) -> uuid.UUID | None:
    """运行结束后调用；只入队并调度，不阻塞运行收尾。"""
    if not settings.memory_v2_enabled:
        return None
    async with SessionLocal() as db:
        run = await db.get(AgentRun, run_id)
        if run is None or run.workspace_id is None:
            return None
        job = await memory_store.enqueue_job(
            db,
            run.workspace_id,
            "extract_run",
            {"agent_run_id": str(run.id)},
            dedupe_key=f"extract_run:{run.id}",
        )
        await db.commit()
        job_id = job.id
    try:
        asyncio.create_task(run_episode_job(job_id))
    except RuntimeError:
        logger.debug("no running loop for memory episode job")
    return job_id

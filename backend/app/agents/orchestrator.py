from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.blackboard import Blackboard
from app.agents.gateway import LLMGateway
from app.core.db import SessionLocal
from app.kb.retrieval import hybrid_search, pack_context
from app.models.agent import AgentRun, AgentStep
from app.models.enums import RunStatus, StepStatus
from app.models.workspace import Workspace

logger = logging.getLogger(__name__)

PLAN_PROMPT = """你是 CodeHive 的规划智能体。请把用户目标拆成 3-5 个可执行步骤。
只返回 JSON：{"steps": [{"title": "...", "agent": "retriever|analyzer|coder|tester|reviewer", "detail": "..."}]}
不要输出 Markdown。"""

ANALYZE_PROMPT = """你是 CodeHive 的代码分析智能体。仅基于给出的代码上下文回答，不要编造不存在的文件或函数。
回答结构：
1. 结论
2. 关键代码位置（必须使用 `path:start-end` 格式）
3. 风险或注意事项
如果上下文不足，请明确说明缺少什么。"""

REVIEW_PROMPT = """你是 CodeHive 的评审智能体。审查下面的分析结论：
- 是否引用了不存在的代码位置
- 是否遗漏明显影响面
- 是否有过度推断
返回 JSON：{"verdict": "pass|revise", "issues": ["..."], "suggestions": ["..."]}"""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _heuristic_plan(goal: str) -> list[dict[str, Any]]:
    return [
        {"title": "在代码知识库中定位相关实现", "agent": "retriever", "status": "pending"},
        {"title": "阅读上下文并分析实现与影响面", "agent": "analyzer", "status": "pending"},
        {"title": "评审结论并给出后续建议", "agent": "reviewer", "status": "pending"},
    ]


async def _add_step(
    db: AsyncSession,
    run: AgentRun,
    agent: str,
    index: int,
    status: str,
    output: dict[str, Any],
    tokens_in: int = 0,
    tokens_out: int = 0,
    started_at: datetime | None = None,
) -> AgentStep:
    step = AgentStep(
        run_id=run.id,
        agent=agent,
        step_index=index,
        status=status,
        input_summary=run.goal[:500],
        output=output,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        started_at=started_at or _now(),
        finished_at=_now(),
    )
    db.add(step)
    await db.flush()
    return step


async def launch_run(run_id: uuid.UUID) -> None:
    async with SessionLocal() as db:
        run = await db.get(AgentRun, run_id)
        if run is None:
            return
        workspace = await db.get(Workspace, run.workspace_id)
        if workspace is None:
            run.status = RunStatus.FAILED.value
            run.result = {"error": "workspace not found"}
            await db.commit()
            return

        run.status = RunStatus.RUNNING.value
        run.started_at = _now()
        await db.commit()

        try:
            await _plan(db, run, workspace)
            if run.task_type in ("change", "review"):
                run.status = RunStatus.WAITING_APPROVAL.value
                await db.commit()
                return
            await _execute(db, run, workspace)
        except Exception as exc:
            logger.exception("agent run %s failed", run_id)
            await db.rollback()
            failed = await db.get(AgentRun, run_id)
            if failed is not None:
                failed.status = RunStatus.FAILED.value
                failed.result = {"error": str(exc)[:4000]}
                failed.finished_at = _now()
            await db.commit()


async def resume_run(run_id: uuid.UUID, approve: bool, comment: str | None = None) -> None:
    async with SessionLocal() as db:
        run = await db.get(AgentRun, run_id)
        if run is None or run.status != RunStatus.WAITING_APPROVAL.value:
            return
        if not approve:
            run.status = RunStatus.CANCELLED.value
            run.result = {"cancelled": True, "comment": comment or ""}
            run.finished_at = _now()
            await db.commit()
            return

        workspace = await db.get(Workspace, run.workspace_id)
        if workspace is None:
            run.status = RunStatus.FAILED.value
            await db.commit()
            return
        run.status = RunStatus.RUNNING.value
        await db.commit()
        try:
            await _execute(db, run, workspace)
        except Exception as exc:
            logger.exception("agent run %s failed after approval", run_id)
            await db.rollback()
            failed = await db.get(AgentRun, run_id)
            if failed is not None:
                failed.status = RunStatus.FAILED.value
                failed.result = {"error": str(exc)[:4000]}
                failed.finished_at = _now()
            await db.commit()


async def _plan(db: AsyncSession, run: AgentRun, workspace: Workspace) -> None:
    started = _now()
    gateway = LLMGateway()
    steps: list[dict[str, Any]]
    tokens_in = tokens_out = 0

    if gateway.configured:
        try:
            result = await gateway.complete(
                [
                    {"role": "system", "content": PLAN_PROMPT},
                    {"role": "user", "content": run.goal},
                ],
                json_mode=True,
                max_tokens=800,
            )
            tokens_in, tokens_out = result.tokens_in, result.tokens_out
            payload = json.loads(result.content)
            steps = payload.get("steps") or []
        except Exception as exc:
            logger.warning("planner LLM failed, using heuristic plan: %s", exc)
            steps = []
    else:
        steps = []

    if not steps:
        steps = _heuristic_plan(run.goal)
    for step in steps:
        step.setdefault("status", "pending")

    run.plan = steps
    blackboard = Blackboard(goal=run.goal, task_type=run.task_type, plan=steps)
    run.blackboard = blackboard.to_dict()
    await _add_step(
        db,
        run,
        "planner",
        1,
        StepStatus.COMPLETED.value,
        {"plan": steps, "mode": "llm" if gateway.configured else "heuristic"},
        tokens_in,
        tokens_out,
        started,
    )
    await db.commit()


async def _execute(db: AsyncSession, run: AgentRun, workspace: Workspace) -> None:
    blackboard = Blackboard.from_dict(run.blackboard or {})
    gateway = LLMGateway()
    step_index = 2

    hits = []
    if workspace.active_index_job_id is None:
        blackboard.note("workspace has no active index; retrieval skipped")
    else:
        hits = await hybrid_search(
            db, workspace.active_index_job_id, run.goal, top_k=8
        )
    citations = [
        {
            "path": hit.path,
            "start_line": hit.start_line,
            "end_line": hit.end_line,
            "score": round(hit.score, 4),
            "symbol_name": hit.symbol_name,
        }
        for hit in hits
    ]
    blackboard.findings.append(
        {
            "agent": "retriever",
            "summary": f"retrieved {len(hits)} chunks",
            "data": {"citations": citations, "sources": [hit.sources for hit in hits]},
        }
    )
    context = pack_context(hits)
    blackboard.context = context
    await _add_step(
        db,
        run,
        "retriever",
        step_index,
        StepStatus.COMPLETED.value,
        {"hits": [hit.to_dict() for hit in hits]},
    )
    step_index += 1
    await db.commit()

    answer = ""
    tokens_in = tokens_out = 0
    if gateway.configured and context:
        try:
            result = await gateway.complete(
                [
                    {"role": "system", "content": ANALYZE_PROMPT},
                    {
                        "role": "user",
                        "content": f"目标：{run.goal}\n\n代码上下文：\n{context}",
                    },
                ]
            )
            answer = result.content
            tokens_in, tokens_out = result.tokens_in, result.tokens_out
        except Exception as exc:
            logger.warning("analysis LLM failed: %s", exc)
            answer = ""
    if not answer:
        if hits:
            lines = ["当前未配置或无法调用 LLM，以下为知识库检索结果："]
            for hit in hits[:6]:
                label = f"`{hit.path}:{hit.start_line}-{hit.end_line}`"
                if hit.symbol_name:
                    label += f"（{hit.symbol_name}）"
                lines.append(f"- {label} · 融合得分 {hit.score:.4f} · 命中 {'/'.join(hit.sources)}")
            lines.append("配置 `LLM_API_KEY` 后可获得生成式分析与修改建议。")
            answer = "\n".join(lines)
        else:
            answer = "当前工作区还没有可用索引，或没有检索到相关代码。请先建立索引后重试。"

    blackboard.add_finding("analyzer", answer[:500])
    await _add_step(
        db,
        run,
        "analyzer",
        step_index,
        StepStatus.COMPLETED.value,
        {"answer": answer},
        tokens_in,
        tokens_out,
    )
    step_index += 1
    await db.commit()

    review: dict[str, Any] = {"verdict": "pass", "issues": [], "suggestions": []}
    if gateway.configured and answer:
        try:
            result = await gateway.complete(
                [
                    {"role": "system", "content": REVIEW_PROMPT},
                    {"role": "user", "content": answer},
                ],
                json_mode=True,
                max_tokens=600,
            )
            review = json.loads(result.content)
            blackboard.review = review
            await _add_step(
                db,
                run,
                "reviewer",
                step_index,
                StepStatus.COMPLETED.value,
                {"review": review},
                result.tokens_in,
                result.tokens_out,
            )
        except Exception as exc:
            logger.warning("reviewer LLM failed: %s", exc)
            await _add_step(
                db,
                run,
                "reviewer",
                step_index,
                StepStatus.SKIPPED.value,
                {"reason": str(exc)[:500]},
            )
    else:
        await _add_step(
            db,
            run,
            "reviewer",
            step_index,
            StepStatus.SKIPPED.value,
            {"reason": "llm not configured"},
        )

    blackboard.review = review
    run.blackboard = blackboard.to_dict()
    run.result = {
        "answer": answer,
        "citations": citations,
        "review": review,
    }
    run.status = RunStatus.COMPLETED.value
    run.finished_at = _now()
    await db.commit()

"""Harness v2 H4 生产接线 · run 完成后的 RunSpec/RunNode/run ledger 记录（fail-safe）。

本模块是「一次 agent run 真正结束后，把这次 run 的冻结图（RunSpec）、节点实例
（RunNode）与 RUN ledger 事件留档」的唯一入口。它**不替换** orchestrator 的既有
执行逻辑，也不改变任何既有返回形状；所有副作用都发生在 run 已经落库（commit）
之后，且整体包在 ``try/except Exception`` 里：异常只记 warning + 进程内降级计数后
返回 ``False``，绝不向上抛，绝不影响 run 的返回值 / 状态 / 事件。

设计要点（与 docs/58 对应）：

- 纯复用既有已验收能力：``map_agent_mode`` → ``build_run_spec`` → ``compile_spec``
  → ``RunStore.freeze_spec`` / ``upsert_nodes`` → ``LedgerStore.append`` →
  ``trajectory`` 投影全量重放。**不重复实现**这些语义，也不改 ``run_engine`` /
  ``run_store`` / ``ledger*``。
- **不依赖 engine**：真实生产调用点没有 ``RunEngineCore`` 实例，因此这里按 journal
  等价语义**自行构造**轻量 RUN 事件（``run/started``、逐节点 ``node/completed|failed``、
  ``run/settled``），而不是调用 ``RunEngineCore.to_ledger_events``。
- **幂等**：``spec_id`` / ``run_id`` 已存在时 ``freeze_spec`` 幂等；ledger stream 若已有
  事件（``latest_seq > 0``）则跳过事件写入（只补 nodes），避免重复追加。
- **SAVEPOINT 隔离**：所有写库动作包在一层 SAVEPOINT 里，失败时回滚到保存点，调用方
  session 仍可继续使用（不会停在 ``PendingRollbackError``）。本模块**不 commit**，
  事务边界交由调用方（生产接线处自行 commit）。

本刀明确未完成（详见 docs/58 §4）：真实 engine 逐节点结算替换（当前 orchestrator 用
run 级状态近似节点状态）、四臂 benchmark 重跑、Approval 事件、amend/supersede 事件。
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.harness.contracts import (
    Actor,
    LedgerEvent,
    NodeResult,
    NodeStatus,
    StreamKind,
)
from app.harness.graph_compiler import compile_spec
from app.harness.ledger import ProjectionRegistry
from app.harness.ledger_store import LedgerStore
from app.harness.presets import build_run_spec, map_agent_mode
from app.harness.projections import TRAJECTORY_TARGET, register_default_projections
from app.harness.run_store import RunStore

logger = logging.getLogger(__name__)

#: 降级计数名（``app/core/metrics.py`` 的 ``域.动作`` 约定），由 /api/health 暴露。
FAILURE_METRIC = "harness.run_record_failed"

#: ``RunSpec`` 无 policy 字段，节点结果的 policy 由调用方显式提供；缺省用与
#: ``presets.py`` 占位口径一致的 policy 名（不伪造真实策略）。
DEFAULT_POLICY_ID = "policy-chat"

#: run 级终态 → 节点级 ``NodeStatus`` 的近似映射（本刀无 engine 逐节点状态）。
_STATUS_MAP: dict[str, NodeStatus] = {
    "completed": NodeStatus.COMPLETED,
    "failed": NodeStatus.FAILED,
    "cancelled": NodeStatus.CANCELLED,
    "superseded": NodeStatus.SUPERSEDED,
    "needs_human": NodeStatus.NEEDS_HUMAN,
}

#: 节点状态 → journal 等价事件类型。
_NODE_EVENT_TYPE: dict[NodeStatus, str] = {
    NodeStatus.COMPLETED: "node/completed",
    NodeStatus.FAILED: "node/failed",
    NodeStatus.CANCELLED: "node/cancelled",
    NodeStatus.SUPERSEDED: "node/superseded",
    NodeStatus.NEEDS_HUMAN: "node/blocked",
}


# --------------------------------------------------------------------- 小工具


def _aware(value: Any) -> datetime | None:
    """把 datetime 归一成 tz-aware（naive 按 UTC 补齐）；非 datetime 返回 None。"""
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return None


def _json_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _usage(value: Any) -> dict[str, int]:
    """只保留计数类字段（bool 排除，float 截断为 int），避免污染合同。"""
    usage: dict[str, int] = {}
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, bool):
                continue
            if isinstance(item, int):
                usage[str(key)] = item
            elif isinstance(item, float):
                usage[str(key)] = int(item)
    return usage


def _coerce_node_status(value: Any) -> NodeStatus:
    text = str(value or "").strip().lower()
    return _STATUS_MAP.get(text, NodeStatus.COMPLETED)


def _build_node_results(
    run_id: str,
    node_summaries: list[dict[str, Any]],
    *,
    default_status: str,
    failure_kind: str | None,
    policy_id: str | None,
    started_at: Any,
    finished_at: Any,
) -> list[NodeResult]:
    """把轻量 ``node_summaries`` 构造成合法 ``NodeResult`` 列表（缺字段兜底）。"""
    now = datetime.now(UTC)
    fallback_started = _aware(started_at) or now
    fallback_finished = _aware(finished_at) or now
    results: list[NodeResult] = []

    for index, summary in enumerate(node_summaries or []):
        if not isinstance(summary, dict):
            continue
        node_id = str(summary.get("node_id") or f"node{index + 1}").strip() or (
            f"node{index + 1}"
        )
        instance_id = str(
            summary.get("instance_id") or f"{node_id}@{index + 1}"
        ).strip() or f"{node_id}@{index + 1}"
        node_status = _coerce_node_status(
            summary.get("status") if summary.get("status") else default_status
        )

        error = summary.get("error")
        error_dict: dict[str, str] | None = None
        if isinstance(error, dict) and error:
            error_dict = {str(key): str(value) for key, value in error.items()}
        artifacts = [
            str(item) for item in (summary.get("artifacts") or []) if str(item)
        ]
        # validate_result_closure：failed/cancelled/superseded 需要 error 或 artifacts。
        if (
            node_status
            in {NodeStatus.FAILED, NodeStatus.CANCELLED, NodeStatus.SUPERSEDED}
            and error_dict is None
            and not artifacts
        ):
            error_dict = {
                "kind": str(failure_kind or default_status or node_status.value),
                "message": f"node {node_id} {node_status.value}",
            }

        node_started = _aware(summary.get("started_at")) or fallback_started
        node_finished = _aware(summary.get("finished_at")) or fallback_finished
        if node_finished < node_started:
            node_finished = node_started

        results.append(
            NodeResult(
                node_id=node_id,
                instance_id=instance_id,
                run_id=run_id,
                status=node_status,
                output=_json_dict(summary.get("output")),
                citations=[],
                evidence_pack_ids=[
                    str(item) for item in (summary.get("evidence_pack_ids") or [])
                ],
                artifacts=artifacts,
                usage=_usage(summary.get("usage")),
                started_at=node_started,
                finished_at=node_finished,
                policy_id=str(
                    summary.get("policy_id") or policy_id or DEFAULT_POLICY_ID
                ),
                error=error_dict,
            )
        )
    return results


def _build_run_events(
    *,
    run_id: str,
    workspace_id: str,
    snapshot_id: str | None,
    policy_id: str | None,
    spec_id: str,
    spec_hash: str,
    results: list[NodeResult],
    status: str,
    failure_kind: str | None,
    created_at: datetime,
) -> list[LedgerEvent]:
    """按 journal 等价语义构造 RUN 事件（seq 从 1 连续、payload 轻量）。"""
    events: list[LedgerEvent] = []
    seq = 0
    previous_event_id: str | None = None

    def _add(event_type: str, actor: Actor, payload: dict[str, Any]) -> None:
        nonlocal seq, previous_event_id
        seq += 1
        event = LedgerEvent(
            event_id=f"{run_id}-{seq}",
            stream_id=run_id,
            stream_kind=StreamKind.RUN,
            seq=seq,
            type=event_type,
            actor=actor,
            workspace_id=workspace_id,
            snapshot_id=snapshot_id,
            policy_id=policy_id,
            model_visible=False,
            payload=payload,
            causation_id=previous_event_id,
            correlation_id=run_id,
            created_at=created_at,
        )
        events.append(event)
        previous_event_id = event.event_id

    _add(
        "run/started",
        Actor.SYSTEM,
        {
            "run_id": run_id,
            "workspace_id": workspace_id,
            "snapshot_id": snapshot_id,
            "policy_id": policy_id,
            "spec_id": spec_id,
            "spec_hash": spec_hash,
            "node_count": len(results),
            "input_keys": [],
        },
    )

    for result in results:
        payload: dict[str, Any] = {
            "node_id": result.node_id,
            "instance_id": result.instance_id,
            "status": result.status.value,
            "usage": dict(result.usage),
            "citation_count": len(result.citations),
            "evidence_pack_ids": list(result.evidence_pack_ids),
            "artifact_count": len(result.artifacts),
            "output_keys": sorted(result.output),
        }
        if result.error is not None:
            payload["error"] = dict(result.error)
        _add(
            _NODE_EVENT_TYPE.get(result.status, "node/completed"),
            Actor.AGENT,
            payload,
        )

    counts = Counter(result.status for result in results)
    _add(
        "run/settled",
        Actor.SYSTEM,
        {
            "status": status,
            "failure_kind": failure_kind,
            "spec_hash": spec_hash,
            "node_count": len(results),
            "completed": counts[NodeStatus.COMPLETED],
            "failed": counts[NodeStatus.FAILED],
            "cancelled": counts[NodeStatus.CANCELLED],
        },
    )
    return events


# --------------------------------------------------------------------- 主入口


async def record_finished_run(
    session: AsyncSession,
    *,
    run_id: str,
    workspace_id: str | None,
    session_id: str | None,
    agent_mode: str,
    goal: str,
    node_summaries: list[dict[str, Any]],
    status: str,
    failure_kind: str | None = None,
    started_at: Any = None,
    finished_at: Any = None,
    snapshot_id: str | None = None,
    policy_id: str | None = None,
) -> bool:
    """记录一次已结束 agent run 的 RunSpec / RunNode / RUN ledger 事件。

    参数（全部关键字）：

    - ``session``：调用方 ``AsyncSession``；本函数只 flush / 释放 SAVEPOINT，**不 commit**；
    - ``run_id`` / ``workspace_id`` / ``session_id``：run 身份，用于冻结图与事件 stream；
    - ``agent_mode``：v1 四臂（``single`` / ``direct`` / ``fixed``（别名 ``multi``）/
      ``supervisor`` / ``dynamic``）；未知值记 warning 后返回 ``False``（不抛）；
    - ``goal``：run 目标（``RunSpec.goal``，为空时用 run_id 兜底，保证能冻结）；
    - ``node_summaries``：轻量节点摘要列表，每项可含 ``node_id`` / ``instance_id`` /
      ``status`` / ``output`` / ``usage`` / ``error`` / ``artifacts`` 等；缺省字段兜底；
    - ``status``：run 终态（``completed`` / ``failed`` / ``cancelled`` 等）；
    - ``failure_kind`` / ``started_at`` / ``finished_at`` / ``snapshot_id`` / ``policy_id``：可选。

    行为：

    1. ``map_agent_mode`` → ``build_run_spec`` → ``compile_spec``（得到可冻结的图与 hash）；
    2. ``RunStore.freeze_spec``（幂等）→ 由 ``node_summaries`` 构造 ``NodeResult`` →
       ``RunStore.upsert_nodes``（幂等）；
    3. 若该 run 的 ledger stream 尚无事件（``latest_seq == 0``）：自行构造
       ``run/started`` → 逐节点 ``node/completed|failed`` → ``run/settled`` 事件并逐条
       ``LedgerStore.append``，随后用 ``ProjectionRegistry`` + ``trajectory_fold`` 全量
       重放刷新 ``trajectory`` 投影；已有事件则跳过事件写入（只补 nodes）。

    失败语义：**整体 fail-safe**。除未知 ``agent_mode``（warning + ``False``）外，任何
    异常都记 ``warning`` + ``metrics.record("harness.run_record_failed")`` 并返回
    ``False``，绝不向上抛。
    """
    try:
        try:
            mapping = map_agent_mode(
                agent_mode,
                snapshot_id=snapshot_id or "snapshot",
                workspace_id=workspace_id or "workspace",
                session_id=session_id or "session",
            )
        except ValueError:
            logger.warning(
                "harness run recorder: unknown agent_mode %r; skip run %s",
                agent_mode,
                run_id,
            )
            return False

        goal_text = goal if isinstance(goal, str) and goal.strip() else f"run {run_id}"
        spec_id = f"spec-{run_id}"
        spec = build_run_spec(
            mapping, spec_id=spec_id, run_id=run_id, goal=goal_text
        )
        graph = compile_spec(spec)

        workspace_identifier = workspace_id or "workspace"
        run_store = RunStore(session)
        ledger = LedgerStore(session)

        async with session.begin_nested():
            await run_store.freeze_spec(
                spec,
                run_id=run_id,
                spec_id=spec_id,
                preset=str(spec.preset.value),
                snapshot_id=snapshot_id,
                policy_id=policy_id,
            )
            results = _build_node_results(
                run_id,
                node_summaries,
                default_status=status,
                failure_kind=failure_kind,
                policy_id=policy_id,
                started_at=started_at,
                finished_at=finished_at,
            )
            await run_store.upsert_nodes(run_id, spec_id, results)

            existing_seq = await ledger.latest_seq(run_id)
            if existing_seq > 0:
                logger.debug(
                    "harness run recorder: run %s already has %d ledger event(s); "
                    "skip event write, nodes updated",
                    run_id,
                    existing_seq,
                )
            else:
                created_at = _aware(finished_at) or datetime.now(UTC)
                events = _build_run_events(
                    run_id=run_id,
                    workspace_id=workspace_identifier,
                    snapshot_id=snapshot_id,
                    policy_id=policy_id,
                    spec_id=spec_id,
                    spec_hash=graph.hash,
                    results=results,
                    status=str(status or "").strip().lower(),
                    failure_kind=failure_kind,
                    created_at=created_at,
                )
                for event in events:
                    await ledger.append(event)

                registry = ProjectionRegistry()
                register_default_projections(registry)
                await ledger.rebuild_projection(
                    run_id, TRAJECTORY_TARGET, registry
                )
        return True
    except Exception:
        metrics.record(FAILURE_METRIC)
        logger.warning(
            "harness run recorder failed for run %s", run_id, exc_info=True
        )
        return False


# ------------------------------------------------------- orchestrator 便捷接线


def _is_uuid_text(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return False
    return True


def _agent_run_node_summaries(run: Any) -> list[dict[str, Any]]:
    """从 ``AgentRun`` 的轻量 plan 步骤（agent 名）构造节点摘要。

    本刀无真实 engine 逐节点结算：节点 ``status`` 用 run 级终态近似（docs/58 §4
    记为简化）；``instance_id`` 以 ``<agent>@<序号>`` 保证唯一。plan 为空时退化为
    单节点 summary（``run@1``）。
    """
    summaries: list[dict[str, Any]] = []
    plan = getattr(run, "plan", None) or []
    if isinstance(plan, list):
        for index, step in enumerate(plan):
            if not isinstance(step, dict):
                continue
            agent = str(step.get("agent") or "").strip() or f"step{index + 1}"
            summaries.append(
                {
                    "node_id": agent,
                    "instance_id": f"{agent}@{index + 1}",
                    "output": {},
                    "usage": {},
                }
            )
    if not summaries:
        summaries.append(
            {"node_id": "run", "instance_id": "run@1", "output": {}, "usage": {}}
        )
    return summaries


def _agent_run_failure_kind(status: str) -> str | None:
    text = str(status or "").strip().lower()
    if text == "failed":
        return "run_failed"
    if text == "cancelled":
        return "user_cancelled"
    return None


async def record_agent_run_safely(run_id: Any) -> bool:
    """orchestrator 使用：按 run id 重新载入并记录一次 run（整体 fail-safe）。

    `_remember_episode` 拿到的是可能已 ``expire_on_commit`` 的 ORM 对象，且没有可用
    的 ``AsyncSession``；因此这里用独立 ``SessionLocal`` 重新读取该 run 再调用
    :func:`record_finished_run`，成功后独立 commit（side-channel）。任何异常只
    warning + 返回 ``False``，绝不影响既有 run 行为。

    非 UUID 形状的 run id（单元测试里的 Fake run 常见）直接跳过，避免误查真库。
    """
    if not _is_uuid_text(run_id):
        return False
    try:
        # 延迟导入，确保 harness 任何导入问题都不会影响 orchestrator 的模块加载。
        from app.core.db import SessionLocal
        from app.models.agent import AgentRun

        async with SessionLocal() as session:
            fresh = await session.get(AgentRun, uuid.UUID(str(run_id)))
            if fresh is None:
                return False
            status = str(fresh.status or "")
            ok = await record_finished_run(
                session,
                run_id=str(fresh.id),
                workspace_id=str(fresh.workspace_id) if fresh.workspace_id else None,
                session_id=(
                    str(fresh.conversation_id) if fresh.conversation_id else None
                ),
                agent_mode=str(fresh.agent_mode or ""),
                goal=str(fresh.goal or ""),
                node_summaries=_agent_run_node_summaries(fresh),
                status=status,
                failure_kind=_agent_run_failure_kind(status),
                started_at=fresh.started_at,
                finished_at=fresh.finished_at,
            )
            if ok:
                await session.commit()
            return ok
    except Exception:
        logger.warning(
            "could not record agent run %s to harness", run_id, exc_info=True
        )
        return False

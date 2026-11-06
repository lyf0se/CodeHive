"""``/api/v2`` 初刀：只读查询 + 审批决定 + run 状态写端点（最小写面）。

docs/25 §8.3 把 v2 命令面定成「command → idempotency → event → projection」：
所有写操作先落 ``command_inbox``（幂等收件箱），再分派为 ledger 事件。本模块
是这条链路的第一段 HTTP 面，**刻意保持最小**：

- ``POST /api/v2/commands``：幂等命令入口，``kind`` 白名单只收
  ``approval.decide`` 与 ``run.cancel``；
- ``GET /api/v2/approvals?stream_id=...``：读某 stream 的 pending 审批；
- ``GET /api/v2/runs/{run_id}/nodes``：读 ``run_nodes``（按 ``updated_at`` 降序）。

**lead 裁决（本刀生效，写入 docs/53 §2）**：``kind="chat.turn"`` **不做分派**。
原因：``/chat`` 的 hook 已在 SSE 摄入刀接入 ledger 写入，这里再走
``ChatLedgerService.record_turn`` 会造成同一轮问答**双写** ledger。白名单外
的 kind（含 ``chat.turn``）一律 ``mark(status="rejected",
result={"error": "unsupported kind"})`` 并返回 200（命令已受理、结果为
拒绝；422 只保留给请求体/payload 契约错误，见下文语义表）。

幂等语义（docs/25 §9.1 ``command_inbox``「重投递不得二次执行」）：

- ``CommandInboxStore.submit`` 对同一 ``command_id`` 幂等；**任何**既有行
  （无论 ``pending`` / ``completed`` / ``rejected``）都直接返回既有
  ``status`` + ``result`` 且 ``deduplicated=true``，**不重复执行分派**。
  ``pending`` 行说明上一次尝试在 mark 前崩溃，本刀选择保守不重放——宁可
  卡在 pending，也不冒双写风险（跨进程重放语义留后续刀）。
- 分派成功 → ``mark("completed", result=<副作用摘要>)``；分派失败（422 /
  404 / 409 / 500）→ ``mark("rejected", result={"error": ...})`` 后抛出
  对应 HTTP 错误。重试同一 ``command_id`` 只会拿到既有状态，不会二次执行。

HTTP 语义（每种错误都先 mark 再抛，保证 inbox 与响应一致）：

| 情形 | HTTP | inbox status |
|---|---|---|
| 新命令、分派成功 | 200 | completed |
| 新命令、kind 不在白名单 | 200 | rejected（``unsupported kind``） |
| 重复 ``command_id`` | 200 | 既有 status（不改动） |
| payload 缺字段 / outcome 非法 | 422 | rejected |
| 未知 ``request_id`` | 404 | rejected |
| 审批已 decided（重复决定） | 409 | rejected |
| 其它未预期异常 | 500 | rejected |

事务约定：路由内显式 ``await db.commit()``（与 ``app/api`` 其它写端点一致，
``get_db`` 不 commit）。``run.cancel`` 只做**事件登记**——把 ``run/cancelled``
事件 append 到 ``run_id`` stream；真正的 engine 内 cancel 是进程内对象，
跨进程 cancel（级联停 child / pending approval / LLM stream）留后续刀，
docs/53 如实标注，**不声称 H4 cancel cascade 完成**。

认证：沿用全局 ``require_api_token`` 中间件约定（``API_TOKEN`` 非空时所有
``/api`` 路径需带 token），本模块不新增授权面。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.harness.approval_store import ApprovalStore
from app.harness.command_inbox import CommandInboxStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    Identifier,
    LedgerEvent,
    StreamKind,
    StrictModel,
)
from app.harness.ledger_store import LedgerStore
from app.models.runs import RunNodeRecord

router = APIRouter(prefix="/api/v2", tags=["harness-v2"])

#: 本刀接受的命令 kind 白名单（lead 裁决：chat.turn 不做分派，避免双写）。
SUPPORTED_KINDS = ("approval.decide", "run.cancel")
#: 审批决定允许的 outcome（H0 ``ApprovalOutcome`` 的三个人工决定值；
#: ``unavailable`` 只由超时路径写入，不开放给 HTTP 决定）。
ALLOWED_OUTCOMES = (
    ApprovalOutcome.ALLOWED_ONCE.value,
    ApprovalOutcome.REJECTED.value,
    ApprovalOutcome.CANCELLED.value,
)
#: command_inbox 状态值（与 :mod:`app.harness.command_inbox` 的语义一致）。
STATUS_PENDING = "pending"
STATUS_COMPLETED = "completed"
STATUS_REJECTED = "rejected"
#: ``GET /approvals`` 单页上限（与 harness_events 的分页上限口径一致）。
MAX_LIST_LIMIT = 200
#: approval/decided 与 run/cancelled 事件缺省的 workspace 兜底值
#: （``LedgerEvent.workspace_id`` 是必填 Identifier；命令 payload 可覆盖）。
DEFAULT_WORKSPACE_ID = "workspace-unknown"


class CommandBody(StrictModel):
    """``POST /commands`` 请求体（``extra=forbid``：多余字段 422）。"""

    command_id: Identifier
    kind: Identifier
    session_id: Identifier
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class CommandDispatchError(Exception):
    """分派失败的可翻译异常：携带应返回的 HTTP 状态码与错误消息。"""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


# ------------------------------------------------------------------- helpers


def _workspace_id_from(payload: dict[str, Any]) -> str:
    """从命令 payload 取 ``workspace_id``，缺省用兜底值（必填列）。"""
    value = payload.get("workspace_id")
    if isinstance(value, str) and value.strip():
        return value
    return DEFAULT_WORKSPACE_ID


async def _dispatch_approval_decide(
    command_id: str,
    payload: dict[str, Any],
    *,
    approvals: ApprovalStore,
    ledger: LedgerStore,
) -> dict[str, Any]:
    """``kind="approval.decide"``：写入一次决定并登记 ``approval/decided`` 事件。

    ``decided_seq`` 取该审批所在 stream 的 ``latest_seq + 1``——与紧随其后
    append 的 ledger 事件 seq 相同，让决定行的 ``decided_seq`` 直接指向
    stream 里的 ``approval/decided`` 事件（可回放对账）。``event_id`` 用
    ``f"approval/decided:{request_id}"``：``request_id`` 全局唯一且只能决定
    一次，事件 id 因此天然唯一（重复 decide 在 ``ApprovalStore.decide`` 的
    ``ValueError`` 处就被拦下，不会走到重复 append）。
    """
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not request_id.strip():
        raise CommandDispatchError(422, "payload.request_id is required")
    outcome = payload.get("outcome")
    if outcome not in ALLOWED_OUTCOMES:
        raise CommandDispatchError(
            422,
            f"payload.outcome must be one of {', '.join(ALLOWED_OUTCOMES)}",
        )

    record = await approvals.get(request_id)
    if record is None:
        raise CommandDispatchError(404, f"unknown approval request_id: {request_id!r}")
    stream_id = record["stream_id"] or request_id

    now = datetime.now(UTC)
    seq = await ledger.latest_seq(stream_id) + 1
    decision = ApprovalDecision(
        request_id=request_id,
        outcome=ApprovalOutcome(outcome),
        decided_seq=seq,
        actor=Actor.HUMAN,
        reason=str(payload.get("reason") or ""),
        decided_at=now,
    )
    try:
        decided = await approvals.decide(request_id, decision)
    except ValueError as exc:
        # ``ApprovalStore.decide``：重复决定 → ValueError；翻译为 409。
        raise CommandDispatchError(409, str(exc)) from exc

    event = LedgerEvent.model_validate(
        {
            "event_id": f"approval/decided:{request_id}",
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": seq,
            "type": "approval/decided",
            "actor": Actor.HUMAN,
            "workspace_id": _workspace_id_from(payload),
            "snapshot_id": None,
            "policy_id": record.get("policy_id"),
            "model_visible": True,
            "payload": {
                "request_id": request_id,
                "outcome": outcome,
                "decided_seq": seq,
                "reason": decision.reason,
            },
            "causation_id": command_id,
            "correlation_id": None,
            "created_at": now,
        }
    )
    await ledger.append(event)
    return {
        "request_id": request_id,
        "outcome": outcome,
        "decided_seq": seq,
        "event_id": event.event_id,
        "seq": seq,
        "approval": decided,
    }


async def _dispatch_run_cancel(
    command_id: str,
    payload: dict[str, Any],
    *,
    ledger: LedgerStore,
) -> dict[str, Any]:
    """``kind="run.cancel"``：只做事件登记（``run/cancelled``）。

    **边界**：engine 内 cancel 是进程内对象，本端点不与任何运行中的
    RunEngineCore 通信；跨进程级联 cancel（child / pending approval /
    LLM stream / Docker）留后续刀。事件 ``event_id`` 含 ``command_id``：
    同一命令经 inbox 幂等去重，不同命令对同一 run 的取消各自成行（审计链）。
    """
    run_id = payload.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise CommandDispatchError(422, "payload.run_id is required")

    now = datetime.now(UTC)
    seq = await ledger.latest_seq(run_id) + 1
    reason = str(payload.get("reason") or "")
    event = LedgerEvent.model_validate(
        {
            "event_id": f"run/cancelled:{run_id}:{command_id}",
            "stream_id": run_id,
            "stream_kind": StreamKind.RUN,
            "seq": seq,
            "type": "run/cancelled",
            "actor": Actor.SYSTEM,
            "workspace_id": _workspace_id_from(payload),
            "snapshot_id": None,
            "policy_id": None,
            "model_visible": True,
            "payload": {"run_id": run_id, "reason": reason, "source": "api_v2"},
            "causation_id": command_id,
            "correlation_id": None,
            "created_at": now,
        }
    )
    await ledger.append(event)
    return {"run_id": run_id, "event_id": event.event_id, "seq": seq}


async def _dispatch(
    command_id: str,
    kind: str,
    payload: dict[str, Any],
    *,
    approvals: ApprovalStore,
    ledger: LedgerStore,
) -> dict[str, Any]:
    """按 kind 分派；白名单外一律拒绝（lead 裁决，见模块 docstring）。"""
    if kind == "approval.decide":
        return await _dispatch_approval_decide(
            command_id, payload, approvals=approvals, ledger=ledger
        )
    if kind == "run.cancel":
        return await _dispatch_run_cancel(command_id, payload, ledger=ledger)
    raise CommandDispatchError(200, "unsupported kind")


# -------------------------------------------------------------------- routes


@router.post("/commands")
async def submit_command(
    body: CommandBody, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """幂等命令入口：查既有 → submit → 分派 → mark，全程单事务。

    返回 ``{"command_id", "status", "deduplicated", "result"}``：

    - ``deduplicated=true``：``command_id`` 已存在（任意 status，**含
      pending**——上次尝试在 mark 前崩溃的行也不重放），原样返回既有
      ``status`` 与 ``result``，不重复执行；
    - ``deduplicated=false`` 且 ``status="completed"``：新命令分派成功，
      ``result`` 是副作用摘要（决定值 / 事件 id / seq）；
    - ``deduplicated=false`` 且 ``status="rejected"``：命令已受理但未产生
      副作用。kind 白名单外返回 200 + ``result={"error": "unsupported
      kind"}``；payload 契约错误 422；未知 request_id 404；重复决定 409；
      未预期异常 500。所有失败路径都先 ``mark(rejected)`` 并 commit，
      再抛出 HTTP 错误，保证 inbox 与响应一致。

    顺序说明：先 ``inbox.get`` 再 ``submit``——``submit`` 对「新插入」与
    「既有 pending 行」都返回 ``"pending"``，单靠返回值无法区分二者，会把
    崩溃残留的 pending 行当作新命令二次执行。已知边界：两个并发请求同时
    通过 get 检查时，靠 ``submit`` 的唯一约束兜底——并发方撞约束后回读到
    pending 行仍会二次分派；本刀按「单进程串行分派」假设处理该竞态，多
    worker 互斥留后续刀（docs/53 §2）。
    """
    inbox = CommandInboxStore(db)
    ledger = LedgerStore(db)
    approvals = ApprovalStore(db)

    existing = await inbox.get(body.command_id)
    if existing is not None:
        return {
            "command_id": body.command_id,
            "status": existing["status"],
            "deduplicated": True,
            "result": existing["result"],
        }

    await inbox.submit(
        body.command_id,
        body.session_id,
        kind=body.kind,
        payload=body.payload,
    )
    try:
        result = await _dispatch(
            body.command_id,
            body.kind,
            body.payload,
            approvals=approvals,
            ledger=ledger,
        )
        await inbox.mark(body.command_id, STATUS_COMPLETED, result=result)
        await db.commit()
        return {
            "command_id": body.command_id,
            "status": STATUS_COMPLETED,
            "deduplicated": False,
            "result": result,
        }
    except CommandDispatchError as exc:
        await inbox.mark(
            body.command_id, STATUS_REJECTED, result={"error": exc.message}
        )
        await db.commit()
        if exc.status_code == 200:
            # 白名单外 kind：命令已受理、结果为拒绝，用 200 承载（见语义表）。
            return {
                "command_id": body.command_id,
                "status": STATUS_REJECTED,
                "deduplicated": False,
                "result": {"error": exc.message},
            }
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    except Exception as exc:  # noqa: BLE001 - 未预期失败也要落到 inbox
        await inbox.mark(
            body.command_id,
            STATUS_REJECTED,
            result={"error": f"internal error: {exc}"},
        )
        await db.commit()
        raise HTTPException(status_code=500, detail="command dispatch failed") from exc


@router.get("/approvals")
async def list_approvals(
    stream_id: str = Query(..., description="按 stream 过滤 pending 审批"),
    limit: int = Query(50, ge=1, le=MAX_LIST_LIMIT),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """列出某 stream 的 pending 审批（只读；decided / unavailable 不返回）。

    ``ApprovalStore.list_pending`` 按 ``created_at`` 升序返回；本端点只做
    形状包装（``{"stream_id", "requests": [...]}``），不新增过滤语义。
    """
    approvals = ApprovalStore(db)
    requests = await approvals.list_pending(stream_id, limit=limit)
    return {"stream_id": stream_id, "requests": requests}


@router.get("/runs/{run_id}/nodes")
async def list_run_nodes(
    run_id: str, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """读某 run 的节点实例行（只读），按 ``updated_at`` 降序。

    直接 select :class:`app.models.runs.RunNodeRecord`，不经投影——节点实例
    行是 RunStore 结算的持久半边，本端点只暴露读取。run 无节点时返回
    ``{"run_id", "nodes": []}``（合法空帧，不是 404：run 未开始结算不等于
    资源不存在）。
    """
    rows = (
        (
            await db.scalars(
                select(RunNodeRecord)
                .where(RunNodeRecord.run_id == run_id)
                .order_by(
                    RunNodeRecord.updated_at.desc(), RunNodeRecord.node_id.asc()
                )
            )
        )
        .all()
    )
    nodes = [
        {
            "run_id": row.run_id,
            "node_id": row.node_id,
            "instance_id": row.instance_id,
            "status": row.status,
            "spec_id": row.spec_id,
            "policy_id": row.policy_id,
            "budget": row.budget,
            "usage": row.usage,
            "result_artifact_id": row.result_artifact_id,
            "error": row.error,
            "created_at": row.created_at.isoformat(),
            "updated_at": row.updated_at.isoformat(),
        }
        for row in rows
    ]
    return {"run_id": run_id, "nodes": nodes}


# 供测试/运维确认白名单（轻量常量导出）。
__all__ = [
    "ALLOWED_OUTCOMES",
    "CommandBody",
    "CommandDispatchError",
    "SUPPORTED_KINDS",
    "router",
]

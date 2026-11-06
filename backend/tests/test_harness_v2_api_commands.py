"""``/api/v2`` 初刀命令面（只读查询 + 审批决定 + run 状态写端点）的真实 PG 用例。

用 ``httpx.ASGITransport`` 指向真实 ``app`` 发**真实 HTTP 请求**（与
``test_harness_v2_sse_compat.py`` 同风格），走真实 Postgres：

- 幂等断言的中心是 **ledger 行数**：同一 ``command_id`` 重放后，
  ``ledger_events`` 行数不得变化（副作用只发生一次）；
- 审批路径：先直接用 ``ApprovalStore.ask`` 造 pending，再经 HTTP decide；
- run.cancel 只断言 ``run/cancelled`` 事件登记（跨进程 cancel 不在本刀）。

每个用例使用唯一 ``session_id`` / ``stream_id`` / ``run_id`` /
``command_id``，``finally`` 中清理 ``command_inbox`` / ``approval_requests``
/ ``ledger_events`` / ``projection_snapshots`` / ``run_nodes`` 对应行并
commit，不污染开发库。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.harness.approval_store import ApprovalStore
from app.harness.command_inbox import CommandInboxStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)
from app.main import app
from app.models.approval import ApprovalRequestRecord
from app.models.knowledge import CommandInboxRecord
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.models.runs import RunNodeRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


# --------------------------------------------------------------------- helpers


def make_approval_request(request_id: str, stream_id: str) -> ApprovalRequest:
    """构造一个字段完整、状态为 pending 的 H0 审批请求（与 approval_store 刀同形）。"""
    return ApprovalRequest(
        request_id=request_id,
        stream_id=stream_id,
        kind="tool",
        status=ApprovalStatus.PENDING,
        asked_seq=1,
        policy_id="policy-workspace-write",
        description="api v2 decide test",
    )


async def count_ledger_events(db_session, *stream_ids: str) -> int:
    """统计若干 stream 的 ledger 事件行数（幂等断言的权威口径）。"""
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(LedgerEventRecord)
            .where(LedgerEventRecord.stream_id.in_(stream_ids))
        )
        or 0
    )


async def list_event_types(db_session, stream_id: str) -> list[tuple[int, str]]:
    rows = (
        await db_session.scalars(
            select(LedgerEventRecord)
            .where(LedgerEventRecord.stream_id == stream_id)
            .order_by(LedgerEventRecord.seq)
        )
    ).all()
    return [(row.seq, row.type) for row in rows]


# ------------------------------------------------------------------- fixtures


class Keys:
    """一个用例的唯一键集合与清理逻辑。"""

    def __init__(self) -> None:
        self.command_id = f"cmd-{uuid.uuid4().hex}"
        self.session_id = f"session-{uuid.uuid4().hex}"
        self.stream_id = f"stream-{uuid.uuid4().hex}"
        self.run_id = f"run-{uuid.uuid4().hex}"
        self.request_id = f"req-{uuid.uuid4().hex}"
        self.secondary_request_id = f"req-{uuid.uuid4().hex}"


@pytest_asyncio.fixture(loop_scope="session")
async def keys(db_session):
    """每个用例唯一的键集合；结束时清理本用例可能写入的全部表。"""
    value = Keys()
    try:
        yield value
    finally:
        await db_session.execute(
            delete(CommandInboxRecord).where(
                CommandInboxRecord.session_id == value.session_id
            )
        )
        await db_session.execute(
            delete(ApprovalRequestRecord).where(
                ApprovalRequestRecord.stream_id == value.stream_id
            )
        )
        await db_session.execute(
            delete(LedgerEventRecord).where(
                LedgerEventRecord.stream_id.in_([value.stream_id, value.run_id])
            )
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id.in_([value.stream_id, value.run_id])
            )
        )
        await db_session.execute(
            delete(RunNodeRecord).where(RunNodeRecord.run_id == value.run_id)
        )
        await db_session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def api_client():
    """指向真实 ``app`` 的 ASGI 客户端（真实 HTTP，不发假请求）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        yield client


def command_body(keys: Keys, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "command_id": keys.command_id,
        "kind": kind,
        "session_id": keys.session_id,
        "payload": payload,
    }


# --------------------------------------------- POST /commands：approval.decide


async def test_command_is_idempotent_by_ledger_row_count(
    db_session, keys, api_client
) -> None:
    """同 command_id 两次 POST：第二次 deduplicated=true，ledger 行数不变。"""
    approvals = ApprovalStore(db_session)
    created = await approvals.ask(make_approval_request(keys.request_id, keys.stream_id))
    await db_session.commit()
    assert created["status"] == "pending"

    body = command_body(
        keys,
        "approval.decide",
        {"request_id": keys.request_id, "outcome": "allowed-once"},
    )
    first = await api_client.post("/api/v2/commands", json=body)
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["deduplicated"] is False
    assert first_body["status"] == "completed"
    assert first_body["result"]["outcome"] == "allowed-once"
    assert first_body["result"]["seq"] == 1  # 空 stream 从 1 起

    # 决定生效：fail-closed 语义下只有 allowed-once 可执行。
    assert await ApprovalStore(db_session).is_executable(keys.request_id) is True

    events_after_first = await count_ledger_events(db_session, keys.stream_id)
    assert events_after_first == 1
    assert await list_event_types(db_session, keys.stream_id) == [
        (1, "approval/decided")
    ]

    second = await api_client.post("/api/v2/commands", json=body)
    assert second.status_code == 200
    second_body = second.json()
    assert second_body["deduplicated"] is True
    assert second_body["status"] == "completed"
    assert second_body["result"] == first_body["result"]

    # 副作用只发生一次：ledger 行数与事件类型完全不变。
    assert await count_ledger_events(db_session, keys.stream_id) == events_after_first


async def test_approval_decide_duplicate_decision_returns_409(
    db_session, keys, api_client
) -> None:
    """已决定的 request 再发一条**新** command_id 的决定 → 409、inbox rejected。"""
    approvals = ApprovalStore(db_session)
    await approvals.ask(make_approval_request(keys.request_id, keys.stream_id))
    await db_session.commit()

    body = command_body(
        keys,
        "approval.decide",
        {"request_id": keys.request_id, "outcome": "rejected"},
    )
    first = await api_client.post("/api/v2/commands", json=body)
    assert first.status_code == 200
    assert first.json()["result"]["outcome"] == "rejected"

    duplicate = command_body(
        keys,
        "approval.decide",
        {"request_id": keys.request_id, "outcome": "allowed-once"},
    )
    # 换 command_id 再投：绕开 inbox 幂等，撞审批一次性决定约束。
    duplicate["command_id"] = f"{keys.command_id}-retry"
    second = await api_client.post("/api/v2/commands", json=duplicate)
    assert second.status_code == 409
    assert "already decided" in second.json()["detail"]

    inbox = CommandInboxStore(db_session)
    retry_row = await inbox.get(duplicate["command_id"])
    assert retry_row is not None
    assert retry_row["status"] == "rejected"
    assert "already decided" in retry_row["result"]["error"]

    # 决定未被改写，事件也不双写。
    row = await db_session.scalar(
        select(ApprovalRequestRecord).where(
            ApprovalRequestRecord.request_id == keys.request_id
        )
    )
    assert row is not None
    assert row.outcome == "rejected"
    assert await count_ledger_events(db_session, keys.stream_id) == 1


async def test_approval_decide_unknown_request_returns_404(
    db_session, keys, api_client
) -> None:
    """未知 request_id → 404，命令落 rejected。"""
    body = command_body(
        keys,
        "approval.decide",
        {"request_id": keys.request_id, "outcome": "allowed-once"},
    )
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 404

    inbox = CommandInboxStore(db_session)
    row = await inbox.get(keys.command_id)
    assert row is not None
    assert row["status"] == "rejected"
    assert "unknown approval request_id" in row["result"]["error"]
    assert await count_ledger_events(db_session, keys.stream_id) == 0


async def test_approval_decide_invalid_outcome_returns_422(
    db_session, keys, api_client
) -> None:
    """payload 契约错误（outcome 非法）→ 422 + inbox rejected，不产生副作用。"""
    approvals = ApprovalStore(db_session)
    await approvals.ask(make_approval_request(keys.request_id, keys.stream_id))
    await db_session.commit()

    body = command_body(
        keys,
        "approval.decide",
        {"request_id": keys.request_id, "outcome": "unavailable"},
    )
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 422

    inbox = CommandInboxStore(db_session)
    row = await inbox.get(keys.command_id)
    assert row is not None
    assert row["status"] == "rejected"
    assert "outcome" in row["result"]["error"]
    # unavailable 不是 HTTP 可写的决定：审批保持 pending、无事件。
    record = await approvals.get(keys.request_id)
    assert record is not None
    assert record["status"] == "pending"
    assert await count_ledger_events(db_session, keys.stream_id) == 0


# ------------------------------------------------- POST /commands：run.cancel


async def test_run_cancel_appends_event_once(db_session, keys, api_client) -> None:
    """run.cancel 写 ``run/cancelled`` 事件；同命令重放不双写。"""
    body = command_body(keys, "run.cancel", {"run_id": keys.run_id})
    first = await api_client.post("/api/v2/commands", json=body)
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["status"] == "completed"
    assert first_body["result"]["run_id"] == keys.run_id
    assert first_body["result"]["seq"] == 1

    assert await list_event_types(db_session, keys.run_id) == [(1, "run/cancelled")]

    replay = await api_client.post("/api/v2/commands", json=body)
    assert replay.status_code == 200
    assert replay.json()["deduplicated"] is True
    assert replay.json()["status"] == "completed"

    assert await count_ledger_events(db_session, keys.run_id) == 1


async def test_run_cancel_requires_run_id(db_session, keys, api_client) -> None:
    """payload 缺 ``run_id`` → 422 + inbox rejected。"""
    body = command_body(keys, "run.cancel", {})
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 422

    inbox = CommandInboxStore(db_session)
    row = await inbox.get(keys.command_id)
    assert row is not None
    assert row["status"] == "rejected"


# ------------------------------------------------ POST /commands：白名单与幂等


async def test_unsupported_kind_is_rejected_with_200(db_session, keys, api_client) -> None:
    """chat.turn 不分派（lead 裁决避免双写）：200 + status=rejected。"""
    body = command_body(
        keys,
        "chat.turn",
        {"question": "q", "answer": "a", "workspace_id": "w", "conversation_id": "c"},
    )
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "rejected"
    assert payload["deduplicated"] is False
    assert payload["result"] == {"error": "unsupported kind"}

    # 无副作用：session stream 与 run stream 都没有事件。
    assert await count_ledger_events(db_session, keys.stream_id, keys.run_id) == 0

    replay = await api_client.post("/api/v2/commands", json=body)
    assert replay.status_code == 200
    assert replay.json()["deduplicated"] is True
    assert replay.json()["status"] == "rejected"
    assert await count_ledger_events(db_session, keys.stream_id, keys.run_id) == 0


async def test_duplicate_pending_command_is_not_reexecuted(
    db_session, keys, api_client
) -> None:
    """inbox 已有 pending 行（上次 mark 前崩溃）→ 返回既有状态、不重放。"""
    inbox = CommandInboxStore(db_session)
    await inbox.submit(keys.command_id, keys.session_id, kind="run.cancel", payload={})
    await db_session.commit()

    body = command_body(keys, "run.cancel", {"run_id": keys.run_id})
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["deduplicated"] is True
    assert payload["status"] == "pending"

    row = await inbox.get(keys.command_id)
    assert row is not None
    assert row["status"] == "pending"  # 既有行未被改写
    assert await count_ledger_events(db_session, keys.run_id) == 0


# ------------------------------------------------------------- GET /approvals


def _decision(request_id: str, outcome: ApprovalOutcome) -> ApprovalDecision:
    """构造一个单次决定（仅用于测试内直接驱动 ``ApprovalStore``）。"""
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=1,
        actor=Actor.HUMAN,
        reason="test",
        decided_at=NOW,
    )


async def test_list_approvals_returns_only_pending(db_session, keys, api_client) -> None:
    """GET /approvals 只返回 pending；decided 的请求不出现。"""
    approvals = ApprovalStore(db_session)
    await approvals.ask(make_approval_request(keys.request_id, keys.stream_id))
    await approvals.ask(
        make_approval_request(keys.secondary_request_id, keys.stream_id)
    )
    await db_session.commit()

    response = await api_client.get(
        "/api/v2/approvals", params={"stream_id": keys.stream_id}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["stream_id"] == keys.stream_id
    assert {item["request_id"] for item in body["requests"]} == {
        keys.request_id,
        keys.secondary_request_id,
    }

    # 决定其一后只剩另一个。
    decided = await approvals.decide(
        keys.request_id,
        _decision(keys.request_id, ApprovalOutcome.ALLOWED_ONCE),
    )
    assert decided["status"] == "decided"
    await db_session.commit()

    after = await api_client.get(
        "/api/v2/approvals", params={"stream_id": keys.stream_id}
    )
    assert after.status_code == 200
    assert [item["request_id"] for item in after.json()["requests"]] == [
        keys.secondary_request_id
    ]


# ------------------------------------------------------- GET /runs/{id}/nodes


async def test_run_nodes_returns_rows_ordered_by_updated_at(
    db_session, keys, api_client
) -> None:
    """手工插两行节点实例 → 端点按 ``updated_at`` 降序返回。"""
    older = RunNodeRecord(
        run_id=keys.run_id,
        node_id="planner",
        instance_id="inst-1",
        status="completed",
        spec_id="spec-1",
        policy_id="policy-read-only",
        budget={"steps": 3},
        usage={"model_calls": 1},
        created_at=NOW,
        updated_at=NOW,
    )
    newer = RunNodeRecord(
        run_id=keys.run_id,
        node_id="coder",
        instance_id="inst-2",
        status="failed",
        error="assertion failed",
        created_at=NOW + timedelta(seconds=5),
        updated_at=NOW + timedelta(seconds=5),
    )
    db_session.add_all([older, newer])
    await db_session.commit()

    response = await api_client.get(f"/api/v2/runs/{keys.run_id}/nodes")
    assert response.status_code == 200
    body = response.json()
    assert body["run_id"] == keys.run_id
    assert [node["node_id"] for node in body["nodes"]] == ["coder", "planner"]
    first, second = body["nodes"]
    assert first["status"] == "failed"
    assert first["error"] == "assertion failed"
    assert second["status"] == "completed"
    assert second["budget"] == {"steps": 3}
    assert second["usage"] == {"model_calls": 1}
    assert second["spec_id"] == "spec-1"


async def test_run_nodes_unknown_run_returns_empty_frame(api_client) -> None:
    """未知 run 返回合法空帧（不 404：未结算不等于资源不存在）。"""
    missing = f"run-{uuid.uuid4().hex}"
    response = await api_client.get(f"/api/v2/runs/{missing}/nodes")
    assert response.status_code == 200
    assert response.json() == {"run_id": missing, "nodes": []}

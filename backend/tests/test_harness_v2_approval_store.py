"""持久审批存储（H3 第二刀 ``ApprovalStore``）的真实 PG 用例。

每个用例使用唯一 ``req-<uuid4>`` / ``stream-<uuid4>``，结束时按 stream 删除
``approval_requests`` 本用例行并 commit，避免污染开发库。依赖 ``db_session``
夹具；DB 不可用时由 ``database_ready`` 触发 skip。

fail-closed 是本文件的中心断言：只有 ``decided`` + ``allowed-once`` 才可执行，
``unavailable``（超时）与 rejected / cancelled / pending / 不存在都不是允许。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.harness.approval_store import ApprovalStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)
from app.models.approval import ApprovalRequestRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
VIEW_KEYS = {
    "request_id",
    "stream_id",
    "kind",
    "status",
    "outcome",
    "asked_seq",
    "decided_seq",
    "expires_at",
    "payload",
}


def make_request(
    request_id: str,
    stream_id: str,
    *,
    asked_seq: int = 1,
    expires_at: datetime | None = None,
    description: str = "needs approval",
    kind: str = "tool",
) -> ApprovalRequest:
    """构造一个字段完整、状态为 pending 的 H0 审批请求。"""
    return ApprovalRequest(
        request_id=request_id,
        stream_id=stream_id,
        kind=kind,
        status=ApprovalStatus.PENDING,
        asked_seq=asked_seq,
        expires_at=expires_at,
        policy_id="policy-workspace-write",
        description=description,
    )


def make_decision(
    request_id: str,
    outcome: ApprovalOutcome = ApprovalOutcome.ALLOWED_ONCE,
    *,
    decided_seq: int = 7,
) -> ApprovalDecision:
    """构造一个单次决定；默认是唯一可放行的 ``allowed-once``。"""
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=decided_seq,
        actor=Actor.HUMAN,
        reason="test decision",
        decided_at=NOW,
    )


async def _count_rows(db_session, stream_id: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(ApprovalRequestRecord)
            .where(ApprovalRequestRecord.stream_id == stream_id)
        )
        or 0
    )


@pytest_asyncio.fixture(loop_scope="session")
async def approval_keys(db_session):
    """每个用例唯一的 (request_id, stream_id)，结束时清理该 stream 的所有行。"""
    values = (f"req-{uuid.uuid4().hex}", f"stream-{uuid.uuid4().hex}")
    try:
        yield values
    finally:
        await db_session.execute(
            delete(ApprovalRequestRecord).where(
                ApprovalRequestRecord.stream_id == values[1]
            )
        )
        await db_session.commit()


async def test_ask_is_idempotent_and_never_overwrites_decided(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)

    first = await store.ask(make_request(request_id, stream_id))
    second = await store.ask(
        make_request(request_id, stream_id, description="second delivery")
    )

    assert set(first) == VIEW_KEYS
    assert first["status"] == "pending"
    assert first["outcome"] is None
    assert first["payload"] == {"description": "needs approval"}
    # 第二次 ask 是幂等读：不新增行，也不覆盖既有 payload。
    assert second == first
    assert await _count_rows(db_session, stream_id) == 1

    decided = await store.decide(request_id, make_decision(request_id, decided_seq=5))
    assert decided["status"] == "decided"
    assert decided["outcome"] == "allowed-once"
    await db_session.commit()

    third = await store.ask(
        make_request(request_id, stream_id, description="after decision")
    )
    assert third["status"] == "decided"
    assert third["outcome"] == "allowed-once"
    assert third["decided_seq"] == 5
    assert third["payload"] == {"description": "needs approval"}
    assert await _count_rows(db_session, stream_id) == 1


async def test_decide_writes_outcome_once_and_rejects_repeat_or_unknown(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)
    await store.ask(make_request(request_id, stream_id))

    updated = await store.decide(
        request_id, make_decision(request_id, decided_seq=7), decided_seq=9
    )
    assert updated["request_id"] == request_id
    assert updated["stream_id"] == stream_id
    assert updated["kind"] == "tool"
    assert updated["status"] == "decided"
    assert updated["outcome"] == "allowed-once"
    assert updated["decided_seq"] == 9
    assert updated["asked_seq"] == 1

    with pytest.raises(ValueError, match="approval already decided"):
        await store.decide(
            request_id,
            make_decision(request_id, outcome=ApprovalOutcome.REJECTED, decided_seq=10),
        )

    with pytest.raises(KeyError, match="unknown approval request_id"):
        await store.decide(
            f"{request_id}-missing", make_decision(f"{request_id}-missing")
        )

    # 重复决定失败后，既有决定保持不变，事务仍可继续使用。
    assert await store.get(request_id) == updated
    assert await store.is_executable(request_id) is True


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (ApprovalOutcome.ALLOWED_ONCE, True),
        (ApprovalOutcome.REJECTED, False),
        (ApprovalOutcome.CANCELLED, False),
        (ApprovalOutcome.UNAVAILABLE, False),
        (None, False),  # pending
    ],
    ids=["allowed-once", "rejected", "cancelled", "unavailable", "pending"],
)
async def test_is_executable_is_fail_closed(
    db_session, approval_keys, outcome: ApprovalOutcome | None, expected: bool
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)
    await store.ask(make_request(request_id, stream_id))
    if outcome is not None:
        await store.decide(request_id, make_decision(request_id, outcome=outcome))

    assert await store.is_executable(request_id) is expected
    assert await store.is_executable(f"{request_id}-missing") is False


async def test_expire_marks_unavailable_and_never_allows(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)
    await store.ask(make_request(request_id, stream_id, expires_at=NOW))

    expired = await store.expire(request_id, decided_seq=3)
    assert expired["status"] == "decided"
    assert expired["outcome"] == "unavailable"
    assert expired["decided_seq"] == 3
    assert await store.is_executable(request_id) is False
    assert await _count_rows(db_session, stream_id) == 1

    # 已 decided 的请求不会被 expire 改写。
    again = await store.expire(request_id, decided_seq=99)
    assert again == expired
    assert await store.get(request_id) == expired

    with pytest.raises(KeyError, match="unknown approval request_id"):
        await store.expire(f"{request_id}-missing")


async def test_expire_overdue_only_touches_overdue_pending(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)

    overdue_1 = f"{request_id}-overdue-1"
    overdue_2 = f"{request_id}-overdue-2"
    future = f"{request_id}-future"
    no_expiry = f"{request_id}-no-expiry"
    decided = f"{request_id}-decided"

    await store.ask(
        make_request(overdue_1, stream_id, expires_at=NOW - timedelta(hours=2))
    )
    await store.ask(
        make_request(overdue_2, stream_id, expires_at=NOW - timedelta(hours=1))
    )
    await store.ask(make_request(future, stream_id, expires_at=NOW + timedelta(hours=1)))
    await store.ask(make_request(no_expiry, stream_id))
    await store.ask(
        make_request(decided, stream_id, expires_at=NOW - timedelta(hours=3))
    )
    await store.decide(
        decided,
        make_decision(decided, outcome=ApprovalOutcome.REJECTED, decided_seq=4),
    )

    assert await store.expire_overdue(now=NOW, limit=1) == 1
    assert await store.expire_overdue(now=NOW, limit=10) == 1
    # 已全部处理，再次扫描为 0。
    assert await store.expire_overdue(now=NOW, limit=10) == 0

    overdue_1_row = await store.get(overdue_1)
    overdue_2_row = await store.get(overdue_2)
    assert overdue_1_row is not None and overdue_1_row["outcome"] == "unavailable"
    assert overdue_2_row is not None and overdue_2_row["outcome"] == "unavailable"
    assert await store.is_executable(overdue_1) is False
    assert await store.is_executable(overdue_2) is False

    future_row = await store.get(future)
    no_expiry_row = await store.get(no_expiry)
    decided_row = await store.get(decided)
    assert future_row is not None and future_row["status"] == "pending"
    assert no_expiry_row is not None and no_expiry_row["status"] == "pending"
    assert decided_row is not None
    assert decided_row["status"] == "decided"
    assert decided_row["outcome"] == "rejected"
    assert decided_row["decided_seq"] == 4

    with pytest.raises(ValueError, match="limit must be positive"):
        await store.expire_overdue(now=NOW, limit=0)


async def test_list_pending_returns_only_pending_in_created_order(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)

    first = f"{request_id}-first"
    second = f"{request_id}-second"
    third = f"{request_id}-third"
    await store.ask(make_request(first, stream_id))
    await store.ask(make_request(second, stream_id))
    await store.ask(make_request(third, stream_id))
    await store.decide(
        second, make_decision(second, outcome=ApprovalOutcome.REJECTED, decided_seq=2)
    )

    # server_default 的 now() 在同一事务内相同，显式写入可区分的时间戳以验证排序。
    records = (
        await db_session.scalars(
            select(ApprovalRequestRecord).where(
                ApprovalRequestRecord.stream_id == stream_id
            )
        )
    ).all()
    stamps = {
        first: NOW,
        second: NOW + timedelta(seconds=1),
        third: NOW + timedelta(seconds=2),
    }
    for record in records:
        record.created_at = stamps[record.request_id]
    await db_session.flush()

    pending = await store.list_pending(stream_id)
    assert [row["request_id"] for row in pending] == [first, third]
    assert {row["status"] for row in pending} == {"pending"}
    assert all(row["outcome"] is None for row in pending)

    assert [row["request_id"] for row in await store.list_pending(stream_id, limit=1)] == [
        first
    ]
    assert await store.list_pending(f"{stream_id}-other") == []

    with pytest.raises(ValueError, match="limit must be positive"):
        await store.list_pending(stream_id, limit=0)


async def test_writes_visible_in_same_session_without_commit(
    db_session, approval_keys
) -> None:
    request_id, stream_id = approval_keys
    store = ApprovalStore(db_session)

    await store.ask(make_request(request_id, stream_id))
    # 没有 commit；SessionLocal 关闭了 autoflush，若写方法不 flush，这里会是 None。
    pending = await store.get(request_id)
    assert pending is not None
    assert pending["status"] == "pending"
    assert await _count_rows(db_session, stream_id) == 1

    await store.decide(request_id, make_decision(request_id, decided_seq=8))
    decided = await store.get(request_id)
    assert decided is not None
    assert decided["status"] == "decided"
    assert decided["outcome"] == "allowed-once"
    assert decided["decided_seq"] == 8
    assert await store.is_executable(request_id) is True
    assert await _count_rows(db_session, stream_id) == 1


async def test_view_shape_is_stable() -> None:
    """``_to_dict`` 的键集合是公开契约；这里用纯函数级断言锁住。"""
    from app.harness.approval_store import _to_dict

    record = ApprovalRequestRecord(
        request_id="req-shape",
        stream_id="stream-shape",
        kind="tool",
        status="pending",
        outcome=None,
        payload={"description": ""},
        policy_id="policy-shape",
        asked_seq=1,
        decided_seq=None,
        expires_at=None,
    )
    view: dict[str, Any] = _to_dict(record)
    assert set(view) == VIEW_KEYS
    assert view["payload"] == {"description": ""}

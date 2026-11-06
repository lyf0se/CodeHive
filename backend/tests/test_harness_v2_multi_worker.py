"""H3 退出条件收口：多 worker / 并发零副作用验证（真实 PG + 独立 session）。

本文件用**两个互不共享的 ``SessionLocal()`` 会话**模拟两个 worker，在真实
Postgres 上验证：

1. 并发 ``decide``（``asyncio.gather``）：``ApprovalStore.decide`` 已改为
   条件 ``UPDATE ... WHERE status='pending'``，两个会话同时决定时**恰好一个**
   成功（``rowcount==1``），另一个拿到 ``ValueError: approval already decided``；
   ``approval_requests`` 只有 1 行；
2. 失败方 session 不被污染（抛错后仍可 ``SELECT 1``，无 PendingRollbackError）；
3. 决定提交后，新会话（等价于 worker 重启）读到 ``is_executable`` 仍为 True；
4. 并发 ``execute_approved_apply``（``asyncio.gather`` + 两个独立 session）：
   ``consume`` 原子认领执行权，**只有一个 worker 真正落盘一次**，另一个在
   consume 处被拒（``ApplyRejectedError: approval already consumed``）且零写入；
   另有陈旧快照 worker 的 fail-closed 用例，证明第二个 worker 在看不到已提交
   决定时零额外写入；
5. 并发 ``CommandInboxStore.submit``：唯一约束保证只有 1 行，两次返回同一
   status。

**编排方式（重要，勿误读）**：上述并发用例都用真正的 ``asyncio.gather`` +
两个独立 ``SessionLocal()``，各自在结束时 ``commit``（让条件 UPDATE 的原子性
在数据库层生效；未提交的消费戳在 session 关闭时会被回滚）。这证明的是数据库
层的并发可见性与条件更新语义，不是真实多进程调度（见 docs/68 §5 局限）。

所有用例使用唯一 ``req-<uuid4>`` / ``stream-<uuid4>`` / ``cmd-<uuid4>``，
``finally`` 中删除本用例行并 commit，不污染开发库。DB 不可用时由
``database_ready`` 触发 skip。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text

from app.core.db import SessionLocal
from app.harness.approval_store import ApprovalStore
from app.harness.command_inbox import CommandInboxStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)
from app.harness.sandbox import ApplyRejectedError, PatchOverlay, ReadOnlyView
from app.harness.write_gate_bridge import execute_approved_apply
from app.models.approval import ApprovalRequestRecord
from app.models.knowledge import CommandInboxRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)

PATCH_ADD = """\
*** Begin Patch
*** Add File: notes/new.txt
+created by apply_patch
*** End Patch
"""

NEW_FILE_CONTENT = "created by apply_patch\n"


# ---------------------------------------------------------------------------
# 构造器 / 辅助
# ---------------------------------------------------------------------------


def _request(request_id: str, stream_id: str) -> ApprovalRequest:
    """构造字段完整、状态为 pending 的 H0 审批请求。"""
    return ApprovalRequest(
        request_id=request_id,
        stream_id=stream_id,
        kind="tool",
        status=ApprovalStatus.PENDING,
        asked_seq=1,
        policy_id="policy-workspace-write",
        description="multi-worker zero side effect",
    )


def _decision(
    request_id: str,
    *,
    outcome: ApprovalOutcome = ApprovalOutcome.ALLOWED_ONCE,
    decided_seq: int = 7,
) -> ApprovalDecision:
    """构造一个单次决定；默认是唯一可放行的 ``allowed-once``。"""
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=decided_seq,
        actor=Actor.HUMAN,
        reason="multi-worker test",
        decided_at=NOW,
    )


async def _seed_pending(request_id: str, stream_id: str) -> None:
    """用一个独立会话登记 pending 审批并提交（后续并发会话才能看到）。"""
    async with SessionLocal() as session:
        await ApprovalStore(session).ask(_request(request_id, stream_id))
        await session.commit()


async def _count_approvals(stream_id: str) -> int:
    async with SessionLocal() as session:
        return int(
            await session.scalar(
                select(func.count())
                .select_from(ApprovalRequestRecord)
                .where(ApprovalRequestRecord.stream_id == stream_id)
            )
            or 0
        )


def _install_write_counter(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """统计 ``Path.write_text`` 的真实调用次数（落盘次数），返回记录列表。"""
    original = Path.write_text
    writes: list[Path] = []

    def _counting(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        writes.append(self)
        return original(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", _counting)
    return writes


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


class Keys:
    """一个用例唯一的键集合与清理目标。"""

    def __init__(self) -> None:
        token = uuid.uuid4().hex
        self.request_id = f"req-{token}"
        self.stream_id = f"stream-{token}"
        self.command_id = f"cmd-{token}"
        self.session_id = f"session-{token}"


@pytest_asyncio.fixture(loop_scope="session")
async def mw_keys(database_ready: Any):
    """每个用例唯一的 id；结束时按 stream / command 删除本用例行并 commit。"""
    value = Keys()
    try:
        yield value
    finally:
        async with SessionLocal() as session:
            await session.execute(
                delete(ApprovalRequestRecord).where(
                    ApprovalRequestRecord.stream_id == value.stream_id
                )
            )
            await session.execute(
                delete(CommandInboxRecord).where(
                    CommandInboxRecord.command_id == value.command_id
                )
            )
            await session.commit()


# ---------------------------------------------------------------------------
# 1+4. 并发 decide：恰一个成功，失败方 session 不被污染
# ---------------------------------------------------------------------------


async def test_concurrent_decide_only_one_commits_loser_session_clean(
    mw_keys: Keys,
) -> None:
    """两个会话都看到 pending；A 提交后 B 决定抛 ValueError，且 B 仍可用。"""
    keys = mw_keys
    await _seed_pending(keys.request_id, keys.stream_id)

    session_a = SessionLocal()
    session_b = SessionLocal()
    try:
        store_a = ApprovalStore(session_a)
        store_b = ApprovalStore(session_b)

        # 两个 worker 都先观察到同一 pending 行（两个独立事务同时打开）。
        assert (await store_a.get(keys.request_id))["status"] == "pending"
        assert (await store_b.get(keys.request_id))["status"] == "pending"

        # A 成功决定并提交。
        decided = await store_a.decide(
            keys.request_id, _decision(keys.request_id, decided_seq=101)
        )
        await session_a.commit()
        assert decided["status"] == "decided"
        assert decided["outcome"] == "allowed-once"
        assert decided["decided_seq"] == 101

        # B 的第二次决定读到已提交的 decided → ValueError（只允许一次）。
        with pytest.raises(ValueError, match="approval already decided"):
            await store_b.decide(
                keys.request_id,
                _decision(
                    keys.request_id,
                    outcome=ApprovalOutcome.REJECTED,
                    decided_seq=102,
                ),
            )

        # 失败方 session 未被污染：仍可执行查询（无 PendingRollbackError）。
        assert await session_b.scalar(text("SELECT 1")) == 1
        # B 现在读到的是 A 已提交的决定，而不是自己失败的 REJECTED。
        assert (await ApprovalStore(session_b).get(keys.request_id))["outcome"] == (
            "allowed-once"
        )
        await session_b.rollback()
    finally:
        await session_a.close()
        await session_b.close()

    # 全库只有 1 行，且 outcome / decided_seq 是赢家的值。
    assert await _count_approvals(keys.stream_id) == 1
    async with SessionLocal() as session:
        row = await ApprovalStore(session).get(keys.request_id)
    assert row is not None
    assert row["status"] == "decided"
    assert row["outcome"] == "allowed-once"
    assert row["decided_seq"] == 101


# ---------------------------------------------------------------------------
# 1b. 并发 decide 原子性回归：真 asyncio.gather 下恰好一个赢家
# ---------------------------------------------------------------------------


async def test_concurrent_decide_atomic_single_winner(mw_keys: Keys) -> None:
    """两个独立会话真正并发 ``decide`` 同一 pending：恰好一个成功、行数 1。

    这是 2.2（条件 UPDATE 原子化）的直接回归。旧实现是「SELECT → 判断 →
    UPDATE」，gather 下常两个都成功（last-write-wins）；改成
    ``UPDATE ... WHERE status='pending'`` 后，数据库行锁 + 条件求值保证
    ``rowcount`` 只有一个为 1，另一个为 0 → ``ValueError``。
    """
    keys = mw_keys
    await _seed_pending(keys.request_id, keys.stream_id)

    async def worker(seq: int) -> tuple[str, int | None]:
        async with SessionLocal() as session:
            try:
                decided = await ApprovalStore(session).decide(
                    keys.request_id, _decision(keys.request_id, decided_seq=seq)
                )
                await session.commit()
                return ("ok", decided["decided_seq"])
            except ValueError as exc:
                await session.rollback()
                assert "already decided" in str(exc)
                return ("value-error", None)

    results = await asyncio.gather(worker(501), worker(502))
    statuses = sorted(status for status, _ in results)
    assert statuses == ["ok", "value-error"], results

    winner = next(seq for status, seq in results if status == "ok")
    assert winner in {501, 502}

    # 全库只有 1 行，且是赢家的 decided_seq；输家没有覆盖。
    assert await _count_approvals(keys.stream_id) == 1
    async with SessionLocal() as session:
        store = ApprovalStore(session)
        row = await store.get(keys.request_id)
        assert await store.is_executable(keys.request_id) is True
    assert row is not None
    assert row["status"] == "decided"
    assert row["outcome"] == "allowed-once"
    assert row["decided_seq"] == winner


# ---------------------------------------------------------------------------
# 5. 决定后 worker 重启语义：新会话仍读到可执行
# ---------------------------------------------------------------------------


async def test_decision_is_persisted_for_new_session_after_restart(
    mw_keys: Keys,
) -> None:
    """决定不是进程内 Future：全新会话（重启语义）仍看到 is_executable=True。"""
    keys = mw_keys
    await _seed_pending(keys.request_id, keys.stream_id)

    async with SessionLocal() as writer:
        await ApprovalStore(writer).decide(
            keys.request_id, _decision(keys.request_id, decided_seq=201)
        )
        await writer.commit()

    # 完整关闭写会话后，用另一个新会话读取（模拟 worker 重启）。
    async with SessionLocal() as fresh:
        store = ApprovalStore(fresh)
        assert await store.is_executable(keys.request_id) is True
        row = await store.get(keys.request_id)
    assert row is not None
    assert row["status"] == "decided"
    assert row["outcome"] == "allowed-once"
    assert row["decided_seq"] == 201


# ---------------------------------------------------------------------------
# 2a. 并发 execute（新鲜快照）：consume 原子认领 → 只落盘一次
# ---------------------------------------------------------------------------


async def test_concurrent_execute_writes_only_once(
    mw_keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两个会话同时 execute 同一 allowed-once：恰好一次落盘，另一个被拒。

    ``execute_approved_apply`` 在 ``ApplyGate`` 之前调用 ``consume``：两个
    worker 都通过 ``is_executable``（该语义不因消费而变 False），但只有拿到
    ``consumed_at IS NULL`` 条件更新的那个获得执行权，另一个抛
    ``ApplyRejectedError: approval already consumed`` 且零写入。
    """
    keys = mw_keys
    await _seed_pending(keys.request_id, keys.stream_id)
    async with SessionLocal() as writer:
        await ApprovalStore(writer).decide(
            keys.request_id, _decision(keys.request_id, decided_seq=301)
        )
        await writer.commit()

    root = _workspace(tmp_path)
    writes = _install_write_counter(monkeypatch)

    async def worker(name: str) -> tuple[str, str]:
        async with SessionLocal() as session:
            overlay = PatchOverlay(base=ReadOnlyView(root))
            overlay.apply_patch(PATCH_ADD)
            try:
                written = await execute_approved_apply(
                    ApprovalStore(session),
                    _decision(keys.request_id, decided_seq=301),
                    overlay=overlay,
                    workspace_root=root,
                    consumed_by=name,
                )
                await session.commit()
                assert written == ["notes/new.txt"]
                return (name, "applied")
            except ApplyRejectedError as exc:
                await session.rollback()
                assert "already consumed" in str(exc)
                return (name, "consumed")

    results = await asyncio.gather(worker("worker-a"), worker("worker-b"))
    by_status = {status: name for name, status in results}
    assert sorted(status for _, status in results) == ["applied", "consumed"]
    winner = by_status["applied"]

    # exactly-once：物理写入恰好一次，最终内容正确。
    assert len(writes) == 1
    assert (root / "notes" / "new.txt").read_text(encoding="utf-8") == NEW_FILE_CONTENT

    # 持久消费戳：consumed_at 已落库，consumed_by 是赢家；输家看不到第二行。
    async with SessionLocal() as session:
        record = await session.scalar(
            select(ApprovalRequestRecord).where(
                ApprovalRequestRecord.request_id == keys.request_id
            )
        )
        assert await ApprovalStore(session).is_executable_once(keys.request_id) is False
    assert record is not None
    assert record.consumed_at is not None
    assert record.consumed_by == winner
    assert await _count_approvals(keys.stream_id) == 1


# ---------------------------------------------------------------------------
# 2b. 陈旧快照 worker：看不到已提交决定时 fail-closed、零额外写入（通过）
# ---------------------------------------------------------------------------


async def test_stale_snapshot_worker_rejected_with_zero_extra_write(
    mw_keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二个 worker 若持有 pending 的旧快照，则 execute 被拒且一字节不写。

    用 REPEATABLE READ 让 B 的快照固定在 ``pending``：这是“worker 在决定提交
    前已开始事务、之后才尝试落盘”的陈旧视图模型；它证明 fail-closed 对陈旧
    视图成立——B 抛 ``ApplyRejectedError`` 时零额外写入，且 B 的 session 可用。
    """
    keys = mw_keys
    await _seed_pending(keys.request_id, keys.stream_id)
    root = _workspace(tmp_path)
    writes = _install_write_counter(monkeypatch)

    session_b = SessionLocal()
    try:
        # B 在 decide 之前建立 RR 快照并读到 pending。
        await session_b.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        assert await ApprovalStore(session_b).is_executable(keys.request_id) is False

        # 另一会话提交 allowed-once 决定。
        async with SessionLocal() as writer:
            await ApprovalStore(writer).decide(
                keys.request_id, _decision(keys.request_id, decided_seq=401)
            )
            await writer.commit()

        # 新鲜会话 A 正常执行并写一次。
        async with SessionLocal() as fresh:
            overlay = PatchOverlay(base=ReadOnlyView(root))
            overlay.apply_patch(PATCH_ADD)
            written = await execute_approved_apply(
                ApprovalStore(fresh),
                _decision(keys.request_id, decided_seq=401),
                overlay=overlay,
                workspace_root=root,
            )
            await fresh.commit()
        assert written == ["notes/new.txt"]
        assert len(writes) == 1

        # 陈旧快照的 B 执行：在 is_executable 处 fail-closed，零额外写入。
        overlay_b = PatchOverlay()
        overlay_b.write("notes/new.txt", "should not be written\n")
        with pytest.raises(ApplyRejectedError, match="not executable"):
            await execute_approved_apply(
                ApprovalStore(session_b),
                _decision(keys.request_id, decided_seq=401),
                overlay=overlay_b,
                workspace_root=root,
            )
        assert len(writes) == 1  # 第二次没有 touch 文件
        assert await session_b.scalar(text("SELECT 1")) == 1
        await session_b.rollback()
    finally:
        await session_b.close()

    # 最终内容仍是 A 写下的内容，未被 B 覆盖。
    assert (root / "notes" / "new.txt").read_text(encoding="utf-8") == NEW_FILE_CONTENT


# ---------------------------------------------------------------------------
# 3. 并发 command submit：唯一约束 -> 只有 1 行，两次同一 status
# ---------------------------------------------------------------------------


async def test_concurrent_command_submit_single_row_same_status(mw_keys: Keys) -> None:
    """两个会话同时 submit 同 command_id：只有 1 行，两次都返回同一 status。"""
    keys = mw_keys

    async def worker() -> str:
        async with SessionLocal() as session:
            status = await CommandInboxStore(session).submit(
                keys.command_id, keys.session_id, kind="approval.decide"
            )
            await session.commit()
            return status

    first, second = await asyncio.gather(worker(), worker())
    assert first == "pending"
    assert second == "pending"

    async with SessionLocal() as session:
        count = int(
            await session.scalar(
                select(func.count())
                .select_from(CommandInboxRecord)
                .where(CommandInboxRecord.command_id == keys.command_id)
            )
            or 0
        )
        row = await CommandInboxStore(session).get(keys.command_id)
    assert count == 1
    assert row is not None
    assert row["command_id"] == keys.command_id
    assert row["status"] == "pending"

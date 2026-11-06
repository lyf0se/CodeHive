"""持久审批存储（H3 第二刀：``approval_requests`` + ``ApprovalStore``）。

本模块只把 H0 ``ApprovalRequest`` / ``ApprovalDecision`` 落到 ``approval_requests``
表，并提供查询、一次性决定与超时失效。不接 FastAPI、不实现进程内 Future、不改
ToolPipeline，也不改变任何业务写入路径。

**fail-closed 是唯一语义**：只有 ``status="decided"`` 且
``outcome="allowed-once"`` 的请求才是可执行的；``pending`` / ``rejected`` /
``cancelled`` / ``unavailable`` / 不存在的 request 一律不可执行。超时（``expire``
与 ``expire_overdue``）写的是 ``unavailable``，**不是允许**。

**exactly-once（allowed-once 消费）**：``decide`` 用条件 UPDATE 保证并发只会
有一次成功；``consume`` 用条件 UPDATE 原子认领执行权（``consumed_at IS NULL``
→ 置戳），置戳后 :meth:`is_executable_once` 不再为 True。展示 / 前端用的
:meth:`is_executable` 只看「decided + allowed-once」的语义（不因消费而变 False），
执行路径必须用 :meth:`is_executable_once`。

事务约定：所有方法都不 commit，事务边界由调用方控制。``SessionLocal`` 关闭了
autoflush，因此写方法在内部显式 ``flush``（不提交），保证同一 session 内的后续
读取能看到刚写入的状态。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)
from app.models.approval import ApprovalRequestRecord

PENDING = ApprovalStatus.PENDING.value
DECIDED = ApprovalStatus.DECIDED.value
ALLOWED_ONCE = ApprovalOutcome.ALLOWED_ONCE.value
UNAVAILABLE = ApprovalOutcome.UNAVAILABLE.value


class ApprovalStore:
    """``approval_requests`` 的异步读写门面。

    构造时注入 ``AsyncSession``；不持有引擎、不管理生命周期。所有公开方法
    均为 async，且不 commit。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session

    # ------------------------------------------------------------------- ask

    async def ask(
        self,
        request: ApprovalRequest,
        *,
        stream_id: str | None = None,
        asked_seq: int = 0,
        expires_at: datetime | None = None,
    ) -> dict[str, Any]:
        """幂等地登记一次审批请求，返回该请求的持久化视图。

        - 同一 ``request_id`` 已存在时直接返回既有行，**不覆盖已 decided 的状态**
          与既有 ``payload`` / ``asked_seq`` / ``expires_at``；重投递是幂等读。
        - 不存在时插入 ``status="pending"`` 行（即使传入的合同带 decided 状态，
          也以 pending 落库，见 ``ApprovalRequest`` 的一次性决定约束）。
        - ``stream_id`` / ``asked_seq`` / ``expires_at`` 为显式覆盖：``stream_id``
          非 None 时覆盖合同值；``asked_seq <= 0`` 时退回 ``request.asked_seq``
          （合同保证其 >= 1）；``expires_at`` 非 None 时覆盖合同值。
        - 并发插入撞唯一约束时，``IntegrityError`` 被捕获并回读既有行；保存点
          回滚不破坏调用方外层事务。
        """
        record = await self._record(request.request_id)
        if record is not None:
            return _to_dict(record)

        effective_stream = request.stream_id if stream_id is None else stream_id
        effective_seq = asked_seq if asked_seq > 0 else request.asked_seq
        effective_expires = expires_at if expires_at is not None else request.expires_at
        record = ApprovalRequestRecord(
            request_id=request.request_id,
            stream_id=effective_stream,
            kind=request.kind,
            status=PENDING,
            outcome=None,
            payload={"description": request.description},
            policy_id=request.policy_id,
            asked_seq=effective_seq,
            decided_seq=None,
            expires_at=_ensure_aware(effective_expires),
        )
        try:
            async with self._session.begin_nested():
                self._session.add(record)
                await self._session.flush()
        except IntegrityError:
            existing = await self._record(request.request_id)
            if existing is None:  # pragma: no cover - 非 request_id 冲突才会走到
                raise
            return _to_dict(existing)
        return _to_dict(record)

    # ------------------------------------------------------------------- read

    async def get(self, request_id: str) -> dict[str, Any] | None:
        """按 ``request_id`` 返回审批视图；不存在返回 None（不默认放行）。"""
        record = await self._record(request_id, refresh=True)
        return None if record is None else _to_dict(record)

    async def list_pending(
        self, stream_id: str, *, limit: int = 50
    ) -> list[dict[str, Any]]:
        """返回该 stream 的 pending 请求，按 ``created_at`` 升序。

        已 decided（含 ``unavailable``）的请求不会出现在结果里。
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = (
            await self._session.scalars(
                select(ApprovalRequestRecord)
                .where(
                    ApprovalRequestRecord.stream_id == stream_id,
                    ApprovalRequestRecord.status == PENDING,
                )
                .order_by(
                    ApprovalRequestRecord.created_at, ApprovalRequestRecord.id
                )
                .limit(limit)
            )
        ).all()
        return [_to_dict(row) for row in rows]

    # ---------------------------------------------------------------- decide

    async def decide(
        self,
        request_id: str,
        decision: ApprovalDecision,
        *,
        decided_seq: int | None = None,
    ) -> dict[str, Any]:
        """原子地写入一次且仅一次决定；重复决定抛 ``ValueError``，未知 id 抛 ``KeyError``。

        写入是条件 UPDATE（``WHERE request_id=:rid AND status='pending'``）：
        并发的多个 worker 只有一个能 ``rowcount == 1``，其余拿到 ``rowcount == 0``
        并回读判定——行不存在抛 ``KeyError``，已 decided 抛
        ``ValueError("approval already decided")``。这关闭了旧「SELECT → 判断
        → UPDATE」读-判-写模式的竞态（last-write-wins）。

        ``decided_seq`` 显式参数优先，否则取 ``decision.decided_seq``。写入后
        ``status="decided"``、``outcome=decision.outcome.value``。本方法不判断
        outcome 是否放行；放行判断一律走 :meth:`is_executable` /
        :meth:`is_executable_once`。
        """
        # 先做存在性与 request_id 一致性校验（保持既有异常语义：未知 id 先
        # 抛 KeyError，其次才是一致性 / 一次性约束）。真正的一次性由下面的
        # 条件 UPDATE 在数据库层保证，这里的预读不承担并发正确性。
        record = await self._record(request_id, refresh=True)
        if record is None:
            raise KeyError(f"unknown approval request_id: {request_id!r}")
        if decision.request_id != request_id:
            raise ValueError(
                f"decision request_id mismatch: expected {request_id!r}, "
                f"got {decision.request_id!r}"
            )

        effective_seq = (
            decision.decided_seq if decided_seq is None else decided_seq
        )
        result = await self._session.execute(
            update(ApprovalRequestRecord)
            .where(
                ApprovalRequestRecord.request_id == request_id,
                ApprovalRequestRecord.status == PENDING,
            )
            .values(
                status=DECIDED,
                outcome=decision.outcome.value,
                decided_seq=effective_seq,
                updated_at=func.now(),
            )
            # 不做 identity-map 同步：下面用 populate_existing 强制回读最新行，
            # 避免依赖 synchronize_session 的方言差异。
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            decided = await self._record(request_id, refresh=True)
            await self._session.flush()
            if decided is None:  # pragma: no cover - 行刚更新成功不会消失
                raise KeyError(f"unknown approval request_id: {request_id!r}")
            return _to_dict(decided)

        # rowcount == 0：该请求已 decided（被并发赢家抢先）或不存在。
        current = await self._record(request_id, refresh=True)
        if current is None:
            raise KeyError(f"unknown approval request_id: {request_id!r}")
        raise ValueError("approval already decided")

    async def consume(
        self, request_id: str, *, consumed_by: str | None = None
    ) -> bool:
        """原子认领 ``allowed-once`` 的执行权；True=本 worker 获得执行权。

        条件 UPDATE：``WHERE request_id=:rid AND status='decided' AND
        outcome='allowed-once' AND consumed_at IS NULL``。并发的多个 worker
        只有一个 ``rowcount == 1``；其余返回 False（已被消费或不允许执行），
        从而保证同一审批的落盘副作用恰好发生一次。``consumed_by`` 只作审计，
        不参与判定。本方法不 commit。
        """
        result = await self._session.execute(
            update(ApprovalRequestRecord)
            .where(
                ApprovalRequestRecord.request_id == request_id,
                ApprovalRequestRecord.status == DECIDED,
                ApprovalRequestRecord.outcome == ALLOWED_ONCE,
                ApprovalRequestRecord.consumed_at.is_(None),
            )
            .values(
                consumed_at=func.now(),
                consumed_by=consumed_by,
                updated_at=func.now(),
            )
            .execution_options(synchronize_session=False)
        )
        await self._session.flush()
        return result.rowcount == 1

    async def expire(
        self, request_id: str, *, decided_seq: int | None = None
    ) -> dict[str, Any]:
        """把 pending 请求置为 ``decided`` + ``outcome="unavailable"``。

        超时**不是允许**。已 decided 的请求原样返回，绝不改写既有决定。
        """
        record = await self._record(request_id, refresh=True)
        if record is None:
            raise KeyError(f"unknown approval request_id: {request_id!r}")
        if record.status == DECIDED:
            return _to_dict(record)

        record.status = DECIDED
        record.outcome = UNAVAILABLE
        if decided_seq is not None:
            record.decided_seq = decided_seq
        await self._session.flush()
        return _to_dict(record)

    async def is_executable(self, request_id: str) -> bool:
        """仅 ``decided`` + ``allowed-once`` 返回 True；其它一律 False。

        不存在、pending、rejected、cancelled、unavailable 全部 fail-closed。

        **本方法不检查是否已被消费**：它回答的是「该审批在语义上是否为一次
        有效放行」，供展示 / 前端 / 既有调用复用（``docs/52`` 与既有测试依赖
        该语义）。判断「此刻还能不能真正执行」必须用 :meth:`is_executable_once`。
        """
        record = await self._record(request_id, refresh=True)
        return (
            record is not None
            and record.status == DECIDED
            and record.outcome == ALLOWED_ONCE
        )

    async def is_executable_once(self, request_id: str) -> bool:
        """``decided`` + ``allowed-once`` + **尚未被消费** 才返回 True。

        这是执行路径的唯一判据：消费戳（``consumed_at``）一旦落库，同一审批
        不再对其他 worker 可执行（exactly-once）。
        """
        record = await self._record(request_id, refresh=True)
        return (
            record is not None
            and record.status == DECIDED
            and record.outcome == ALLOWED_ONCE
            and record.consumed_at is None
        )

    # ---------------------------------------------------------------- expire

    async def expire_overdue(
        self, *, now: datetime | None = None, limit: int = 100
    ) -> int:
        """把 ``expires_at < now`` 的 pending 批量置为 unavailable，返回处理条数。

        只处理 pending；已 decided（含 rejected / allowed-once）永不改写。未过期
        或无 ``expires_at`` 的 pending 保持 pending。``now`` 缺省为当前 UTC 时间。
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        effective_now = _ensure_aware(now) if now is not None else datetime.now(UTC)
        rows = (
            await self._session.scalars(
                select(ApprovalRequestRecord)
                .where(
                    ApprovalRequestRecord.status == PENDING,
                    ApprovalRequestRecord.expires_at.is_not(None),
                    ApprovalRequestRecord.expires_at < effective_now,
                )
                .order_by(
                    ApprovalRequestRecord.expires_at, ApprovalRequestRecord.id
                )
                .limit(limit)
            )
        ).all()
        for record in rows:
            record.status = DECIDED
            record.outcome = UNAVAILABLE
            record.decided_seq = None
        if rows:
            await self._session.flush()
        return len(rows)

    # ---------------------------------------------------------------- helper

    async def _record(
        self, request_id: str, *, refresh: bool = False
    ) -> ApprovalRequestRecord | None:
        """按 ``request_id`` 取一行。

        ``refresh=True`` 时用 ``populate_existing`` 强制以数据库当前值覆盖
        identity map 里的旧对象：``decide`` / ``consume`` 用 Core 条件 UPDATE
        且不做 session 同步，回读必须绕过缓存，否则会读到过期状态。
        """
        statement = (
            select(ApprovalRequestRecord)
            .where(ApprovalRequestRecord.request_id == request_id)
            .limit(1)
        )
        if refresh:
            statement = statement.execution_options(populate_existing=True)
        return await self._session.scalar(statement)


def _to_dict(record: ApprovalRequestRecord) -> dict[str, Any]:
    """把持久行转成稳定视图；不含 ORM 主键 / 时间戳等内部字段。"""
    return {
        "request_id": record.request_id,
        "stream_id": record.stream_id,
        "kind": record.kind,
        "status": record.status,
        "outcome": record.outcome,
        "asked_seq": record.asked_seq,
        "decided_seq": record.decided_seq,
        "expires_at": _ensure_aware(record.expires_at)
        if record.expires_at is not None
        else None,
        "payload": record.payload,
    }


def _ensure_aware(value: datetime | None) -> datetime | None:
    """把 naive 时间按 UTC 补齐（asyncpg 返回 timestamptz 时已是 aware）。"""
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)

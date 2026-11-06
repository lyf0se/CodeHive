"""Evidence Ledger 的持久化适配层（H2 repository 切片）。

本模块只做两件事：把 H0 ``LedgerEvent`` 落到 ``ledger_events``，把投影快照
落到 ``projection_snapshots``（并支持删除后从事件全量重放重建）。不接
FastAPI、不写 SSE、不实现 CommandInbox / follow / page HTTP，也不改变任何
业务写入路径。

事务约定：所有方法都不 commit，事务边界由调用方控制。为了让同一 session
内的后续查询能看见刚写入的行（``SessionLocal`` 关闭了 autoflush），写方法
在内部显式 ``flush``（不提交）。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import LedgerEvent
from app.harness.ledger import LedgerSequenceError, ProjectionRegistry
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord


class LedgerStore:
    """``ledger_events`` / ``projection_snapshots`` 的异步读写门面。

    构造时注入 ``AsyncSession``；不持有引擎、不管理生命周期。所有公开方法
    均为 async，且不 commit（见模块 docstring）。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session

    # ---------------------------------------------------------------- events

    async def append(self, event: LedgerEvent) -> LedgerEvent:
        """追加一条事件并返回持久化后的合同对象。

        写入前校验：``event_id`` 全局唯一、同 stream 内 ``seq`` 必须为当前
        最大 seq + 1。两项校验失败都抛 ``LedgerSequenceError``；若并发写入
        在 flush 时撞上数据库唯一约束，同样翻译成 ``LedgerSequenceError``
        （嵌套事务回滚到保存点，不破坏调用方外层事务）。
        """
        if await self._event_id_exists(event.event_id):
            raise LedgerSequenceError(f"duplicate event_id: {event.event_id}")

        expected_seq = await self.latest_seq(event.stream_id) + 1
        if event.seq != expected_seq:
            raise LedgerSequenceError(
                f"seq gap for {event.stream_id}: expected {expected_seq}, got {event.seq}"
            )

        record = LedgerEventRecord(
            event_id=event.event_id,
            stream_id=event.stream_id,
            stream_kind=event.stream_kind.value,
            seq=event.seq,
            type=event.type,
            actor=event.actor.value,
            workspace_id=event.workspace_id,
            snapshot_id=event.snapshot_id,
            policy_id=event.policy_id,
            causation_id=event.causation_id,
            correlation_id=event.correlation_id,
            model_visible=event.model_visible,
            payload=event.payload,
            created_at=_ensure_aware(event.created_at),
        )
        try:
            async with self._session.begin_nested():
                self._session.add(record)
                await self._session.flush()
        except IntegrityError as exc:
            raise LedgerSequenceError(
                f"ledger append conflicted with database constraints: {event.event_id}"
            ) from exc
        return _to_event(record)

    async def page(
        self, stream_id: str, after_seq: int = 0, limit: int = 50
    ) -> list[LedgerEvent]:
        """返回 ``seq > after_seq`` 的第一页事件，按 seq 升序。"""
        if after_seq < 0 or limit < 1:
            raise ValueError("after_seq must be non-negative and limit must be positive")
        rows = (
            await self._session.scalars(
                select(LedgerEventRecord)
                .where(
                    LedgerEventRecord.stream_id == stream_id,
                    LedgerEventRecord.seq > after_seq,
                )
                .order_by(LedgerEventRecord.seq)
                .limit(limit)
            )
        ).all()
        return [_to_event(row) for row in rows]

    async def latest_seq(self, stream_id: str) -> int:
        """返回该 stream 当前最大 seq；没有事件时返回 0。"""
        value = await self._session.scalar(
            select(func.max(LedgerEventRecord.seq)).where(
                LedgerEventRecord.stream_id == stream_id
            )
        )
        return int(value or 0)

    async def event_count(self, stream_id: str) -> int:
        """返回该 stream 的事件总条数；没有事件时返回 0（只读，供 header 使用）。"""
        value = await self._session.scalar(
            select(func.count())
            .select_from(LedgerEventRecord)
            .where(LedgerEventRecord.stream_id == stream_id)
        )
        return int(value or 0)

    async def window(self, stream_id: str) -> list[LedgerEvent]:
        """返回该 stream 的全量事件，按 seq 升序（用于投影全量重放）。"""
        rows = (
            await self._session.scalars(
                select(LedgerEventRecord)
                .where(LedgerEventRecord.stream_id == stream_id)
                .order_by(LedgerEventRecord.seq)
            )
        ).all()
        return [_to_event(row) for row in rows]

    # ------------------------------------------------------------ projections

    async def put_projection(
        self,
        stream_id: str,
        target: str,
        *,
        last_seq: int,
        snapshot: dict[str, Any],
        schema_version: int = 1,
    ) -> None:
        """按 ``(stream_id, target)`` upsert 一份投影快照。

        已存在则更新 ``last_seq`` / ``snapshot`` / ``schema_version``。并发写
        同一 projection 需由调用方序列化，本方法不做重试。
        """
        record = await self._projection_record(stream_id, target)
        if record is None:
            self._session.add(
                ProjectionSnapshotRecord(
                    stream_id=stream_id,
                    target=target,
                    last_seq=last_seq,
                    schema_version=schema_version,
                    snapshot=snapshot,
                )
            )
        else:
            record.last_seq = last_seq
            record.schema_version = schema_version
            record.snapshot = snapshot
        await self._session.flush()

    async def get_projection(self, stream_id: str, target: str) -> dict[str, Any] | None:
        """返回 ``{"last_seq", "schema_version", "snapshot"}``；不存在返回 None。"""
        record = await self._projection_record(stream_id, target)
        if record is None:
            return None
        return {
            "last_seq": record.last_seq,
            "schema_version": record.schema_version,
            "snapshot": record.snapshot,
        }

    async def generation(self, stream_id: str) -> int:
        """返回该 stream 的「投影代次」（只读，供 follow/page 的 generation 使用）。

        语义：若 ``projection_snapshots`` 有该 stream 的 ``chat`` 行，则用其
        ``schema_version`` 作为代次（投影链路升级 = 窗口内容被重新物化，客户端应
        整窗替换）；否则返回 ``1``。只读查询，不写任何行。
        """
        record = await self._projection_record(stream_id, "chat")
        if record is None:
            return 1
        return int(record.schema_version)

    async def delete_projection(self, stream_id: str, target: str) -> None:
        """删除该 projection 的唯一快照行；不存在时是空操作。"""
        await self._session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == stream_id,
                ProjectionSnapshotRecord.target == target,
            )
        )

    async def rebuild_projection(
        self, stream_id: str, target: str, registry: ProjectionRegistry
    ) -> dict[str, Any]:
        """删除后从事件全量重放重建该 projection，返回新快照 dict。

        这是 docs/25 §9.3「删除任一 projection 行后重放必须得到相同状态」的
        落地。顺序说明：先 ``registry.replay`` 再删旧行——未知 target 或重放
        异常会直接抛出，旧快照不被破坏；重放成功后才写新快照。
        """
        events = await self.window(stream_id)
        snapshot = registry.replay(target, events)
        last_seq = events[-1].seq if events else 0
        await self.delete_projection(stream_id, target)
        await self.put_projection(
            stream_id, target, last_seq=last_seq, snapshot=snapshot
        )
        return snapshot

    async def verify_projection_consistency(
        self, stream_id: str, target: str, registry: ProjectionRegistry
    ) -> bool:
        """重放结果与已存快照 / ``last_seq`` 一致时返回 True。

        比对时把两侧都规范化为 JSON 文本（键排序），以便吸收 JSON 往返带来
        的无害差异（例如 tuple → list）。
        """
        stored = await self.get_projection(stream_id, target)
        if stored is None:
            return False
        events = await self.window(stream_id)
        replayed = registry.replay(target, events)
        head_seq = events[-1].seq if events else 0
        if stored["last_seq"] != head_seq:
            return False
        return _json_normalized(stored["snapshot"]) == _json_normalized(replayed)

    async def append_projection(
        self,
        stream_id: str,
        target: str,
        registry: ProjectionRegistry,
        *,
        events: list[LedgerEvent] | None = None,
    ) -> dict[str, Any]:
        """增量维护一份投影快照，只对「新增事件」应用 fold。

        这是 docs/25 §9.3「重建结果与实时增量必须一致」的增量侧落地：

        - **无既有快照（冷启动）**：从 ``window`` 全量重放后写回，``mode="full"``；
        - **有既有快照**：取 ``last_seq`` 之后的新事件（``page(after_seq=last_seq)``，
          多页续拉避免默认 50 条上限截断），逐条 fold 到既有 ``state`` 上，
          ``mode="incremental"``；没有新事件时幂等返回且不重写快照。

        ``events`` 允许调用方直接传入候选新事件（例如刚从 ``append`` 拿到的批次）
        以免二次查询；此时只取 ``seq > last_seq`` 的部分，仍按 seq 升序折叠。冷启动
        分支里传入的 ``events`` 视为完整窗口来源。

        返回 ``{"last_seq", "mode", "applied"}``：``applied`` 是本次实际应用 fold
        的事件条数。
        """
        stored = await self.get_projection(stream_id, target)

        if stored is None:
            source = list(events) if events is not None else await self.window(stream_id)
            snapshot = registry.replay(target, source)
            last_seq = max((event.seq for event in source), default=0)
            await self.put_projection(
                stream_id, target, last_seq=last_seq, snapshot=snapshot
            )
            return {"last_seq": last_seq, "mode": "full", "applied": len(source)}

        last_seq = int(stored["last_seq"])
        if events is not None:
            pending = sorted(
                (event for event in events if event.seq > last_seq),
                key=lambda item: item.seq,
            )
        else:
            pending: list[LedgerEvent] = []
            cursor = last_seq
            while True:
                batch = await self.page(stream_id, after_seq=cursor, limit=500)
                if not batch:
                    break
                pending.extend(batch)
                cursor = batch[-1].seq
                if len(batch) < 500:
                    break

        if not pending:
            return {"last_seq": last_seq, "mode": "incremental", "applied": 0}

        folds = getattr(registry, "_folds", {})
        if target not in folds:
            raise KeyError(f"unknown projection target: {target}")
        fold = folds[target]

        state = dict(stored["snapshot"] or {})
        for event in pending:
            state = fold(state, event)
        new_last_seq = pending[-1].seq
        await self.put_projection(
            stream_id,
            target,
            last_seq=new_last_seq,
            snapshot=state,
            schema_version=int(stored["schema_version"]),
        )
        return {
            "last_seq": new_last_seq,
            "mode": "incremental",
            "applied": len(pending),
        }

    async def assert_incremental_equals_full(
        self, stream_id: str, target: str, registry: ProjectionRegistry
    ) -> bool:
        """增量维护的快照与 ``window`` 全量重放是否逐字段一致。

        比对两侧 JSON 规范化文本（键排序，吸收 JSON 往返的类型漂移），并要求
        ``last_seq`` 等于窗口 head seq；快照缺失直接返回 ``False``。
        """
        stored = await self.get_projection(stream_id, target)
        if stored is None:
            return False
        events = await self.window(stream_id)
        replayed = registry.replay(target, events)
        head_seq = events[-1].seq if events else 0
        if int(stored["last_seq"]) != head_seq:
            return False
        return _json_normalized(stored["snapshot"]) == _json_normalized(replayed)

    # ---------------------------------------------------------------- helpers

    async def _event_id_exists(self, event_id: str) -> bool:
        found = await self._session.scalar(
            select(LedgerEventRecord.id)
            .where(LedgerEventRecord.event_id == event_id)
            .limit(1)
        )
        return found is not None

    async def _projection_record(
        self, stream_id: str, target: str
    ) -> ProjectionSnapshotRecord | None:
        return await self._session.scalar(
            select(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == stream_id,
                ProjectionSnapshotRecord.target == target,
            )
        )


def _to_event(record: LedgerEventRecord) -> LedgerEvent:
    """把持久行还原成 H0 ``LedgerEvent``（``created_at`` 取记录值）。

    行上的 ``schema_version`` 是持久化兼容字段，H0 合同没有该字段，故不进入
    重建结果。
    """
    return LedgerEvent.model_validate(
        {
            "event_id": record.event_id,
            "stream_id": record.stream_id,
            "stream_kind": record.stream_kind,
            "seq": record.seq,
            "type": record.type,
            "actor": record.actor,
            "workspace_id": record.workspace_id,
            "snapshot_id": record.snapshot_id,
            "policy_id": record.policy_id,
            "model_visible": record.model_visible,
            "payload": record.payload,
            "causation_id": record.causation_id,
            "correlation_id": record.correlation_id,
            "created_at": _ensure_aware(record.created_at),
        }
    )


def _ensure_aware(value: datetime) -> datetime:
    """asyncpg 返回 tz-aware；naive 值（旧数据 / 非 PG 方言）按 UTC 补齐。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _json_normalized(value: Any) -> str:
    """把 JSON 兼容值规范化为可比较文本，吸收 JSON 往返的类型漂移。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)

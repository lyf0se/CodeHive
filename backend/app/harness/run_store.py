"""Harness v2 H4 第四刀 · RunStore —— engine 结算落库（持久化半边）。

本模块把 :class:`app.harness.run_engine.RunEngineCore` 的
:class:`app.harness.run_engine.RunSettlement` 落到持久存储：冻结图写入
``run_specs``、节点实例写入 ``run_nodes``、journal 翻译成的 RUN ledger
事件写入 ``ledger_events`` 并更新 ``trajectory`` 投影。

边界（docs/48 口径）：

- 事务约定与 :class:`app.harness.ledger_store.LedgerStore` 一致：所有方法都
  **不 commit**，事务边界由调用方控制；写方法在内部显式 ``flush``（不提交），
  便于同一 session 内的后续查询看到刚写入的行（``SessionLocal`` 关闭了 autoflush）。
- :func:`persist_settlement` 是「freeze → upsert_nodes → append ledger events」
  的组合函数；**不修改 ``run_engine.py``**——``to_ledger_events`` 是
  ``RunEngineCore`` 的只读实例方法，组合函数与 :meth:`RunStore.record_run_ledger`
  都通过注入 engine 实例复用它，避免在 run_store 里重复实现 journal 翻译语义。
- 本刀不做跨进程恢复（真 resume 需要 engine 与 store 联动，engine 内 resume
  语义见 docs/38/docs/41）；也不接 FastAPI / SSE / orchestrator。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import LedgerEvent, NodeResult, RunSpec
from app.harness.graph_compiler import spec_hash
from app.harness.ledger import LedgerSequenceError, ProjectionRegistry
from app.harness.ledger_store import LedgerStore
from app.harness.projections import TRAJECTORY_TARGET, register_default_projections
from app.harness.run_engine import RunEngineCore, RunSettlement
from app.models.runs import RunNodeRecord, RunSpecRecord

#: run stream 与 spec 冲突类消息的前缀，供调用方与测试按前缀分类。
SPEC_CONFLICT_MESSAGE = "spec frozen conflict"


class RunStore:
    """``run_specs`` / ``run_nodes`` 的异步读写门面（不 commit，内部 flush）。

    构造时注入 ``AsyncSession``；不持有 engine、不管理生命周期。与
    :class:`~app.harness.ledger_store.LedgerStore` 的分工：本类只管
    spec 冻结行与节点实例行；RUN ledger 事件一律经传入的
    :class:`~app.harness.ledger_store.LedgerStore` 写入 ``ledger_events``
    （含 seq 连续性与 ``trajectory`` 投影更新）。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session

    # ------------------------------------------------------------------ spec

    async def freeze_spec(
        self,
        spec: RunSpec,
        *,
        run_id: str,
        spec_id: str,
        preset: str | None = None,
        snapshot_id: str | None = None,
        policy_id: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        """向 ``run_specs`` 冻结一行并返回该行 dict（幂等）。

        - ``frozen_spec`` 存 ``spec.model_dump(mode="json")``；``content_hash``
          缺省取 :func:`app.harness.graph_compiler.spec_hash` 对传入 spec 的复算值；
        - ``preset`` 缺省取 ``spec.preset.value``；``snapshot_id`` 缺省取
          ``spec.snapshot_id``；``policy_id`` 缺省为 ``None``
          （ ``RunSpec`` 契约没有 policy 字段，由调用方显式提供）；
        - ``workspace_id`` / ``session_id`` 列是 ``Uuid``：``RunSpec`` 里的
          Identifier 是字符串，落库前尝试解析为 UUID，解析失败存 ``None``
          （本刀不收窄 ``RunSpec`` 合同，也不放宽模型列类型）。
        - **幂等语义**：同 ``spec_id`` 再次冻结且 ``content_hash`` 一致 → 返回
          既有行（含并发写入撞数据库唯一约束后重查的路径）；``content_hash``
          不一致 → 抛 ``ValueError("spec frozen conflict")``，防御运行中途
          「换图不改 id」。
        """
        frozen = spec.model_dump(mode="json")
        hash_value = content_hash or spec_hash(spec)

        existing = await self._spec_record(spec_id)
        if existing is not None:
            return self._confirm_frozen(existing, hash_value)

        record = RunSpecRecord(
            spec_id=spec_id,
            run_id=run_id,
            preset=preset if preset is not None else str(spec.preset.value),
            workspace_id=_uuid_or_none(spec.workspace_id),
            session_id=_uuid_or_none(spec.session_id),
            snapshot_id=snapshot_id if snapshot_id is not None else spec.snapshot_id,
            policy_id=policy_id,
            frozen_spec=frozen,
            content_hash=hash_value,
            frozen_at=datetime.now(UTC),
        )
        self._session.add(record)
        try:
            async with self._session.begin_nested():
                await self._session.flush()
        except IntegrityError:
            # 并发写同一 spec_id 撞唯一约束：重查既有行，按幂等/冲突语义裁决。
            existing = await self._spec_record(spec_id)
            if existing is None:
                raise
            return self._confirm_frozen(existing, hash_value)
        return self._spec_to_dict(record)

    async def get_spec(self, spec_id: str) -> dict[str, Any] | None:
        """按 ``spec_id`` 读回冻结行 dict；不存在返回 ``None``。"""
        record = await self._spec_record(spec_id)
        if record is None:
            return None
        return self._spec_to_dict(record)

    # ------------------------------------------------------------------ nodes

    async def upsert_nodes(
        self,
        run_id: str,
        spec_id: str | None,
        results: Iterable[NodeResult],
    ) -> None:
        """按 ``(run_id, node_id, instance_id)`` upsert ``run_nodes`` 行。

        - ``status`` 存 ``NodeResult.status.value``；``usage`` 存
          ``NodeResult.usage``；``result_artifact_id`` 置 ``None`` 占位（本刀
          不做 artifact 落库，节点产物属 artifacts 表切片）；``error`` 取
          ``NodeResult.error`` 的 ``message``（message 缺失但 error 存在时，
          兜底存 error dict 的 JSON 文本，截断 2000；error 为 ``None`` 存 ``None``）;
        - ``budget`` 存空 dict 占位：``NodeResult`` 合同不携带节点预算字段，
          预算口径属于 spec/复算层切片；
        - **幂等 upsert 语义**：同一 ``(run_id, node_id, instance_id)`` 重复
          写入只有一行，**以最后一次写入为准**（不比较状态「高低」、不叠加
          attempts——attempts 由 instance_id 编号承载）；同批 results 里同一
          实例出现多次同样以后者为准；
        - 不同 ``instance_id``（bounded loop 的多实例）各自成行、互不覆盖。
        - 并发写同一实例会撞数据库唯一约束：本方法不做重试，需由调用方
          序列化（与 :meth:`app.harness.ledger_store.LedgerStore.put_projection`
          同一口径）。
        """
        deduped: dict[tuple[str, str], NodeResult] = {}
        for result in results:
            deduped[(result.node_id, result.instance_id)] = result

        for (node_id, instance_id), result in deduped.items():
            record = await self._session.scalar(
                select(RunNodeRecord).where(
                    RunNodeRecord.run_id == run_id,
                    RunNodeRecord.node_id == node_id,
                    RunNodeRecord.instance_id == instance_id,
                )
            )
            error_text = _error_text(result.error)
            if record is None:
                self._session.add(
                    RunNodeRecord(
                        run_id=run_id,
                        node_id=node_id,
                        instance_id=instance_id,
                        status=result.status.value,
                        spec_id=spec_id,
                        policy_id=result.policy_id,
                        budget={},
                        usage=dict(result.usage),
                        result_artifact_id=None,
                        error=error_text,
                    )
                )
            else:
                record.status = result.status.value
                if spec_id is not None:
                    record.spec_id = spec_id
                record.policy_id = result.policy_id
                record.usage = dict(result.usage)
                record.result_artifact_id = None
                record.error = error_text
            await self._session.flush()

    async def node_states(self, run_id: str) -> dict[str, dict[str, Any]]:
        """读回该 run 的节点状态视图（Run Board 恢复口径）。

        产出 ``{node_id: {"status", "instance_id", "attempts"?, "error"}}``：

        - ``attempts`` 由 ``instance_id`` 尾部 ``@N`` 推出（engine 生成的
          instance_id 形如 ``node@attempt``，attempt 从 1 起）取该节点
          各行可解析出的最大 N；全都解析不出（非 engine 编号形状）则
          **省略** ``attempts`` 键。
        - 同一 ``node_id`` 多 instance 时的「最新实例」判定与 ``attempts``
          同口径：状态行取可解析 attempt 编号**最大**的 instance（同
          attempt 的行在唯一键下不存在；全部解析不出时退回输入行的
          最后一行）。覆盖状态回写（例如实测结果回填）不依赖
          ``created_at`` 的时钟精度。
        """
        rows = (
            await self._session.scalars(
                select(RunNodeRecord)
                .where(RunNodeRecord.run_id == run_id)
                .order_by(RunNodeRecord.created_at, RunNodeRecord.instance_id)
            )
        ).all()
        grouped: dict[str, list[RunNodeRecord]] = {}
        for row in rows:
            grouped.setdefault(row.node_id, []).append(row)

        states: dict[str, dict[str, Any]] = {}
        for node_id, node_rows in grouped.items():
            parsed = [
                (_attempt_from_instance(row.instance_id), row)
                for row in node_rows
            ]
            attempts_known = [number for number, _ in parsed if number is not None]
            if attempts_known:
                best = max(attempts_known)
                chosen = next(
                    row for number, row in parsed if number == best
                )
                state: dict[str, Any] = {
                    "status": chosen.status,
                    "instance_id": chosen.instance_id,
                    "error": chosen.error,
                    "attempts": best,
                }
            else:
                state = {
                    "status": node_rows[-1].status,
                    "instance_id": node_rows[-1].instance_id,
                    "error": node_rows[-1].error,
                }
            states[node_id] = state
        return states

    # ------------------------------------------------------------------ ledger

    async def record_run_ledger(
        self,
        settlement: RunSettlement,
        *,
        run_id: str,
        workspace_id: str,
        store: LedgerStore,
        engine: RunEngineCore | None = None,
    ) -> list[LedgerEvent]:
        """把 ``settlement.journal`` 翻译成 RUN ledger 事件并逐条追加。

        - journal 翻译复用 ``engine.to_ledger_events``（``RunEngineCore`` 的
          只读实例方法；``RunSettlement`` 不携带 ``snapshot_id``/``policy_id``
          与节点 role，最完整的翻译语义只在 engine 上）。``engine`` 缺失时
          抛 ``ValueError`` —— 本刀不在 run_engine 之外重复实现翻译。
        - **stream 约束（防呆）**：本方法假定 ``f"{run_id}"`` 这个 RUN stream
          只由本 Run 写入。 ``to_ledger_events`` 的 ``seq`` 从 1 开始，写前先查
          ``store.latest_seq(run_id)``，已存在事件则直接抛
          :class:`app.harness.ledger.LedgerSequenceError`（``append`` 内部的
          seq-gap 校验也会拦，但先 fail-fast 的消息更明确）。**新 run 必须使用
          独立 stream**，即 ``stream_id=f\"{run_id}\"``。
        - ``model_visible=False`` + ``trajectory`` 投影更新：写入完成后从该
          stream 全量重放（docs/25 §9.3 删除重放一致性口径），按
          ``ProjectionRegistry`` 的 ``trajectory`` target upsert 快照（幂等）。
        - 事务：事件与快照都不 commit，由调用方控制。
        """
        if engine is None:
            raise ValueError(
                "record_run_ledger requires the originating RunEngineCore; "
                "journal translation semantics live on engine.to_ledger_events"
            )
        existing_seq = await store.latest_seq(run_id)
        if existing_seq > 0:
            raise LedgerSequenceError(
                f"run ledger stream {run_id!r} already has {existing_seq} event(s); "
                "record_run_ledger assumes each run writes its own independent "
                "stream (stream_id=f\"{run_id}\"); a new run must not append into "
                "a pre-populated stream"
            )

        events = engine.to_ledger_events(settlement, workspace_id=workspace_id)
        for event in events:
            await store.append(event)

        if events:
            registry = ProjectionRegistry()
            register_default_projections(registry)
            await store.rebuild_projection(run_id, TRAJECTORY_TARGET, registry)
        return events

    # ------------------------------------------------------------------ helpers

    async def _spec_record(self, spec_id: str) -> RunSpecRecord | None:
        return await self._session.scalar(
            select(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
        )

    def _confirm_frozen(self, record: RunSpecRecord, hash_value: str) -> dict[str, Any]:
        """既有行的幂等/冲突裁决：hash 一致返回行 dict，不一致抛冲突。"""
        if record.content_hash != hash_value:
            raise ValueError(
                f"{SPEC_CONFLICT_MESSAGE}: spec_id={record.spec_id!r} is frozen with "
                f"content_hash={record.content_hash!r}, got {hash_value!r}"
            )
        return self._spec_to_dict(record)

    @staticmethod
    def _spec_to_dict(record: RunSpecRecord) -> dict[str, Any]:
        """冻结行的 dict 视图（datetime 原样、UUID 列转 str/None）。"""
        return {
            "id": record.id,
            "spec_id": record.spec_id,
            "run_id": record.run_id,
            "preset": record.preset,
            "workspace_id": _uuid_text(record.workspace_id),
            "session_id": _uuid_text(record.session_id),
            "snapshot_id": record.snapshot_id,
            "policy_id": record.policy_id,
            "frozen_spec": record.frozen_spec,
            "content_hash": record.content_hash,
            "frozen_at": record.frozen_at,
            "superseded_by": record.superseded_by,
            "created_at": record.created_at,
        }


async def persist_settlement(
    store: LedgerStore,
    run_store: RunStore,
    session: AsyncSession,
    *,
    run_id: str,
    spec: RunSpec,
    settlement: RunSettlement,
    engine: RunEngineCore,
    spec_id: str | None = None,
    workspace_id: str | None = None,
    snapshot_id: str | None = None,
    policy_id: str | None = None,
    content_hash: str | None = None,
) -> dict[str, Any]:
    """组合函数：「freeze spec → upsert nodes → append ledger events」。

    :class:`RunEngineCore` 本刀不改：engine 在内存里结算，落库由本函数三步
    完成（所有步骤都不 commit，事务边界由调用方控制；``session`` 参数保留
    为显式事务上下文，收尾做一次 ``flush`` 保证可读）。

    返回汇总 dict（供调用方/测试断言）::

        {
            "run_id": str,
            "spec_id": str,
            "spec": <freeze_spec 的行 dict>,
            "settlement_status": str,
            "failure_kind": str | None,
            "node_states": <node_states 的 dict>,
            "events_written": int,
        }

    ``spec_id`` / ``workspace_id`` / ``snapshot_id`` / ``policy_id`` / 参
    ``content_hash`` 缺省时按 RunStore/RunSpec 的默认口径推导。
    """
    resolved_spec_id = spec_id if spec_id is not None else spec.spec_id
    resolved_workspace = (
        workspace_id if workspace_id is not None else spec.workspace_id
    )

    spec_row = await run_store.freeze_spec(
        spec,
        run_id=run_id,
        spec_id=resolved_spec_id,
        preset=str(spec.preset.value),
        snapshot_id=snapshot_id if snapshot_id is not None else spec.snapshot_id,
        policy_id=policy_id,
        content_hash=content_hash,
    )
    await run_store.upsert_nodes(
        run_id, resolved_spec_id, settlement.node_results
    )
    events = await run_store.record_run_ledger(
        settlement,
        run_id=run_id,
        workspace_id=resolved_workspace,
        store=store,
        engine=engine,
    )
    states = await run_store.node_states(run_id)
    await session.flush()
    return {
        "run_id": run_id,
        "spec_id": resolved_spec_id,
        "spec": spec_row,
        "settlement_status": settlement.status,
        "failure_kind": settlement.failure_kind,
        "node_states": states,
        "events_written": len(events),
    }


# ------------------------------------------------------------------ 模块级工具


def _uuid_or_none(value: str) -> uuid.UUID | None:
    """把 Identifier 字符串尽力解析为 UUID；解析失败存 None（列可空）。"""
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _uuid_text(value: uuid.UUID | None) -> str | None:
    return str(value) if value is not None else None


def _attempt_from_instance(instance_id: str) -> int | None:
    """从 engine 生成的 ``node@attempt`` 形状 instance_id 推出 attempt。"""
    tail = instance_id.rpartition("@")[2]
    if tail.isdigit():
        return int(tail)
    return None


def _error_text(error: dict[str, str] | None) -> str | None:
    """NodeResult.error → 存储文本：优先 message；有 error 无 message 兜底全量文本。"""
    if error is None:
        return None
    message = error.get("message")
    if message:
        return message[:2000]
    if not error:
        return None
    return json.dumps(error, ensure_ascii=False, sort_keys=True)[:2000]

"""Chat 的 ledger 事件构造与投影服务（H2 切片）。

本模块把「一轮问答 → 2 条 ``user/message`` / ``assistant/message`` 事件 →
``chat`` 投影」这一步做成**纯函数 + 服务类**：

- ``chat_turn_events`` 只构造 H0 ``LedgerEvent`` 对象，不碰数据库；
- ``ChatLedgerService`` 复用已验收的 ``LedgerStore`` / ``ProjectionRegistry``
  写事件并刷新 ``chat`` 投影，不改任何既有模块。

不接 FastAPI / Router / Service，不写 SSE / ``SSECompatAdapter``，不实现
``follow`` / ``page`` HTTP，也不把本模块接进 ``/chat`` 业务写入路径（下一刀）。
事务边界由调用方控制：``ChatLedgerService`` 内部只 flush、不 commit。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import (
    Actor,
    EvidencePack,
    LedgerEvent,
    QueryPlan,
    StreamKind,
)
from app.harness.knowledge_invariants import build_evidence_ledger_entry
from app.harness.ledger import ProjectionRegistry, chat_snapshot_fold
from app.harness.ledger_store import LedgerStore

CHAT_TARGET = "chat"


def chat_projection_target() -> str:
    """返回 chat 投影的目标名，与 ``chat_snapshot_fold`` 注册名一致。"""
    return CHAT_TARGET


def chat_turn_events(
    *,
    session_id: str,
    workspace_id: str,
    question: str,
    answer: str,
    seq_start: int = 1,
    snapshot_id: str | None = None,
    policy_id: str | None = None,
    user_event_id: str | None = None,
    assistant_event_id: str | None = None,
    created_at: datetime | None = None,
) -> list[LedgerEvent]:
    """构造一轮问答的 2 条 session 事件（先 user、后 assistant）。

    - ``seq`` 分别为 ``seq_start`` / ``seq_start + 1``，``stream_kind`` 为
      ``StreamKind.SESSION``；
    - ``event_id`` 默认 ``f"{session_id}:{seq}"``，可由参数覆盖；
    - 两条事件同属一轮，共享同一个 ``created_at``（调用方传入或取当前 UTC）；
    - ``payload`` 只放 ``{"text": ...}`` 这类轻量文本，不塞 EvidencePack 等大对象
      （docs/25 §6.1：大对象走 artifact_id + hash 引用）。

    只构造对象、不写库、不校验序号是否与已有事件衔接（衔接由 ``LedgerStore``
    在写入时负责）。
    """
    if seq_start < 1:
        raise ValueError("seq_start must be positive")
    timestamp = created_at or datetime.now(UTC)
    common: dict[str, Any] = {
        "stream_id": session_id,
        "stream_kind": StreamKind.SESSION,
        "workspace_id": workspace_id,
        "snapshot_id": snapshot_id,
        "policy_id": policy_id,
        "model_visible": True,
        "causation_id": None,
        "correlation_id": None,
        "created_at": timestamp,
    }
    return [
        LedgerEvent.model_validate(
            {
                **common,
                "event_id": user_event_id or f"{session_id}:{seq_start}",
                "seq": seq_start,
                "type": "user/message",
                "actor": Actor.USER,
                "payload": {"text": question},
            }
        ),
        LedgerEvent.model_validate(
            {
                **common,
                "event_id": assistant_event_id or f"{session_id}:{seq_start + 1}",
                "seq": seq_start + 1,
                "type": "assistant/message",
                "actor": Actor.AGENT,
                "payload": {"text": answer},
            }
        ),
    ]


class ChatLedgerService:
    """把一轮问答写成 ledger 事件并维护 ``chat`` 投影的薄服务。

    构造时注入 ``LedgerStore`` 与 ``ProjectionRegistry``；若 registry 尚未注册
    ``chat``，构造时用公共 ``chat_snapshot_fold`` 自动补注册，已注册的 fold
    不会被覆盖。
    """

    def __init__(self, store: LedgerStore, registry: ProjectionRegistry) -> None:
        self._store = store
        self._registry = registry
        self._ensure_chat_projection()

    async def record_turn(
        self,
        session_id: str,
        workspace_id: str,
        *,
        question: str,
        answer: str,
        snapshot_id: str | None = None,
        policy_id: str | None = None,
        created_at: datetime | None = None,
        user_event_id: str | None = None,
        assistant_event_id: str | None = None,
    ) -> dict[str, Any]:
        """追加 2 条事件并把 ``chat`` 投影刷新到当前 head。

        序号从 ``store.latest_seq(session_id) + 1`` 续写，避免 seq gap；投影用
        ``registry.replay("chat", await store.window(session_id))`` **全量重放**
        生成，因此与 ``rebuild_projection`` 的结果按构造一致（docs/25 §9.3 的
        硬门槛），不做增量 fold 的第二套实现。

        返回 ``{"last_seq": int, "event_ids": [user_id, assistant_id]}``。
        """
        seq_start = await self._store.latest_seq(session_id) + 1
        events = chat_turn_events(
            session_id=session_id,
            workspace_id=workspace_id,
            question=question,
            answer=answer,
            seq_start=seq_start,
            snapshot_id=snapshot_id,
            policy_id=policy_id,
            user_event_id=user_event_id,
            assistant_event_id=assistant_event_id,
            created_at=created_at,
        )
        for event in events:
            await self._store.append(event)

        window = await self._store.window(session_id)
        snapshot = self._registry.replay(CHAT_TARGET, window)
        last_seq = window[-1].seq if window else 0
        await self._store.put_projection(
            session_id, CHAT_TARGET, last_seq=last_seq, snapshot=snapshot
        )
        return {"last_seq": last_seq, "event_ids": [event.event_id for event in events]}

    async def rebuild(self, session_id: str) -> dict[str, Any]:
        """删除该 session 的 ``chat`` 投影行并从事件全量重放重建，返回新快照。"""
        return await self._store.rebuild_projection(
            session_id, CHAT_TARGET, self._registry
        )

    def _ensure_chat_projection(self) -> None:
        """registry 未注册 ``chat`` 时补注册 ``chat_snapshot_fold``（公共 API）。"""
        try:
            self._registry.replay(CHAT_TARGET, [])
        except KeyError:
            self._registry.register(CHAT_TARGET, chat_snapshot_fold)


def evidence_event(
    pack: EvidencePack,
    plan: QueryPlan,
    *,
    model: str = "",
    index_version: str = "",
) -> LedgerEvent:
    """转发 ``build_evidence_ledger_entry``（K7），不重复实现证据事件组装。"""
    return build_evidence_ledger_entry(
        pack, plan, model=model, index_version=index_version
    )

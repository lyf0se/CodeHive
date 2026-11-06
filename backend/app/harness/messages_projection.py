"""messages 兼容投影：从 ledger 事件重放出旧 ``messages`` 表行（H2 收口 5）。

本模块是 docs/25 §9.2「旧 ``messages`` 在迁移期由 projector 写」的**投影侧**
实现，但**本刀不切换 writer**：既有 ``/chat`` 仍由
:mod:`app.services.chat.persist` 写 ``messages``；本模块只提供

1. :func:`messages_fold`：纯函数，从 ``user/message`` / ``assistant/message``
   事件（``model_visible=True``、``stream_kind=SESSION``）重放出
   ``{"messages": [...], "last_seq": int}``；
2. :class:`MessageProjector`：把某 conversation 的 ledger window 重放结果
   幂等 upsert 进 ``messages`` 表（:meth:`MessageProjector.project`），以及
   只读比对「ledger 投影」与「messages 表现存行」的差异
   （:meth:`MessageProjector.reconcile`）。

**证据边界（如实标注）**：当前 ``chat_turn_events`` / ``record_turn_safely``
的事件 payload 只含 ``{"text": ...}``，不含 ``citations`` / ``steps`` / ``todos``
/ ``changed_files`` / ``token_usage``。因此本 fold 的产物按合同恒定输出这些
字段的空值（``[]`` / ``None``），**不臆造 steps/todos**。等价性证明因此只覆盖
「role + content + 顺序」——这是本刀要证明的核心；其余字段的投影属后续刀
（需先扩展事件 payload）。

对齐键：``messages`` 表**没有** ``event_id`` 列（见
``app/models/chat.py`` 的 ``Message``），也没有 ``seq`` 列。因此
:class:`MessageProjector` 用「同一 conversation 下按 ``(created_at, id)``
排序后的**位置**」对齐全量重放产出的消息序列——即 ``seq`` 升序的投影消息
对应 ``messages`` 表的第 i 行。选择理由见 docs/62 §3。

事务约定与 :class:`app.harness.ledger_store.LedgerStore` 一致：本模块的写方法
只 ``flush``、**不 commit**，事务边界由调用方决定。
"""

from __future__ import annotations

import uuid
from bisect import insort
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import Actor, LedgerEvent, StreamKind
from app.harness.ledger_store import LedgerStore
from app.models.chat import Message
from app.models.enums import MessageRole

#: messages 兼容投影在 ``ProjectionRegistry`` 里的目标名。
MESSAGES_TARGET = "messages-projection"

#: 参与 messages 投影的事件类型（逐一枚举，未知类型不猜）。
_MESSAGE_TYPES = frozenset({"user/message", "assistant/message"})

#: 映射为 provider ``user`` 的 actor（docs/25 §6.1：human 提问同 user）。
_USER_ACTORS = frozenset({Actor.USER, Actor.HUMAN})


def _message_role(event: LedgerEvent) -> str | None:
    """按 actor 映射旧 ``messages.role``；不映射的返回 ``None``（忽略）。

    - ``Actor.USER`` / ``Actor.HUMAN`` → ``user``；
    - ``Actor.AGENT`` → ``assistant``；
    - 其余 actor 不进入 messages 兼容投影（不猜）。
    """
    if event.actor in _USER_ACTORS:
        return MessageRole.USER.value
    if event.actor is Actor.AGENT:
        return MessageRole.ASSISTANT.value
    return None


def _is_messages_event(event: LedgerEvent) -> bool:
    """是否属于 messages 兼容投影的输入（可见性 + 流类型 + 类型三重判定）。"""
    return (
        event.model_visible
        and event.stream_kind is StreamKind.SESSION
        and event.type in _MESSAGE_TYPES
    )


def _message_content(payload: dict[str, Any]) -> str:
    """从 payload 取文本：``text`` → ``content`` → 空串（不猜）。"""
    text = payload.get("text")
    if isinstance(text, str):
        return text
    content = payload.get("content")
    if isinstance(content, str):
        return content
    return ""


def _empty_or_list(value: Any) -> list[Any]:
    """payload 缺失字段一律回落空列表（``[]``），不伪造内容。"""
    return list(value) if isinstance(value, list) else []


def messages_fold(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
    """从 ledger 事件重放旧 ``messages`` 行（docs/25 §9.2 兼容投影）。

    产出结构::

        {
            "messages": [
                {
                    "event_id": str,
                    "seq": int,
                    "role": "user" | "assistant",
                    "content": str,            # payload["text"] → ["content"] → ""
                    "citations": list,         # payload 缺失 → []
                    "changed_files": list,     # payload 缺失 → []
                    "token_usage": dict | None # payload 缺失 → None
                    "created_at": datetime,    # 事件时间（projector 落库排序用）
                },
                ...
            ],
            "last_seq": int,   # 本投影已见到的最大事件 seq（含被忽略事件）
        }

    输入（逐一枚举）：

    - ``model_visible=True``、``stream_kind=SESSION`` 且 type 为
      ``user/message`` / ``assistant/message`` 的事件；role 由 actor 映射
      （见 :func:`_message_role`）。

    忽略（只推进 ``last_seq``）：

    - ``model_visible=False`` 的瞬态事件（逐 token delta 等）；
    - 非 SESSION 流（run 流上的同名事件）；
    - actor 无法映射为 user/assistant 的事件。

    确定性：消息按 ``event.seq`` 二分插入（:func:`bisect.insort`），任意顺序
    fold 后列表恒按 seq 升序；``last_seq`` 用 ``max`` 累进，顺序无关。
    """
    next_state = dict(state)
    next_state["last_seq"] = max(int(next_state.get("last_seq") or 0), event.seq)
    messages = list(next_state.get("messages") or [])

    if _is_messages_event(event):
        role = _message_role(event)
        if role is not None:
            payload = event.payload
            token_usage = payload.get("token_usage")
            item = {
                "event_id": event.event_id,
                "seq": event.seq,
                "role": role,
                "content": _message_content(payload),
                "citations": _empty_or_list(payload.get("citations")),
                "changed_files": _empty_or_list(payload.get("changed_files")),
                "token_usage": token_usage
                if isinstance(token_usage, dict)
                else None,
                "created_at": event.created_at,
            }
            insort(messages, item, key=lambda message: message["seq"])

    next_state["messages"] = messages
    return next_state


def _as_uuid(conversation_id: str | uuid.UUID) -> uuid.UUID:
    """把 conversation_id 规范化为 ``UUID``（接受 str 或 UUID）。"""
    return (
        conversation_id
        if isinstance(conversation_id, uuid.UUID)
        else uuid.UUID(str(conversation_id))
    )


class MessageProjector:
    """把某 conversation 的 ledger 重放结果对账进旧 ``messages`` 表。

    - :meth:`project`：幂等 upsert（按 conversation 内位置对齐），返回
      ``{"projected", "created", "matched"}``；
    - :meth:`reconcile`：**只读**比对，返回 ``missing_in_db`` /
      ``extra_in_db`` / ``content_mismatch``，不写库。

    构造时注入调用方的 ``AsyncSession``；本类不 commit，内部只 flush。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session
        self._store = LedgerStore(session)

    # ------------------------------------------------------------- 内部读取

    async def _projected(
        self, conversation_id: str | uuid.UUID
    ) -> tuple[list[dict[str, Any]], int]:
        """重放 ledger window，返回（按 seq 升序的投影消息, last_seq）。"""
        events = await self._store.window(str(conversation_id))
        state: dict[str, Any] = {}
        for event in events:
            state = messages_fold(state, event)
        return list(state.get("messages") or []), int(state.get("last_seq") or 0)

    async def _existing_rows(self, conversation_uuid: uuid.UUID) -> list[Message]:
        """按 ``(created_at, id)`` 升序读取该会话的现有 messages 行。"""
        rows = await self._session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_uuid)
            .order_by(Message.created_at, Message.id)
        )
        return list(rows.all())

    # --------------------------------------------------------------- 写方法

    async def project(
        self,
        conversation_id: str,
        *,
        workspace_id: str | uuid.UUID | None = None,
        created_at: datetime | None = None,
    ) -> dict[str, int]:
        """按 ledger 重放结果幂等 upsert ``messages`` 表（不 commit）。

        对齐规则（``messages`` 无 ``event_id`` 列，见模块 docstring）：把按
        ``seq`` 升序的投影消息与按 ``(created_at, id)`` 升序的现有行**按位置**
        对齐（第 i 条投影 ↔ 第 i 行）。

        - 位置已存在行 → 视为 ``matched``；覆盖 ``role`` / ``content``，并对
          payload **确实携带**的非空 ``citations`` / ``changed_files`` /
          ``token_usage`` 才覆盖（避免用缺失字段的空值抹掉 writer 已写数据）；
        - 超出既有行数的投影消息 → 新建行（``created``）。

        新建行显式写入由 ``created_at``（缺省当前 UTC）加 ``seq`` 微秒推出的
        时间戳，保证同一会话内多行按 ``seq`` 稳定排序，重复 project 时位置
        对齐不漂移。``steps`` / ``todos`` 不投影（payload 无此字段，且不臆造），
        已有行的这两个字段保持原样。

        ``workspace_id`` 仅作调用方对称参数保留（projector 按 conversation
        stream 重放，不依赖 workspace），不做校验。

        返回 ``{"projected": n, "created": n, "matched": n}``。
        """
        conversation_uuid = _as_uuid(conversation_id)
        projected, _last_seq = await self._projected(conversation_id)
        existing = await self._existing_rows(conversation_uuid)

        base = created_at or datetime.now(UTC)
        created = 0
        matched = 0
        for index, item in enumerate(projected):
            if index < len(existing):
                row = existing[index]
                matched += 1
                self._apply(row, item, overwrite_empty=False)
            else:
                row = Message(
                    conversation_id=conversation_uuid,
                    role=item["role"],
                    content=item["content"],
                )
                self._apply(row, item, overwrite_empty=True)
                # 用 seq 微秒偏移保证同一会话内按 seq 稳定排序（幂等对齐前提）。
                row.created_at = base + timedelta(microseconds=int(item["seq"]))
                self._session.add(row)
                created += 1

        await self._session.flush()
        return {
            "projected": len(projected),
            "created": created,
            "matched": matched,
        }

    @staticmethod
    def _apply(
        row: Message, item: dict[str, Any], *, overwrite_empty: bool
    ) -> None:
        """把一条投影消息写到 ``row``。

        ``overwrite_empty=False``（已有行）时，只有非空的 payload 字段才覆盖，
        避免缺失字段的空值抹掉 writer 已写的内容；``overwrite_empty=True``
        （新建行）时按投影值写入（缺失即空列表）。
        """
        row.role = item["role"]
        row.content = item["content"]

        citations = item.get("citations") or []
        if overwrite_empty or citations:
            row.citations = list(citations)

        changed_files = item.get("changed_files") or []
        if overwrite_empty or changed_files:
            row.changed_files = list(changed_files)

        token_usage = item.get("token_usage")
        if isinstance(token_usage, dict):
            row.tokens_in = int(token_usage.get("tokens_in", 0) or 0)
            row.tokens_out = int(token_usage.get("tokens_out", 0) or 0)

    # --------------------------------------------------------------- 只读比对

    async def reconcile(self, conversation_id: str) -> dict[str, list[dict[str, Any]]]:
        """只读比对「ledger 投影」与「messages 表现存行」，**不写库**。

        返回三个差异列表（全空表示投影与库一致）：

        - ``missing_in_db``：投影里有、库里对应位置缺行；
        - ``extra_in_db``：库里的行多于投影（投影未覆盖的尾部行）；
        - ``content_mismatch``：同一位置上 ``role`` 或 ``content`` 不一致。

        比对口径只含 ``role`` / ``content``：其余字段当前不在事件 payload 里，
        projector 不重建它们（见模块 docstring）。
        """
        conversation_uuid = _as_uuid(conversation_id)
        projected, _last_seq = await self._projected(conversation_id)
        existing = await self._existing_rows(conversation_uuid)

        missing_in_db: list[dict[str, Any]] = []
        content_mismatch: list[dict[str, Any]] = []
        extra_in_db: list[dict[str, Any]] = []

        for index, item in enumerate(projected):
            if index >= len(existing):
                missing_in_db.append(
                    {
                        "event_id": item["event_id"],
                        "seq": item["seq"],
                        "role": item["role"],
                        "content": item["content"],
                    }
                )
                continue
            row = existing[index]
            if row.role != item["role"] or row.content != item["content"]:
                content_mismatch.append(
                    {
                        "seq": item["seq"],
                        "event_id": item["event_id"],
                        "expected": {"role": item["role"], "content": item["content"]},
                        "actual": {"role": row.role, "content": row.content},
                    }
                )

        for row in existing[len(projected) :]:
            extra_in_db.append(
                {"id": str(row.id), "role": row.role, "content": row.content}
            )

        return {
            "missing_in_db": missing_in_db,
            "extra_in_db": extra_in_db,
            "content_mismatch": content_mismatch,
        }

"""messages 兼容投影（H2 收口 5）的真实 PG 用例。

覆盖 :mod:`app.harness.messages_projection`：

1. ``messages_fold`` 纯函数：user + assistant 两事件 → 2 条消息、role/content
   正确、``last_seq`` 正确，且忽略不可见 / 非 SESSION 流 / 不可映射 actor 的
   事件（human 仍映射为 user）；
2. **等价性硬门槛**：用真实 persist 写入路径（用户 ``Message`` +
   ``_save_assistant``）+ 真实 ``record_turn_safely`` 记 ledger，快照 writer
   产出的行；删掉 messages 行后由 ``MessageProjector.project`` 从 ledger 重建，
   重建结果与 writer 快照逐字段相等，且 ``reconcile`` 三项差异全空；
3. ``project`` 幂等：连跑两次 → 行数不变、第二次 ``created==0``；
4. 空 ledger → ``project`` 返回 projected=0、不抛；
5. ``reconcile`` 能发现人为差异（改 content → ``content_mismatch``；删一行 →
   ``missing_in_db``）。

每个用例使用唯一 conversation（ledger ``stream_id`` = conversation id），
``finally`` 删除 ``messages`` / ``ledger_events`` / ``projection_snapshots`` /
``conversations`` 中属于本用例的行。依赖 ``db_session`` / ``workspace`` 夹具
（真实 Postgres）；DB 不可用时由 ``database_ready`` 触发 skip。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, or_, select

from app.harness.chat_ledger import chat_turn_events
from app.harness.contracts import Actor, LedgerEvent, StreamKind
from app.harness.messages_projection import MessageProjector, messages_fold
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.services.chat.ledger_hook import record_turn_safely
from app.services.chat.persist import _save_assistant

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture(loop_scope="session")
async def conversation(db_session, workspace):
    """每个用例唯一的 Conversation；结束时清理本用例的四类行。"""
    conversation = Conversation(
        workspace_id=workspace.id, title=f"messages-proj-{uuid.uuid4().hex[:8]}"
    )
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    stream_id = str(conversation.id)
    try:
        yield conversation
    finally:
        await db_session.execute(
            delete(Message).where(Message.conversation_id == conversation.id)
        )
        await db_session.execute(
            delete(LedgerEventRecord).where(
                or_(
                    LedgerEventRecord.stream_id == stream_id,
                    LedgerEventRecord.event_id.like(f"{stream_id}:%"),
                )
            )
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == stream_id
            )
        )
        await db_session.execute(
            delete(Conversation).where(Conversation.id == conversation.id)
        )
        await db_session.commit()


async def _load_rows(session, conversation_id) -> list[Message]:
    rows = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.all())


def _snapshot(rows: list[Message]) -> list[dict]:
    """把 messages 行规范化成可比较快照（projector 当前覆盖的字段）。"""
    return [
        {
            "role": row.role,
            "content": row.content,
            "citations": list(row.citations or []),
            "steps": list(row.steps or []),
            "todos": list(row.todos or []),
            "changed_files": list(row.changed_files or []),
            "tokens_in": int(row.tokens_in or 0),
            "tokens_out": int(row.tokens_out or 0),
        }
        for row in rows
    ]


def _ledger_event(
    *,
    event_id: str,
    seq: int,
    type: str,
    actor: Actor,
    stream_kind: StreamKind = StreamKind.SESSION,
    model_visible: bool = True,
    payload: dict | None = None,
) -> LedgerEvent:
    return LedgerEvent.model_validate(
        {
            "event_id": event_id,
            "stream_id": "conv-fold-pure",
            "stream_kind": stream_kind,
            "seq": seq,
            "type": type,
            "actor": actor,
            "workspace_id": "workspace-fold-pure",
            "model_visible": model_visible,
            "payload": payload if payload is not None else {"text": "文本"},
            "created_at": NOW,
        }
    )


# ------------------------------------------------------------------ 纯函数组


async def test_messages_fold_user_and_assistant() -> None:
    events = chat_turn_events(
        session_id="conv-fold",
        workspace_id="workspace-fold",
        question="问题",
        answer="回答",
        created_at=NOW,
    )
    state: dict = {}
    for event in events:
        state = messages_fold(state, event)

    messages = state["messages"]
    assert len(messages) == 2
    assert [message["role"] for message in messages] == ["user", "assistant"]
    assert [message["content"] for message in messages] == ["问题", "回答"]
    assert [message["seq"] for message in messages] == [1, 2]
    assert state["last_seq"] == 2
    # payload 只有 text：缺失字段如实回落空值，不臆造 steps/todos。
    assert messages[0]["citations"] == []
    assert messages[0]["changed_files"] == []
    assert messages[0]["token_usage"] is None
    assert "steps" not in messages[0]
    assert "todos" not in messages[0]


async def test_messages_fold_ignores_invisible_and_non_session() -> None:
    state: dict = {}

    hidden = _ledger_event(
        event_id="c:hidden",
        seq=1,
        type="user/message",
        actor=Actor.USER,
        model_visible=False,
    )
    run_stream = _ledger_event(
        event_id="c:run",
        seq=2,
        type="user/message",
        actor=Actor.USER,
        stream_kind=StreamKind.RUN,
    )
    system_visible = _ledger_event(
        event_id="c:sys",
        seq=3,
        type="assistant/message",
        actor=Actor.SYSTEM,
    )
    human = _ledger_event(
        event_id="c:human",
        seq=4,
        type="user/message",
        actor=Actor.HUMAN,
        payload={"text": "人类提问"},
    )

    for event in (hidden, run_stream, system_visible, human):
        state = messages_fold(state, event)

    # 只有 human 事件进入；隐式/异流/不可映射 actor 都被忽略。
    assert len(state["messages"]) == 1
    assert state["messages"][0]["role"] == "user"
    assert state["messages"][0]["content"] == "人类提问"
    assert state["last_seq"] == 4


# ------------------------------------------------------------ 等价性硬门槛


async def test_projector_rebuild_matches_persist_writer(db_session, conversation) -> None:
    """projector 从 ledger 重放的行 == persist writer 真正写出的行。"""
    conversation_id = conversation.id
    workspace_id = conversation.workspace_id

    # --- 真实 persist 写入路径：先 user Message，再 _save_assistant（无 citations）。
    user_message = Message(
        conversation_id=conversation_id,
        role=MessageRole.USER.value,
        content="问题",
    )
    db_session.add(user_message)
    # 与真实 prepare_chat 一致：提问先独立提交（created_at 落在前一个事务），
    # 助手消息在后续事务里写，两者 created_at 不同，按时间排序才稳定。
    await db_session.commit()
    await _save_assistant(db_session, conversation_id, "回答", [])

    # --- 真实 ledger 钩子：把这一轮写成 2 条 session 事件并 commit。
    recorded = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
        question="问题",
        answer="回答",
    )
    await db_session.commit()
    assert recorded is True

    writer_rows = await _load_rows(db_session, conversation_id)
    writer_snapshot = _snapshot(writer_rows)
    assert len(writer_snapshot) == 2
    assert [row["content"] for row in writer_snapshot] == ["问题", "回答"]
    assert [row["role"] for row in writer_snapshot] == ["user", "assistant"]

    # --- 清空 messages 表，模拟「按 ledger 全量重建」。
    await db_session.execute(
        delete(Message).where(Message.conversation_id == conversation_id)
    )
    await db_session.commit()
    assert await _load_rows(db_session, conversation_id) == []

    projector = MessageProjector(db_session)
    result = await projector.project(
        str(conversation_id), workspace_id=str(workspace_id)
    )
    await db_session.commit()

    assert result == {"projected": 2, "created": 2, "matched": 0}
    rebuilt_rows = await _load_rows(db_session, conversation_id)
    assert _snapshot(rebuilt_rows) == writer_snapshot

    diff = await projector.reconcile(str(conversation_id))
    assert diff == {"missing_in_db": [], "extra_in_db": [], "content_mismatch": []}


# ------------------------------------------------------------------ 幂等


async def test_project_is_idempotent(db_session, conversation) -> None:
    conversation_id = conversation.id
    await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=conversation.workspace_id,
        question="问",
        answer="答",
    )
    await db_session.commit()

    projector = MessageProjector(db_session)
    first = await projector.project(str(conversation_id))
    await db_session.commit()
    count_after_first = int(
        await db_session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation_id)
        )
        or 0
    )

    second = await projector.project(str(conversation_id))
    await db_session.commit()
    count_after_second = int(
        await db_session.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == conversation_id)
        )
        or 0
    )

    assert first == {"projected": 2, "created": 2, "matched": 0}
    assert second == {"projected": 2, "created": 0, "matched": 2}
    assert count_after_first == 2
    assert count_after_second == count_after_first == 2


async def test_project_empty_ledger(db_session, conversation) -> None:
    projector = MessageProjector(db_session)
    result = await projector.project(str(conversation.id))
    await db_session.commit()

    assert result == {"projected": 0, "created": 0, "matched": 0}
    assert await _load_rows(db_session, conversation.id) == []


# ------------------------------------------------------------ reconcile 差异


async def test_reconcile_detects_injected_differences(db_session, conversation) -> None:
    conversation_id = conversation.id
    await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=conversation.workspace_id,
        question="问题",
        answer="回答",
    )
    await db_session.commit()

    projector = MessageProjector(db_session)
    await projector.project(str(conversation_id))
    await db_session.commit()

    # 基线：零差异。
    assert await projector.reconcile(str(conversation_id)) == {
        "missing_in_db": [],
        "extra_in_db": [],
        "content_mismatch": [],
    }

    # 1) 篡改一条 content → content_mismatch 非空，其余为空。
    rows = await _load_rows(db_session, conversation_id)
    rows[1].content = "被人为篡改的回答"
    await db_session.commit()
    diff = await projector.reconcile(str(conversation_id))
    assert diff["content_mismatch"]
    assert diff["missing_in_db"] == []
    assert diff["extra_in_db"] == []

    # 2) 还原并删除一行 → missing_in_db 非空。
    rows[1].content = "回答"
    await db_session.commit()
    await db_session.execute(
        delete(Message).where(Message.id == rows[1].id)
    )
    await db_session.commit()
    diff = await projector.reconcile(str(conversation_id))
    assert diff["missing_in_db"]
    assert diff["content_mismatch"] == []
    assert diff["extra_in_db"] == []

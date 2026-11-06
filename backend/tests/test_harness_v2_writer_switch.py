"""messages writer 正式切换（H2 收口 6 / docs/65）的真实 PG 用例。

覆盖 ``settings.chat_ledger_projection_writer`` 这个 feature flag 的语义：

1. **默认 False（生产默认）**：``persist._save_assistant`` 行为不变——直插
   assistant 行、行数/字段与切换前一致，且本函数自身不写 ledger 事件；
2. **True**：一轮问答的 messages 行由 ledger 投影（``MessageProjector.project``）
   生成，**无重复行**（行数 == 预期轮次消息数，双写互斥的直接证据），ledger
   事件仍正确（seq / type / text）；
3. **True 下 ``message.id`` 可用**：走真实 ``stream_answer``（stub LLM），SSE
   ``persisted`` 事件里的 ``message_id`` 能回读到真实 assistant 行；
4. **开关切换不损坏历史**：先默认模式跑一轮、再切 True 跑第二轮，历史行与
   新行都在且不串位（内容顺序 == 问题1/回答1/问题2/回答2）。

每个用例用唯一 conversation，``finally`` 清理 ``messages`` / ``ledger_events`` /
``projection_snapshots`` / ``conversations`` 中属于本用例的行。依赖
``db_session`` / ``workspace`` 夹具（真实 Postgres）；DB 不可用时由
``database_ready`` 触发 skip。
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import delete, or_, select

from app.agents.gateway import LLMGateway, LLMResult, ToolLLMResult
from app.ai.runtime import env_config
from app.core.config import settings
from app.core.db import SessionLocal
from app.harness.ledger_store import LedgerStore
from app.harness.messages_projection import MessageProjector
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.services.chat import stream as chat_stream
from app.services.chat.ledger_hook import record_turn_safely
from app.services.chat.persist import _save_assistant
from app.services.chat.stream import stream_answer
from app.services.chat.types import PreparedChat

pytestmark = pytest.mark.asyncio(loop_scope="session")


# --------------------------------------------------------------------- 夹具


@pytest_asyncio.fixture(loop_scope="session")
async def conversation(db_session, workspace):
    """每个用例唯一的 Conversation；结束时清理本用例的四类行。"""
    conversation = Conversation(
        workspace_id=workspace.id, title=f"writer-switch-{uuid.uuid4().hex[:8]}"
    )
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    conversation_id = conversation.id
    stream_id = str(conversation_id)
    try:
        yield conversation
    finally:
        await db_session.execute(
            delete(Message).where(Message.conversation_id == conversation_id)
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
            delete(Conversation).where(Conversation.id == conversation_id)
        )
        await db_session.commit()


# --------------------------------------------------------------------- 辅助


async def _add_user_message(session, conversation_id, content: str) -> Message:
    message = Message(
        conversation_id=conversation_id,
        role=MessageRole.USER.value,
        content=content,
    )
    session.add(message)
    await session.commit()
    await session.refresh(message)
    return message


async def _load_rows(session, conversation_id) -> list[Message]:
    rows = await session.scalars(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.all())


def _stub_gateway(content: str = "回答正文") -> MagicMock:
    gateway = MagicMock(spec=LLMGateway)
    gateway.configured = True
    gateway.config = env_config()
    gateway.model_for.return_value = "test-model"
    gateway._default_max_tokens.return_value = 2048

    async def _stream(*args, **kwargs):
        for piece in [content[:10], content[10:]]:
            if piece:
                yield "content", piece

    gateway.stream = _stream
    gateway.complete = AsyncMock(
        return_value=LLMResult(
            content=content, model="test-model", tokens_in=100, tokens_out=50
        )
    )
    gateway.complete_with_tools = AsyncMock(
        return_value=ToolLLMResult(
            content="", model="test-model", tokens_in=100, tokens_out=50,
            tool_calls=None,
        )
    )
    return gateway


def _stub_prepared(
    workspace, conversation_id: uuid.UUID, user_message_id: uuid.UUID, **overrides
) -> PreparedChat:
    base = dict(
        conversation_id=conversation_id,
        index_job_id=uuid.UUID(int=0),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "测试问题"},
        ],
        injection_warnings=[],
        root=str(workspace.root_path),
        workspace_id=workspace.id,
        user_message_id=user_message_id,
        question="测试问题",
        context_stats={},
        approval_mode="full",
    )
    base.update(overrides)
    return PreparedChat(**base)


# --------------------------------------------------------- 1. 默认 False 不变


async def test_default_false_writer_unchanged(db_session, conversation) -> None:
    """默认 False：直插 assistant 行，行为与切换前一致，且不写 ledger。"""
    conversation_id = conversation.id
    await _add_user_message(db_session, conversation_id, "问题")

    message = await _save_assistant(db_session, conversation_id, "回答", [])

    rows = await _load_rows(db_session, conversation_id)
    assert len(rows) == 2
    assert [(row.role, row.content) for row in rows] == [
        ("user", "问题"),
        ("assistant", "回答"),
    ]
    # 默认路径返回真实持久化行，id 可用。
    assert message.id is not None
    assert message.role == MessageRole.ASSISTANT.value
    # 默认 _save_assistant 自己不写 ledger（事件由调用点 record_turn_safely 写）。
    store = LedgerStore(db_session)
    assert await store.window(str(conversation_id)) == []


# ------------------------------------------------- 2. True：投影写、无重复行


async def test_true_projects_without_duplicate_rows(
    db_session, conversation, monkeypatch
) -> None:
    """True：投影路径写 messages，行数 == 预期 2 行（无双写），ledger 正确。"""
    monkeypatch.setattr(settings, "chat_ledger_projection_writer", True)
    conversation_id = conversation.id
    await _add_user_message(db_session, conversation_id, "问题")

    message = await _save_assistant(db_session, conversation_id, "回答", [])

    rows = await _load_rows(db_session, conversation_id)
    # 双写互斥的硬证据：恰好 2 行（user + assistant），没有重复。
    assert len(rows) == 2
    assert [(row.role, row.content) for row in rows] == [
        ("user", "问题"),
        ("assistant", "回答"),
    ]
    # 返回的 assistant 对象 id 可用，指向真实行。
    assert message.id is not None
    assert message.role == MessageRole.ASSISTANT.value
    assert message.content == "回答"

    # ledger 事件仍正确：2 条、seq 1/2、type/文本对。
    store = LedgerStore(db_session)
    window = await store.window(str(conversation_id))
    assert [event.seq for event in window] == [1, 2]
    assert [event.type for event in window] == ["user/message", "assistant/message"]
    assert [event.payload["text"] for event in window] == ["问题", "回答"]

    # ledger 投影与 messages 现表无差异（证明投影落地正确）。
    diff = await MessageProjector(db_session).reconcile(str(conversation_id))
    assert diff == {"missing_in_db": [], "extra_in_db": [], "content_mismatch": []}


# --------------------------------------- 3. True：SSE persisted 拿到 message.id


async def test_true_sse_persisted_has_message_id(
    db_session, workspace, conversation, monkeypatch
) -> None:
    """True：真实 stream_answer + stub LLM，persisted 事件的 message_id 可回读。"""
    monkeypatch.setattr(settings, "chat_ledger_projection_writer", True)
    conversation_id = conversation.id
    user = await _add_user_message(db_session, conversation_id, "测试问题")

    prepared = _stub_prepared(workspace, conversation_id, user.id)
    gateway = _stub_gateway(content="这是从 LLM 返回的一段完整回答内容，超过十个字符以确保分段。")
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = [item async for item in stream_answer(prepared)]
    finally:
        chat_stream.LLMGateway = original

    names = [event for event, _ in events]
    assert names[-1] == "done"
    persisted = [payload for event, payload in events if event == "persisted"]
    assert persisted, names
    message_id = persisted[0]["message_id"]
    assert message_id

    # 新会话回读，避免 db_session 的事务快照。
    async with SessionLocal() as check:
        row = await check.get(Message, uuid.UUID(str(message_id)))
        assert row is not None
        assert row.role == MessageRole.ASSISTANT.value
        assert row.conversation_id == conversation_id
        # 无双写：本会话恰好 2 行（user + assistant）。
        rows = await _load_rows(check, conversation_id)
        assert len(rows) == 2
        # ledger 仍记录了这一轮（过滤出 message 类型事件）。
        store = LedgerStore(check)
        window = await store.window(str(conversation_id))
        message_events = [
            event for event in window
            if event.type in {"user/message", "assistant/message"}
        ]
        assert [event.type for event in message_events] == [
            "user/message",
            "assistant/message",
        ]


# --------------------------------------------- 4. 开关切换不损坏历史数据


async def test_toggle_does_not_corrupt_history(
    db_session, conversation, monkeypatch
) -> None:
    """默认跑一轮 → 切 True 跑第二轮：历史行不串位、不损坏。"""
    conversation_id = conversation.id
    workspace_id = conversation.workspace_id

    # 第 1 轮：默认 writer（直插 + 调用点写 ledger，模拟真实 answer/stream 流程）。
    monkeypatch.setattr(settings, "chat_ledger_projection_writer", False)
    await _add_user_message(db_session, conversation_id, "问题1")
    await asyncio.sleep(0.01)
    await _save_assistant(db_session, conversation_id, "回答1", [])
    await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
        question="问题1",
        answer="回答1",
        commit=True,
    )

    # 第 2 轮：切到 True，投影写。
    monkeypatch.setattr(settings, "chat_ledger_projection_writer", True)
    await asyncio.sleep(0.01)
    await _add_user_message(db_session, conversation_id, "问题2")
    await asyncio.sleep(0.01)
    await _save_assistant(db_session, conversation_id, "回答2", [])
    # 模拟调用点：True 模式下这次提交应被让位（幂等 no-op，不写第二遍事件）。
    await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
        question="问题2",
        answer="回答2",
        commit=True,
    )

    rows = await _load_rows(db_session, conversation_id)
    assert len(rows) == 4
    # 历史（第 1 轮）与新行（第 2 轮）顺序正确、内容未被串改。
    assert [(row.role, row.content) for row in rows] == [
        ("user", "问题1"),
        ("assistant", "回答1"),
        ("user", "问题2"),
        ("assistant", "回答2"),
    ]
    # ledger 恰好 4 条（每轮 2 条），没有因切换而重复写入。
    store = LedgerStore(db_session)
    window = await store.window(str(conversation_id))
    assert [event.seq for event in window] == [1, 2, 3, 4]
    assert [event.payload["text"] for event in window] == [
        "问题1",
        "回答1",
        "问题2",
        "回答2",
    ]
    # 投影与现表一致（无损坏）。
    diff = await MessageProjector(db_session).reconcile(str(conversation_id))
    assert diff == {"missing_in_db": [], "extra_in_db": [], "content_mismatch": []}

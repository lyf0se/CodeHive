"""H1/H2 退出条件补证：重放一致性 + 真实 /chat 端到端（stub LLM）。

只新增测试，不改任何产品代码（对应 docs/47 的交付切片）。

覆盖（docs/25 §12:812/819 的退出条件证据补齐口径）：

A. 重放一致性（1–2 号用例纯函数、可无 DB）
  1. 同 query + 同 snapshot 两次构造 EvidencePack → 全量 JSON 相等；
  2. 不同 query / 不同 snapshot → query_id / pack_id / snapshot_id 不同；
  3. 真实 PG：4 条 session 事件（2 轮 chat_turn）→ put_projection →
     verify_projection_consistency True → rebuild_projection 逐字段一致；
     乱序输入也能重放出同一状态（registry.replay 内部按 seq 排序）。

B. 真实 /chat 端到端（4–5 号用例：DB 真、LLM stub）
  4. 走 ``app.services.chat.answer_question`` 真实跑一轮 → ledger 恰好
     2 条 model_visible 事件 + ``chat`` 投影 ``last_seq==2`` +
     新 DatabaseSession 跨 session 读回（ledger 行 + messages 均在）；
  5. 同会话第二轮 → 4 条事件、``last_seq==4``。

stub 手法复制自 ``tests/test_chat_contract.py``（`_stub_gateway` /
`_setup_active_index` 的等价实现，不 import 其私有函数）；清理复用
``tests/test_harness_v2_chat_ledger_hook.py`` 的逐 stream 删除口径
（docs/43）：跑完不留孤儿。

边界（如实记录，见 docs/47 §1）：
- LLM 回答是固定 stub 文本，citations 期望为空；端到端覆盖的是
  「事件与投影持久化路径」，不是引用质量（引用不退化证据见 docs/31/43）；
- 空索引下 `PreparedChat.evidence_pack` 是 **0 item 的空 pack**——
  这是当前代码的真实行为（``hybrid_search`` 在空代上返回空 hits），
  本测试按实际结果断言并如实记录，不美化。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from sqlalchemy import delete, or_, select

from app.agents.gateway import LLMGateway, LLMResult
from app.ai.runtime import env_config
from app.core.db import SessionLocal
from app.harness.chat_ledger import CHAT_TARGET, chat_projection_target, chat_turn_events
from app.harness.ledger import ProjectionRegistry, chat_snapshot_fold
from app.harness.ledger_store import LedgerStore
from app.kb.retrieval import RetrievedChunk
from app.models.chat import Conversation, Message
from app.models.enums import IndexStatus, MessageRole
from app.models.index import IndexJob
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.services.chat import answer as chat_answer
from app.services.chat.answer import answer_question
from app.services.chat.prepare import _build_chat_evidence_pack
from app.schemas.chat import ChatRequest
from app.services.chat.types import PreparedChat

# 只 async 用例需要 session 级 loop（与 db_session / SessionLocal 同一循环）；
# 纯函数用例（A1/A2）保持同步，避免 asyncio mark 噪音警告。


# ------------------------------------------------------------------ helpers


def _query_key(snapshot_id: str, question: str) -> str:
    """镜像 ``prepare.py:343`` 的身份派生（``sha256(f"{snapshot_id}:{question}")[:16]``）。"""
    return hashlib.sha256(f"{snapshot_id}:{question}".encode("utf-8")).hexdigest()[:16]


class _FixedDateTime(datetime):
    """固定时刻的 datetime 子类。

    ``build_evidence_pack`` 的 ``created_at`` 缺省是 ``datetime.now(UTC)``
    （knowledge.py:187）——墙钟不参与 pack 身份派生。测试里把它替换成固定
    时刻，使两次 ``model_dump_json`` 可以全量逐字节相等；
    identity 断言本身不依赖该替换。
    """

    @classmethod
    def now(cls, tz=None):
        return datetime(2030, 1, 1, 12, 0, 0, tzinfo=UTC)


def _hit(
    content: str,
    path: str,
    start_line: int,
    end_line: int,
    *,
    score: float = 0.9,
    sources: tuple[str, ...] = ("vector",),
    content_hash: str = "",
    symbol_name: str | None = None,
) -> RetrievedChunk:
    """构造固定召回 hit；``content_hash`` 留空时走 prepare 的 resolver 兜底。"""
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        path=path,
        start_line=start_line,
        end_line=end_line,
        score=score,
        sources=list(sources),
        symbol_name=symbol_name,
        content=content,
        content_hash=content_hash,
    )


def _llm_result(content: str) -> LLMResult:
    return LLMResult(
        content=content, model="test-model", tokens_in=100, tokens_out=50
    )


def _stub_gateway(*, content: str) -> MagicMock:
    """与 tests/test_chat_contract.py 同款思路的 LLMGateway stub（复制，不 import
    其私有函数）。

    ``complete`` 每次返回一个固定文本；``answer_question`` 每轮都会新建
    gateway 实例，因此多轮内容区分放在 ``_wire_stub_llm`` 的共享队列里。
    aim 是工具循环默认关闭的 ``approval_mode="ask"`` 非流式主路径。
    """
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
    gateway.complete = AsyncMock(return_value=_llm_result(content))
    return gateway


async def _setup_active_index(db_session, workspace) -> uuid.UUID:
    """给 workspace 建 COMPLETED IndexJob 并设为活跃（复制自 test_chat_contract.py）。"""
    job = IndexJob(workspace_id=workspace.id, status=IndexStatus.COMPLETED.value)
    db_session.add(job)
    await db_session.flush()
    workspace.active_index_job_id = job.id
    await db_session.commit()
    return job.id


async def _delete_ledger_rows(db_session, conversation_id: uuid.UUID) -> None:
    """按 ``stream_id``（含同前缀 ``event_id``）删除本用例的 ledger 行。

    与 tests/test_harness_v2_chat_ledger_hook.py 的清理 / docs/43 口径一致：
    逐 stream 删除、commit，不做全表删除。
    """
    stream_id = str(conversation_id)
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


async def _delete_conversation_rows(db_session, conversation_id: uuid.UUID) -> None:
    """删除本用例的 messages / conversation 行（index_jobs / workspace 由
    ``workspace`` fixture 的 ondelete=CASCADE 收尾）。"""
    await db_session.execute(delete(Message).where(Message.conversation_id == conversation_id))
    await db_session.execute(delete(Conversation).where(Conversation.id == conversation_id))


def _normalized(value: Any) -> str:
    """JSON 规范化文本，吸收 JSON 往返的类型漂移（同 ledger_store 口径）。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


@pytest_asyncio.fixture(loop_scope="session")
async def ledger_stream(db_session) -> uuid.UUID:
    """A3 用例独占的 ledger ``stream_id``，yield 后按 stream 清两张表。"""
    value = uuid.uuid4()
    try:
        yield value
    finally:
        await _delete_ledger_rows(db_session, value)
        await db_session.commit()


# ------------------------------------------------- A. 重放一致性（纯函数）


def test_same_query_same_snapshot_replays_identical_pack(monkeypatch) -> None:
    """同一批固定 hits + 同 snapshot + 同 query → pack 逐字段与全量 JSON 相等。"""
    monkeypatch.setattr("app.harness.knowledge.datetime", _FixedDateTime)

    hits = [
        _hit(
            "def alpha():\n    return 1\n",
            "src/pkg/a.py",
            1,
            2,
            content_hash=hashlib.sha256(b"def alpha():\n    return 1\n").hexdigest(),
            score=0.91,
        ),
        # content_hash 留空 → 走 _fallback_artifact_hash 兜底路径
        _hit("class Beta:\n    pass\n", "src/pkg/b.py", 10, 11, score=0.77),
        _hit(
            "# gamma\nprint(3)\n",
            "src/pkg/c.py",
            5,
            6,
            score=0.55,
            sources=("keyword",),
            symbol_name="gamma",
        ),
    ]
    query = "alpha 在哪里定义"
    snapshot_id = "snap-replay-1"
    key = _query_key(snapshot_id, query)

    def build():
        return _build_chat_evidence_pack(
            hits,
            query_id=f"chat:{key}",
            pack_id=f"pack:{key}",
            snapshot_id=snapshot_id,
            query=query,
            top_k=8,
        )

    pack_a = build()
    pack_b = build()

    assert pack_a is not None and pack_b is not None
    assert pack_a.query_id == pack_b.query_id == f"chat:{key}"
    assert pack_a.pack_id == pack_b.pack_id == f"pack:{key}"
    assert pack_a.snapshot_id == pack_b.snapshot_id == snapshot_id
    assert len(pack_a.items) == len(pack_b.items) == 3
    assert not pack_a.truncated and not pack_b.truncated
    assert pack_a.token_estimate == pack_b.token_estimate

    for item_a, item_b in zip(pack_a.items, pack_b.items, strict=True):
        assert item_a.content_hash == item_b.content_hash
        assert item_a.content_hash == hashlib.sha256(item_a.text.encode("utf-8")).hexdigest()
        assert item_a.citation == item_b.citation
        assert item_a.evidence_id == item_b.evidence_id
        assert item_a.text == item_b.text

    # content_hash 缺/空的 hit：artifact_hash 由 _fallback_artifact_hash
    # 用 sha256(正文) 补齐（prepare.py:107-115）
    fallback_item = pack_a.items[1]
    assert fallback_item.citation.artifact_hash == hashlib.sha256(
        hits[1].content.encode("utf-8")
    ).hexdigest()

    # created_at 已被 monkeypatch 固定：两次 model_dump_json 全量相等
    assert pack_a.created_at.isoformat() == "2030-01-01T12:00:00+00:00"
    assert pack_a.model_dump_json() == pack_b.model_dump_json()


def test_different_query_changes_identity() -> None:
    """不同 query / 不同 snapshot → 派生键与 pack 身份都不同。"""
    hits = [
        _hit(
            "def alpha():\n    return 1\n",
            "src/pkg/a.py",
            1,
            2,
            content_hash=hashlib.sha256(b"def alpha():\n    return 1\n").hexdigest(),
        ),
    ]

    key_base = _query_key("snap-1", "查询甲")
    key_other_query = _query_key("snap-1", "查询乙")
    key_other_snapshot = _query_key("snap-2", "查询甲")
    assert key_base != key_other_query
    assert key_base != key_other_snapshot

    def build(snapshot_id: str, query: str):
        key = _query_key(snapshot_id, query)
        pack = _build_chat_evidence_pack(
            hits,
            query_id=f"chat:{key}",
            pack_id=f"pack:{key}",
            snapshot_id=snapshot_id,
            query=query,
            top_k=8,
        )
        assert pack is not None
        return pack

    base = build("snap-1", "查询甲")
    other_query = build("snap-1", "查询乙")
    other_snapshot = build("snap-2", "查询甲")

    assert other_query.query_id != base.query_id
    assert other_query.pack_id != base.pack_id
    assert other_query.snapshot_id == base.snapshot_id == "snap-1"

    assert other_snapshot.query_id != base.query_id
    assert other_snapshot.pack_id != base.pack_id
    assert other_snapshot.snapshot_id == "snap-2"

    assert (base.query_id, base.pack_id) == (f"chat:{key_base}", f"pack:{key_base}")


# --------------------------------------- A3. 投影重放（真实 PG，唯一 stream）


@pytest.mark.asyncio(loop_scope="session")
async def test_pack_replay_matches_projection_rebuild(
    db_session, ledger_stream
) -> None:
    """写 4 条事件（2 轮 chat_turn）→ put_projection → 校验一致 → 重放重建一致。"""
    registry = ProjectionRegistry()
    registry.register(CHAT_TARGET, chat_snapshot_fold)
    store = LedgerStore(db_session)
    stream_id = str(ledger_stream)
    workspace_id = str(uuid.uuid4())

    turn_one = chat_turn_events(
        session_id=stream_id,
        workspace_id=workspace_id,
        question="问题一",
        answer="回答一",
    )
    turn_two = chat_turn_events(
        session_id=stream_id,
        workspace_id=workspace_id,
        question="问题二",
        answer="回答二",
        seq_start=3,
    )
    events = turn_one + turn_two
    assert [event.seq for event in events] == [1, 2, 3, 4]
    for event in events:
        await store.append(event)

    window = await store.window(stream_id)
    # window 全量有序（ledger_store.py 按 seq 升序）：这是重放不重装的前提
    assert [event.seq for event in window] == [1, 2, 3, 4]

    snapshot = registry.replay(CHAT_TARGET, window)
    assert len(snapshot["messages"]) == 4
    assert snapshot["last_seq"] == 4
    await store.put_projection(
        stream_id, CHAT_TARGET, last_seq=window[-1].seq, snapshot=snapshot
    )

    # 重放结果与已存快照一致
    assert (
        await store.verify_projection_consistency(stream_id, CHAT_TARGET, registry)
        is True
    )

    stored = await store.get_projection(stream_id, CHAT_TARGET)
    assert stored is not None
    rebuilt = await store.rebuild_projection(stream_id, CHAT_TARGET, registry)

    # 逐字段一致（直接相等 + JSON 规范化双口径）
    assert _normalized(rebuilt) == _normalized(stored["snapshot"])
    assert rebuilt["last_seq"] == stored["last_seq"] == 4
    stored_after = await store.get_projection(stream_id, CHAT_TARGET)
    assert stored_after is not None
    assert stored_after["last_seq"] == 4

    # 乱序输入也能重放出同一状态：registry.replay 按 seq 排序（ledger.py:103）
    replayed_reversed = registry.replay(CHAT_TARGET, list(reversed(window)))
    assert _normalized(replayed_reversed) == _normalized(rebuilt)

    await db_session.commit()


# ------------------------------------------- B. 真实 /chat 端到端（stub LLM）


def _wire_stub_llm(monkeypatch, contents: list[str], captured: dict[str, Any]) -> None:
    """把 stub gateway 装进 ``answer_question`` 的真实主流程。

    - 替换 ``app.services.chat.answer.LLMGateway``（contract 同款手法，
      不 import 该测试文件私有函数，stub 实现复制粘贴）；
    - 包装 ``prepare_chat`` 以捕获真实 ``PreparedChat``（包装不改任何写入
      行为，只透传返回值；调用前先保存原函数引用避免递归）。

    测试用例在 finally 里调用 ``monkeypatch.undo()`` 恢复真实实现。
    """
    original_prepare = chat_answer.prepare_chat
    # answer_question 每轮都新建 gateway；跨轮内容用共享队列逐次弹出
    #（队列耗尽后重复最后一个，避免意外第三次调用时 StopIteration）。
    remaining = list(contents)

    async def _capture_prepare(db, ws, payload):
        prepared = await original_prepare(db, ws, payload)
        captured["prepared"] = prepared
        return prepared

    def _gateway_factory():
        content = remaining.pop(0) if len(remaining) > 1 else remaining[0] if remaining else ""
        return _stub_gateway(content=content)

    monkeypatch.setattr(chat_answer, "LLMGateway", _gateway_factory)
    monkeypatch.setattr(chat_answer, "prepare_chat", _capture_prepare)


async def _read_stream_from_new_session(
    conversation_id: uuid.UUID,
) -> dict[str, Any]:
    """开**新 DatabaseSession** 读回 ledger 事件 / chat 投影 / messages 行。

    上一轮 ``record_turn_safely(commit=True)`` 与 ``_save_assistant`` 均已独立
    提交；这里关闭读取会话才比对，是「真实请求已持久化、跨 session 可见」
    的最终证据。
    """
    stream_id = str(conversation_id)
    async with SessionLocal() as reader:
        store = LedgerStore(reader)
        window = await store.window(stream_id)
        events = [
            {
                "seq": event.seq,
                "type": event.type,
                "payload": dict(event.payload),
                "model_visible": event.model_visible,
                "snapshot_id": event.snapshot_id,
                "workspace_id": event.workspace_id,
            }
            for event in window
        ]
        projection = await store.get_projection(stream_id, chat_projection_target())
        projection_out: dict[str, Any] | None = None
        if projection is not None:
            projection_out = {
                "last_seq": projection["last_seq"],
                "schema_version": projection["schema_version"],
                "snapshot": projection["snapshot"],
            }
        rows = list(
            (
                await reader.execute(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at, Message.id)
                )
            ).scalars()
        )
        messages = [
            {"role": row.role, "content": row.content, "id": str(row.id)}
            for row in rows
        ]
        conversation = await reader.get(Conversation, conversation_id)
    return {
        "events": events,
        "projection": projection_out,
        "messages": messages,
        "conversation_exists": conversation is not None,
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_e2e_persists_ledger_events_and_projection(
    db_session, workspace, monkeypatch
) -> None:
    """真实跑一轮（LLM stub）：ledger 2 条事件 + chat 投影 + 跨 session 读回。"""
    await _setup_active_index(db_session, workspace)
    question = "端到端测试问题"
    stub_content = "端到端固定回答内容，stub LLM 的确定输出"
    captured: dict[str, Any] = {}
    _wire_stub_llm(monkeypatch, [stub_content], captured)

    result: Any = None
    conv_id: uuid.UUID | None = None
    try:
        result = await answer_question(
            db_session, workspace, ChatRequest(message=question)
        )
        conv_id = result.conversation_id
        persisted = await _read_stream_from_new_session(conv_id)
    finally:
        # 失败也清理：ledger 两张表 + conversation 半截行；stub 由
        # monkeypatch fixture 的 teardown 自动 undo，这里提前恢复。
        monkeypatch.undo()
        if conv_id is not None:
            await _delete_ledger_rows(db_session, conv_id)
            await _delete_conversation_rows(db_session, conv_id)
        await db_session.commit()

    assert result is not None

    # ---- 回答本身：stub 内容进入 ChatResponse；citations 为空（如实边界）
    assert stub_content in result.content
    assert result.citations == []

    # ---- ledger：该 stream 恰好 2 条事件（user/message + assistant/message）
    events = persisted["events"]
    assert [event["seq"] for event in events] == [1, 2]
    assert [event["type"] for event in events] == [
        "user/message",
        "assistant/message",
    ]
    assert all(event["model_visible"] for event in events)
    assert [event["payload"]["text"] for event in events] == [
        question,
        result.content,
    ]
    assert all(
        event["snapshot_id"] == str(workspace.active_index_job_id) for event in events
    )

    # ---- chat 投影：last_seq==2，messages 2 条、类型正确
    projection = persisted["projection"]
    assert projection is not None
    assert projection["last_seq"] == 2
    messages = projection["snapshot"]["messages"]
    assert len(messages) == 2
    assert [message["type"] for message in messages] == [
        "user/message",
        "assistant/message",
    ]
    assert [message["payload"]["text"] for message in messages] == [
        question,
        result.content,
    ]

    # ---- 跨 session 读回的最终证据：conversation 与 2 条 messages 真实可见
    assert persisted["conversation_exists"] is True
    assert len(persisted["messages"]) == 2
    assert {row["role"] for row in persisted["messages"]} == {
        MessageRole.USER.value,
        MessageRole.ASSISTANT.value,
    }

    # ---- PreparedChat.evidence_pack（捕获自真实 prepare_chat）
    prepared: PreparedChat | None = captured.get("prepared")
    assert prepared is not None
    assert prepared.evidence_pack is not None
    pack = prepared.evidence_pack
    assert pack.snapshot_id == str(workspace.active_index_job_id)
    key = _query_key(str(workspace.active_index_job_id), prepared.question)
    assert (pack.query_id, pack.pack_id) == (f"chat:{key}", f"pack:{key}")
    # 空索引的实际行为：hybrid_search 返回空 hits → 0 item 的空 pack。
    # 这是路径覆盖而非引用质量证据，docs/47 §4 如实记录。
    assert pack.items == []


@pytest.mark.asyncio(loop_scope="session")
async def test_chat_e2e_second_turn_appends(
    db_session, workspace, monkeypatch
) -> None:
    """同会话第二轮：事件变 4 条、chat 投影 last_seq==4。"""
    await _setup_active_index(db_session, workspace)
    first_stub = "第一轮的固定 stub 回答"
    second_stub = "第二轮的固定 stub 回答"
    captured: dict[str, Any] = {}
    _wire_stub_llm(monkeypatch, [first_stub, second_stub], captured)

    first: Any = None
    second: Any = None
    conv_id: uuid.UUID | None = None
    try:
        first = await answer_question(
            db_session, workspace, ChatRequest(message="第一轮问题")
        )
        conv_id = first.conversation_id
        second = await answer_question(
            db_session,
            workspace,
            ChatRequest(message="第二轮问题", conversation_id=conv_id),
        )
        persisted = await _read_stream_from_new_session(conv_id)
    finally:
        monkeypatch.undo()
        if conv_id is not None:
            await _delete_ledger_rows(db_session, conv_id)
            await _delete_conversation_rows(db_session, conv_id)
        await db_session.commit()

    assert first is not None and second is not None
    assert second.conversation_id == conv_id
    assert first_stub in first.content
    assert second_stub in second.content

    events = persisted["events"]
    assert [event["seq"] for event in events] == [1, 2, 3, 4]
    assert [event["type"] for event in events] == [
        "user/message",
        "assistant/message",
        "user/message",
        "assistant/message",
    ]
    assert all(event["model_visible"] for event in events)
    assert [event["payload"]["text"] for event in events] == [
        "第一轮问题",
        first.content,
        "第二轮问题",
        second.content,
    ]

    projection = persisted["projection"]
    assert projection is not None
    assert projection["last_seq"] == 4
    messages = projection["snapshot"]["messages"]
    assert len(messages) == 4
    assert [message["type"] for message in messages] == [
        "user/message",
        "assistant/message",
        "user/message",
        "assistant/message",
    ]

    # 跨 session：conversation 与 4 条 messages 真实可见
    assert persisted["conversation_exists"] is True
    assert len(persisted["messages"]) == 4
    roles = [row["role"] for row in persisted["messages"]]
    assert roles.count(MessageRole.USER.value) == 2
    assert roles.count(MessageRole.ASSISTANT.value) == 2

    # 两轮都构造了绑定活动代的 pack（第二轮 capturing 记录最后一轮）
    prepared: PreparedChat | None = captured.get("prepared")
    assert prepared is not None
    assert prepared.evidence_pack is not None
    assert prepared.evidence_pack.snapshot_id == str(workspace.active_index_job_id)

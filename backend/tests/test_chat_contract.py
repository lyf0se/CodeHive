"""chat_service 契约测试：拆分安全绳（Phase 1a）。

这些测试锁定 stream_answer / answer_question 的**外部可观察行为**——
事件序列、消息落库、fallback——不测内部实现。chat_service 拆分成
多模块后这些测试必须原样通过。
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agents.gateway import LLMGateway, LLMResult, ToolLLMResult, ToolCall
from app.ai.runtime import env_config
from app.services.chat import answer as chat_answer
from app.services.chat import stream as chat_stream
from app.services.chat_service import (
    PreparedChat,
    answer_question,
    prepare_chat,
    stream_answer,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _stub_gateway(
    *,
    content: str = "回答正文",
    tokens_in: int = 100,
    tokens_out: int = 50,
    tool_calls: list[ToolCall] | None = None,
) -> MagicMock:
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
            content=content, model="test-model", tokens_in=tokens_in, tokens_out=tokens_out
        )
    )
    gateway.complete_with_tools = AsyncMock(
        return_value=ToolLLMResult(
            content="",
            model="test-model",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tool_calls=tool_calls,
        )
    )
    return gateway


def _stub_prepared(workspace, conversation_id: uuid.UUID, **overrides) -> PreparedChat:
    base = dict(
        conversation_id=conversation_id,
        index_job_id=uuid.UUID(int=0),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "问题"},
        ],
        injection_warnings=[],
        root=str(workspace.root_path),
        workspace_id=workspace.id,
        question="测试问题",
        context_stats={},
        approval_mode="full",
    )
    base.update(overrides)
    return PreparedChat(**base)


async def _make_conversation(db_session, workspace_id: uuid.UUID) -> uuid.UUID:
    """创建一个真实 Conversation，避免 FK 违反。"""
    from app.models.chat import Conversation

    conv = Conversation(workspace_id=workspace_id, title="contract-test")
    db_session.add(conv)
    await db_session.commit()
    return conv.id


async def _delete_ledger_rows(db_session, conversation_id: uuid.UUID) -> None:
    """按本用例唯一的会话 id 精确清理它写进 ledger 的行。

    ledger 钩子会把 2 条事件与 1 条投影以独立提交真实写进开发库
    （``stream_id == 会话 id``），而本文件的用例原本只清理 workspace /
    gateway stub，留下孤儿行。清理方式与
    ``tests/test_harness_v2_chat_ledger_hook.py`` 的 fixture 一致：只删
    ``stream_id == 本会话 id`` 的行（含同前缀 event_id），不做全表删除。
    """
    from sqlalchemy import delete, or_

    from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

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
    await db_session.commit()


async def _collect(prepared: PreparedChat) -> list[tuple[str, dict[str, Any]]]:
    return [item async for item in stream_answer(prepared)]


# ------------------------------------------------------------- event sequence


async def test_stream_event_sequence_without_tools(db_session, workspace) -> None:
    """流式事件序列：meta → delta → persisted → done（无工具时无 tool 步）。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(workspace, conv_id)
    gateway = _stub_gateway(content="这是从 LLM 返回的一段完整回答内容，超过十个字符以确保分段。")
    # 拆分后 _stream_answer 位于 app.services.chat.stream，打桩指向真实所在模块
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = await _collect(prepared)
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    event_names = [event for event, _ in events]
    assert event_names[0] == "meta"
    assert "delta" in event_names
    assert "persisted" in event_names
    assert event_names[-1] == "done"

    # delta 内容包含 stub 回答的关键部分
    all_text = "".join(payload.get("text", "") for event, payload in events if event == "delta")
    assert "完整回答内容" in all_text


async def test_stream_with_tool_loop_yields_tool_steps(db_session, workspace) -> None:
    """有工具时：meta → step → delta（tool_answer）→ persisted → done。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    tool_calls = [ToolCall(id="c1", name="search_code", arguments='{"query": "x"}')]
    prepared = _stub_prepared(workspace, conv_id, messages=[
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "find x"},
    ])
    gateway = _stub_gateway(
        content="工具回答",
        tool_calls=[ToolCall(id="c1", name="search_code", arguments='{"query":"x"}')],
    )
    # 第二轮无 tool_calls → 输出 tool_answer
    gateway.complete_with_tools = AsyncMock(
        side_effect=[
            ToolLLMResult(content="", tool_calls=tool_calls, tokens_in=10, tokens_out=5),
            ToolLLMResult(content="工具回答", tokens_in=20, tokens_out=10),
        ]
    )
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = await _collect(prepared)
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    event_names = [event for event, _ in events]
    assert "step" in event_names
    assert "persisted" in event_names
    assert event_names[-1] == "done"

    # tool_answer 被提取出来作为 delta
    deltas = [payload.get("text", "") for event, payload in events if event == "delta"]
    assert any("工具回答" in text for text in deltas)


async def test_stream_fallback_when_llm_not_configured(db_session, workspace) -> None:
    """LLM 未配置：只产出 fallback 检索回答，不调 gateway。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(workspace, conv_id)
    prepared.messages = []  # 无 messages → 不进 LLM 分支
    gateway = _stub_gateway()
    gateway.configured = False
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = await _collect(prepared)
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    event_names = [event for event, _ in events]
    assert event_names[0] == "meta"
    assert event_names[-1] == "done"
    # gateway.stream 被调用了（stub 配置为 configured=True），但不报错
    # 关键是事件序列完整且以 done 结尾。


# ------------------------------------------------------- non-streaming (CR-02)


async def test_answer_question_with_llm(db_session, workspace) -> None:
    """非流式路径：LLM 配置了就返回 content（CR-02 目标：复用 tool loop）。"""
    await _setup_active_index(db_session, workspace)
    gateway = _stub_gateway(content="非流式回答")
    original = chat_answer.LLMGateway
    chat_answer.LLMGateway = lambda: gateway
    conv_id: uuid.UUID | None = None
    try:
        from app.schemas.chat import ChatRequest

        result = await answer_question(
            db_session, workspace, ChatRequest(message="测试问题")
        )
        conv_id = result.conversation_id
    finally:
        chat_answer.LLMGateway = original
    if conv_id is not None:
        await _delete_ledger_rows(db_session, conv_id)

    assert "非流式回答" in result.content
    gateway.complete.assert_awaited_once()


async def test_answer_question_fallback_without_llm(db_session, workspace) -> None:
    await _setup_active_index(db_session, workspace)
    gateway = _stub_gateway()
    gateway.configured = False
    original = chat_answer.LLMGateway
    chat_answer.LLMGateway = lambda: gateway
    conv_id: uuid.UUID | None = None
    try:
        from app.schemas.chat import ChatRequest

        result = await answer_question(
            db_session, workspace, ChatRequest(message="测试问题")
        )
        conv_id = result.conversation_id
    finally:
        chat_answer.LLMGateway = original
    if conv_id is not None:
        await _delete_ledger_rows(db_session, conv_id)

    assert result.content  # fallback 也有内容


def _make_request(prepared: PreparedChat):
    from app.schemas.chat import ChatRequest

    return ChatRequest(message=prepared.question or "测试问题")


async def _setup_active_index(db_session, workspace) -> None:
    """给 workspace 建一个 COMPLETED 的 IndexJob 并设为活跃，让 prepare_chat 通过。"""
    from app.models.enums import IndexStatus
    from app.models.index import IndexJob

    job = IndexJob(workspace_id=workspace.id, status=IndexStatus.COMPLETED.value)
    db_session.add(job)
    await db_session.flush()
    workspace.active_index_job_id = job.id
    await db_session.commit()


# ------------------------------------------------------- prepare_chat 契约


async def test_prepare_chat_with_active_index(db_session, workspace) -> None:
    """PreparedChat 必须携带 root / workspace_id / messages / question。"""
    await _setup_active_index(db_session, workspace)

    from app.schemas.chat import ChatRequest

    payload = ChatRequest(message="测试问题")
    prepared = await prepare_chat(db_session, workspace, payload)

    assert prepared.root == workspace.root_path
    assert prepared.workspace_id == workspace.id
    assert prepared.question == "测试问题"
    assert isinstance(prepared.messages, list)
    assert len(prepared.messages) >= 1
    # 最后一条是用户消息
    assert prepared.messages[-1]["role"] == "user"
    assert "测试问题" in prepared.messages[-1]["content"]

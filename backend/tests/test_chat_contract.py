"""chat_service 契约测试：锁定 stream_answer / answer_question 的外部可观察行为。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.bridge import chat_adapter
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.services.chat_service import (
    PreparedChat,
    answer_question,
    prepare_chat,
    stream_answer,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _StubProvider(ModelProvider):
    def __init__(
        self,
        *,
        turns: list[AgentMessage] | None = None,
        configured: bool = True,
    ) -> None:
        self._turns = list(turns or [])
        self._configured = configured
        self.call_count = 0

    @property
    def configured(self) -> bool:
        return self._configured

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
    ) -> AsyncIterator[StreamEvent]:
        self.call_count += 1
        msg = self._turns.pop(0) if self._turns else AgentMessage.assistant(text="回答正文")
        yield StreamStart(model="test-model")
        txt = msg.text_content()
        if txt:
            mid = max(1, len(txt) // 2)
            yield TextDelta(delta=txt[:mid])
            if txt[mid:]:
                yield TextDelta(delta=txt[mid:])
        yield StreamEnd(
            message=msg,
            usage=Usage(input_tokens=100, output_tokens=50),
            model="test-model",
        )


def _stub_prepared(workspace, conversation_id: uuid.UUID, **overrides) -> PreparedChat:
    base = dict(
        conversation_id=conversation_id,
        index_job_id=None,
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
    from app.models.chat import Conversation

    conv = Conversation(workspace_id=workspace_id, title="contract-test")
    db_session.add(conv)
    await db_session.commit()
    return conv.id


async def _collect(prepared: PreparedChat) -> list[tuple[str, dict[str, Any]]]:
    return [item async for item in stream_answer(prepared)]


async def test_stream_event_sequence_without_tools(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """流式事件序列：meta → delta → persisted → done（无工具时无 step）。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(workspace, conv_id)
    provider = _StubProvider(
        turns=[
            AgentMessage.assistant(
                text="这是从 LLM 返回的一段完整回答内容，超过十个字符以确保分段。"
            )
        ]
    )
    monkeypatch.setattr(chat_adapter, "HttpModelProvider", lambda: provider)

    events = await _collect(prepared)
    event_names = [event for event, _ in events]
    assert event_names[0] == "meta"
    assert "delta" in event_names
    assert "persisted" in event_names
    assert event_names[-1] == "done"

    all_text = "".join(payload.get("text", "") for event, payload in events if event == "delta")
    assert "完整回答内容" in all_text


async def test_stream_with_tool_loop_yields_tool_steps(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有工具时：meta → step → delta → persisted → done。"""
    sample = Path(workspace.root_path) / "demo.txt"
    sample.write_text("hello contract\n", encoding="utf-8")

    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(
        workspace,
        conv_id,
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "read demo.txt"},
        ],
    )
    provider = _StubProvider(
        turns=[
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="c1", name="read_file", arguments={"path": "demo.txt"})
                ]
            ),
            AgentMessage.assistant(text="工具回答"),
        ]
    )
    monkeypatch.setattr(chat_adapter, "HttpModelProvider", lambda: provider)

    events = await _collect(prepared)
    event_names = [event for event, _ in events]
    assert "step" in event_names
    assert "persisted" in event_names
    assert event_names[-1] == "done"

    deltas = [payload.get("text", "") for event, payload in events if event == "delta"]
    assert "工具回答" in "".join(deltas)


async def test_stream_fallback_when_llm_not_configured(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LLM 未配置：只产出 fallback 检索回答，不调模型。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(workspace, conv_id)
    provider = _StubProvider(configured=False)
    monkeypatch.setattr(chat_adapter, "HttpModelProvider", lambda: provider)

    events = await _collect(prepared)
    event_names = [event for event, _ in events]
    assert event_names[0] == "meta"
    assert event_names[-1] == "done"
    assert provider.call_count == 0


async def test_answer_question_with_llm(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非流式路径：LLM 配置了就返回 content。"""
    await _setup_active_index(db_session, workspace)
    provider = _StubProvider(turns=[AgentMessage.assistant(text="非流式回答")])
    monkeypatch.setattr(chat_adapter, "HttpModelProvider", lambda: provider)

    from app.schemas.chat import ChatRequest

    result = await answer_question(db_session, workspace, ChatRequest(message="测试问题"))
    assert "非流式回答" in result.content
    assert provider.call_count == 1


async def test_answer_question_fallback_without_llm(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _setup_active_index(db_session, workspace)
    provider = _StubProvider(configured=False)
    monkeypatch.setattr(chat_adapter, "HttpModelProvider", lambda: provider)

    from app.schemas.chat import ChatRequest

    result = await answer_question(db_session, workspace, ChatRequest(message="测试问题"))
    assert result.content
    assert provider.call_count == 0


async def _setup_active_index(db_session, workspace) -> None:
    from app.models.enums import IndexStatus
    from app.models.index import IndexJob

    job = IndexJob(workspace_id=workspace.id, status=IndexStatus.COMPLETED.value)
    db_session.add(job)
    await db_session.flush()
    workspace.active_index_job_id = job.id
    await db_session.commit()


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
    assert prepared.messages[-1]["role"] == "user"

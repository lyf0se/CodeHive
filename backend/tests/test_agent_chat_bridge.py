"""聊天桥接、后台 SessionRunner 断线续传、UIBridge 实时弹卡与只读投影测试。"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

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
from app.agent.bridge.chat_adapter import stream_chat_events
from app.agent.bridge.session_runner import (
    abort_run,
    clear_runs,
    get_or_start_run,
    steer_run,
    subscribe_run,
)
from app.agent.agent import AgentRuntime
from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext, ToolCallDecision
from app.agent.extensions.ui_bridge import UIBridge
from app.agent.session.store import JsonlSessionStore
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.services.chat.types import PreparedChat


class _MockBridgeProvider(ModelProvider):
    def __init__(self, turns: list[AgentMessage]) -> None:
        self._turns = list(turns)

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
        msg = self._turns.pop(0) if self._turns else AgentMessage.assistant(text="完成")
        yield StreamStart(model="mock")
        if msg.text_content():
            yield TextDelta(delta=msg.text_content())
        yield StreamEnd(message=msg, usage=Usage(input_tokens=20, output_tokens=10), model="mock")


class _ApprovalGuardExtension(Extension):
    name = "approval_guard"

    def setup(self, api: ExtensionAPI) -> None:
        async def _guard(call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
            if call.name == "bash":
                decision = await ctx.ui.request(
                    "approval",
                    {"tool": call.name, "args": str(call.arguments)},
                    conversation_id=ctx.conversation_id,
                    workspace_id=ctx.workspace_id,
                )
                if not decision or not decision.get("approved"):
                    return ToolCallDecision(block=True, reason="user rejected")
            return ToolCallDecision(block=False)

        api.on("tool_call", _guard)


def _dummy_prepared(root: Path, conv_id: uuid.UUID) -> PreparedChat:
    return PreparedChat(
        conversation_id=conv_id,
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "SYS"},
            {"role": "user", "content": "帮我跑检查"},
        ],
        injection_warnings=[],
        root=str(root),
        workspace_id=uuid.uuid4(),
        question="帮我跑检查",
    )


@pytest.mark.asyncio
async def test_stream_chat_events_emits_approval_without_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _fake_save_assistant(*_args: Any, **_kwargs: Any) -> Any:
        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save_assistant)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())

    conv_id = uuid.uuid4()
    prepared = _dummy_prepared(tmp_path, conv_id)
    bridge = UIBridge()

    async def _bash_exec(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "returncode": 0, "output": "passed"})

    registry = ToolRegistry(
        [ToolDefinition("bash", "run", {"type": "object"}, _bash_exec, read_only=False)]
    )
    provider = _MockBridgeProvider(
        [
            AgentMessage.assistant(tool_calls=[ToolCallBlock(id="t1", name="bash", arguments={"command": "pytest"})]),
            AgentMessage.assistant(text="测试全部通过"),
        ]
    )
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=JsonlSessionStore(tmp_path / "sess.jsonl", session_id=str(conv_id)),
        registry=registry,
        extensions=[_ApprovalGuardExtension()],
        system_prompt="SYS",
        conversation_id=str(conv_id),
        ui_bridge=bridge,
    )

    events: list[tuple[str, dict[str, Any]]] = []
    async for ev_name, payload in stream_chat_events(prepared, runtime=runtime, provider=provider):
        events.append((ev_name, payload))
        if ev_name == "approval":
            # 收到审批卡后立即放行，验证不会发生生成器阻塞死锁
            assert bridge.resolve(payload["id"], approved=True) is True

    names = [n for n, _ in events]
    assert "meta" in names
    assert "approval" in names
    assert "persisted" in names
    assert "done" in names
    done_payload = [p for n, p in events if n == "done"][0]
    assert done_payload["content"] == "测试全部通过"


@pytest.mark.asyncio
async def test_session_runner_reconnect_and_steer_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_runs()
    conv_id = uuid.uuid4()
    prepared = _dummy_prepared(tmp_path, conv_id)

    async def _fake_stream(prep: PreparedChat, *, runtime: Any = None):
        yield "meta", {"conversation_id": str(prep.conversation_id)}
        yield "delta", {"text": "第1段 "}
        await asyncio.sleep(0.05)
        yield "delta", {"text": "第2段"}
        yield "done", {"conversation_id": str(prep.conversation_id), "content": "第1段 第2段"}

    monkeypatch.setattr("app.agent.bridge.session_runner.stream_chat_events", _fake_stream)

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=_MockBridgeProvider([]),
        conversation_id=str(conv_id),
    )
    run = await get_or_start_run(prepared, runtime=runtime)
    assert steer_run(str(conv_id), "中途插话") is True

    first_batch: list[tuple[int, str, dict[str, Any]]] = []
    async for seq, ev, data in subscribe_run(run):
        first_batch.append((seq, ev, data))
        if ev == "delta":
            break

    last_seq = first_batch[-1][0]
    replayed = [item async for item in subscribe_run(run, last_event_id=last_seq)]
    assert all(seq > last_seq for seq, _ev, _data in replayed)
    assert replayed[-1][1] == "done"

    # 运行已结束时 abort 返回 False
    assert await abort_run(str(conv_id)) is False
    clear_runs()

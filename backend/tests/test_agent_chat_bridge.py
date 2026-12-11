"""聊天桥接、后台 SessionRunner 断线续传、UIBridge 实时弹卡与只读投影测试。"""

from __future__ import annotations

import asyncio
import json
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
    ThinkingDelta,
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
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="t1", name="bash", arguments={"command": "pytest"})]
            ),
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


@pytest.mark.asyncio
async def test_stream_chat_events_interleaves_steps_and_promotes_tool_preface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_saved: dict[str, Any] = {}

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    async def _fake_save_assistant(*_args: Any, **kwargs: Any) -> Any:
        captured_saved["steps"] = kwargs.get("steps")
        captured_saved["content"] = _args[2] if len(_args) > 2 else ""

        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save_assistant)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())

    async def _echo_exec(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "output": "详细输出内容 line1\nline2"})

    registry = ToolRegistry(
        [ToolDefinition("read_file", "read", {"type": "object"}, _echo_exec, read_only=True)]
    )
    provider = _MockBridgeProvider(
        [
            AgentMessage.assistant(
                text="先读一下入口文件。",
                tool_calls=[ToolCallBlock(id="t1", name="read_file", arguments={"path": "app.py"})],
            ),
            AgentMessage.assistant(text="这是最终总结。"),
        ]
    )
    conv_id = uuid.uuid4()
    prepared = _dummy_prepared(tmp_path, conv_id)
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=JsonlSessionStore(tmp_path / "sess2.jsonl", session_id=str(conv_id)),
        registry=registry,
        conversation_id=str(conv_id),
    )

    events = [
        item async for item in stream_chat_events(prepared, runtime=runtime, provider=provider)
    ]
    promote_events = [p for n, p in events if n == "part" and p.get("kind") == "promote_text"]
    assert promote_events and promote_events[0]["text"] == "先读一下入口文件。"
    tool_end_events = [p for n, p in events if n == "step" and p.get("status") == "done"]
    assert tool_end_events and "详细输出内容" in tool_end_events[0].get("output", "")

    done_payload = [p for n, p in events if n == "done"][0]
    assert done_payload["content"] == "这是最终总结。"
    assert [s["kind"] if "kind" in s else s["tool"] for s in captured_saved["steps"]] == [
        "text",
        "read_file",
    ]


@pytest.mark.asyncio
async def test_stream_chat_events_does_not_persist_discarded_attempt_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-4：可恢复 length 重试时，失败尝试的 think/note 不进入落库 steps。"""
    captured_saved: dict[str, Any] = {}

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    async def _fake_save_assistant(*_args: Any, **kwargs: Any) -> Any:
        captured_saved["steps"] = kwargs.get("steps")

        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save_assistant)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())

    class _RecoveryProvider(ModelProvider):
        """首轮可恢复 length 截断（思考 + 正文 + 残缺工具调用），重试后成功。"""

        def __init__(self) -> None:
            self.calls = 0

        async def stream(
            self,
            messages: Sequence[LLMMessage],
            **_kwargs: Any,
        ) -> AsyncIterator[StreamEvent]:
            self.calls += 1
            yield StreamStart(model="mock")
            if self.calls == 1:
                yield ThinkingDelta(delta="DISCARDED_THINKING")
                yield TextDelta(delta="DISCARDED_TEXT")
                yield StreamEnd(
                    message=AgentMessage.assistant(
                        text="DISCARDED_TEXT",
                        thinking="DISCARDED_THINKING",
                        tool_calls=[
                            ToolCallBlock(
                                id="truncated-call",
                                name="read_file",
                                arguments={"path": "a.py"},
                            )
                        ],
                    ),
                    usage=Usage(input_tokens=10, output_tokens=3),
                    stop_reason="length",
                    model="mock",
                )
                return
            yield ThinkingDelta(delta="GOOD_THINKING")
            yield TextDelta(delta="重试后的完整回答")
            yield StreamEnd(
                message=AgentMessage.assistant(
                    text="重试后的完整回答",
                    thinking="GOOD_THINKING",
                ),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="stop",
                model="mock",
            )

    provider = _RecoveryProvider()
    conv_id = uuid.uuid4()
    prepared = _dummy_prepared(tmp_path, conv_id)
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=JsonlSessionStore(tmp_path / "sess_recovery.jsonl", session_id=str(conv_id)),
        registry=ToolRegistry(),
        conversation_id=str(conv_id),
    )

    events = [
        item async for item in stream_chat_events(prepared, runtime=runtime, provider=provider)
    ]

    assert provider.calls == 2
    names = [name for name, _payload in events]
    assert "retry" in names
    persisted_steps = captured_saved["steps"]
    serialized_steps = json.dumps(persisted_steps, ensure_ascii=False)
    # 失败尝试的思考/过渡正文不得作为 think-/note- 步骤落库。
    assert "DISCARDED_THINKING" not in serialized_steps
    assert "DISCARDED_TEXT" not in serialized_steps
    assert any(step.get("text") == "GOOD_THINKING" for step in persisted_steps)
    done_payload = [p for n, p in events if n == "done"][0]
    assert done_payload["content"] == "重试后的完整回答"


@pytest.mark.asyncio
async def test_stream_chat_events_preserves_answer_on_internal_followup_soft_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内部续轮（如 soft_verify_gate）再调工具时，上一轮已生成的主回答必须归档保留，不得清空丢失。"""
    captured_saved: dict[str, Any] = {}

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    async def _fake_save_assistant(*_args: Any, **kwargs: Any) -> Any:
        captured_saved["content"] = kwargs.get("content")
        captured_saved["steps"] = kwargs.get("steps")

        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save_assistant)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())

    class _SoftGateOnceExtension(Extension):
        name = "soft_gate_once"

        def setup(self, api: ExtensionAPI) -> None:
            async def _on_turn_end(_msgs: list[AgentMessage], ctx: ExtensionContext) -> None:
                if not ctx.state.get("emitted") and ctx.queue_follow_up is not None:
                    ctx.state["emitted"] = True
                    ctx.queue_follow_up(
                        AgentMessage.reminder("请补跑交付前验证", source="soft_verify_gate")
                    )

            api.on("turn_end", _on_turn_end)

    async def _echo_exec(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "tests": []})

    registry = ToolRegistry(
        [
            ToolDefinition(
                "find_affected_tests", "find", {"type": "object"}, _echo_exec, read_only=True
            )
        ]
    )
    provider = _MockBridgeProvider(
        [
            AgentMessage.assistant(text="第一轮已经写好的完整主回答。"),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="t1", name="find_affected_tests", arguments={"paths": ["index.html"]}
                    )
                ]
            ),
            AgentMessage.assistant(text="补充验证已完成。"),
        ]
    )
    conv_id = uuid.uuid4()
    prepared = _dummy_prepared(tmp_path, conv_id)
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=JsonlSessionStore(tmp_path / "sess_softgate.jsonl", session_id=str(conv_id)),
        registry=registry,
        extensions=[_SoftGateOnceExtension()],
        conversation_id=str(conv_id),
    )

    events = [
        item async for item in stream_chat_events(prepared, runtime=runtime, provider=provider)
    ]
    promote_texts = [
        p.get("text") for n, p in events if n == "part" and p.get("kind") == "promote_text"
    ]
    assert "第一轮已经写好的完整主回答。" in promote_texts

    saved_steps = captured_saved["steps"]
    assert any(
        s.get("tool") == "text" and s.get("text") == "第一轮已经写好的完整主回答。"
        for s in saved_steps
    )
    done_payload = [p for n, p in events if n == "done"][0]
    assert done_payload["content"] == "补充验证已完成。"

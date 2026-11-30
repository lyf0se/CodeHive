from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.bridge.session_runner import clear_runs, get_or_start_run, steer_run
from app.agent.tools.base import ToolRegistry
from app.ai.stream import ModelProvider
from app.ai.types import AgentMessage, LLMMessage, StreamEnd, StreamStart, TextDelta, Usage
from app.services.chat.types import PreparedChat


@pytest.mark.asyncio
async def test_interjection_queue_requires_accepting_stream(tmp_path: Path) -> None:
    clear_runs()
    assert steer_run("conv-missing", "早期消息") is False

    gate = asyncio.Event()

    class _SlowProvider(ModelProvider):
        def __init__(self) -> None:
            self.seen_texts: list[str] = []
            self.turn = 0

        async def stream(
            self,
            messages: list[LLMMessage] | Any,
            **_kwargs: Any,
        ):
            self.turn += 1
            self.seen_texts.append("\n".join(m.content for m in messages))
            if self.turn == 1:
                await gate.wait()
            yield StreamStart(model="mock")
            yield TextDelta(delta=f"turn-{self.turn}")
            yield StreamEnd(
                message=AgentMessage.assistant(text=f"turn-{self.turn}"),
                usage=Usage(input_tokens=5, output_tokens=5),
                model="mock",
            )

    conv_id = uuid.uuid4()
    provider = _SlowProvider()
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        registry=ToolRegistry(),
        conversation_id=str(conv_id),
    )
    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "初始提问"}],
        injection_warnings=[],
        root=str(tmp_path),
    )
    run = await get_or_start_run(prepared, runtime=runtime)
    await asyncio.sleep(0.02)
    assert steer_run(str(conv_id), "看一下 app.py") is True
    assert steer_run(str(conv_id), "再补测试") is True
    gate.set()
    await run.task
    assert any("看一下 app.py" in txt and "再补测试" in txt for txt in provider.seen_texts)
    clear_runs()


def test_apply_interjections_builds_user_message(tmp_path: Path) -> None:
    class _DummyProvider(ModelProvider):
        async def stream(self, *_args: Any, **_kwargs: Any):
            yield StreamStart(model="mock")

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=_DummyProvider(),
        registry=ToolRegistry(),
        conversation_id="conv-steer-msg",
    )
    msg = runtime.steer("先看 app.py")
    assert msg.role == "user"
    assert msg.text_content() == "先看 app.py"
    assert msg.metadata.get("delivery") == "steer"

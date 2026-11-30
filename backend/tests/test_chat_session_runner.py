from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest

from app.agent.bridge import session_runner as bridge_runner
from app.services.chat.session_runner import (
    abort_run,
    clear_runs,
    get_or_start_run,
    subscribe_run,
)
from app.services.chat.types import PreparedChat


@pytest.mark.asyncio
async def test_session_runner_decouples_lifecycle_and_replays(monkeypatch, tmp_path: Path) -> None:
    clear_runs()
    conv_id = uuid.uuid4()

    async def mock_stream_events(prepared: PreparedChat, *, runtime: Any = None):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        await asyncio.sleep(0.05)
        yield "delta", {"text": "Hello"}
        await asyncio.sleep(0.05)
        yield "step", {"id": "s1", "tool": "test", "status": "done"}
        await asyncio.sleep(0.05)
        yield "delta", {"text": " World"}
        await asyncio.sleep(0.05)
        yield "done", {"message_id": "m1", "content": "Hello World"}

    monkeypatch.setattr(bridge_runner, "stream_chat_events", mock_stream_events)

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
    )

    run = await get_or_start_run(prepared)
    assert run.conversation_id == str(conv_id)

    client1_events = []
    async for seq, event, _payload in subscribe_run(run):
        client1_events.append((seq, event))
        if len(client1_events) >= 2:
            break

    assert len(client1_events) == 2
    last_seq = client1_events[-1][0]
    assert last_seq == 2

    await asyncio.sleep(0.15)
    assert len(run.events) >= 4

    client2_events = []
    async for seq, event, _payload in subscribe_run(run, last_event_id=last_seq):
        client2_events.append((seq, event))

    assert [seq for seq, _ in client2_events] == [3, 4, 5]
    assert client2_events[-1][1] == "done"
    assert run.finished is True
    clear_runs()


@pytest.mark.asyncio
async def test_session_runner_abort(monkeypatch, tmp_path: Path) -> None:
    clear_runs()
    conv_id = uuid.uuid4()

    async def hanging_stream(prepared: PreparedChat, *, runtime: Any = None):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        while True:
            await asyncio.sleep(0.1)

    monkeypatch.setattr(bridge_runner, "stream_chat_events", hanging_stream)

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
    )

    run = await get_or_start_run(prepared)
    await asyncio.sleep(0.02)
    assert run.finished is False

    aborted = await abort_run(str(conv_id))
    assert aborted is True
    await asyncio.sleep(0.05)
    assert run.finished is True
    assert run.error == "cancelled"
    clear_runs()

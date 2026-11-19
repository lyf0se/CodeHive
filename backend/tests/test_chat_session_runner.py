from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
import pytest

from app.services.chat.session_runner import (
    SessionRun,
    abort_run,
    get_or_start_run,
    subscribe_run,
)
from app.services.chat.types import PreparedChat


@pytest.mark.asyncio
async def test_session_runner_decouples_lifecycle_and_replays(monkeypatch, tmp_path: Path) -> None:
    conv_id = uuid.uuid4()

    # Mock stream_answer to produce 5 events with slight delay
    async def mock_stream_answer(prepared):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        await asyncio.sleep(0.05)
        yield "delta", {"text": "Hello"}
        await asyncio.sleep(0.05)
        yield "step", {"id": "s1", "tool": "test", "status": "done"}
        await asyncio.sleep(0.05)
        yield "delta", {"text": " World"}
        await asyncio.sleep(0.05)
        yield "done", {"message_id": "m1", "content": "Hello World"}

    from app.services.chat import session_runner
    monkeypatch.setattr(session_runner, "stream_answer", mock_stream_answer)

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
    )

    # 1. 启动会话运行
    run = await get_or_start_run(prepared)
    assert run.conversation_id == str(conv_id)

    # 2. 客户端 1 连接，只读取前 2 个事件就"断开"（停止迭代）
    client1_events = []
    async for seq, event, payload in subscribe_run(run):
        client1_events.append((seq, event))
        if len(client1_events) >= 2:
            break

    assert len(client1_events) == 2
    last_seq = client1_events[-1][0]
    assert last_seq == 2

    # 验证此时后台任务仍在持续执行，并未被 cancel！
    await asyncio.sleep(0.15)
    assert len(run.events) >= 4

    # 3. 客户端断线重连，传入 last_event_id = 2，应增量获取剩余的所有事件
    client2_events = []
    async for seq, event, payload in subscribe_run(run, last_event_id=last_seq):
        client2_events.append((seq, event))

    # 客户端 2 补齐了后续的 3 个事件（seq 3, 4, 5）
    assert [seq for seq, _ in client2_events] == [3, 4, 5]
    assert client2_events[-1][1] == "done"
    assert run.finished is True


@pytest.mark.asyncio
async def test_session_runner_abort(monkeypatch, tmp_path: Path) -> None:
    conv_id = uuid.uuid4()

    async def hanging_stream(prepared):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        while True:
            await asyncio.sleep(0.1)

    from app.services.chat import session_runner
    monkeypatch.setattr(session_runner, "stream_answer", hanging_stream)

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

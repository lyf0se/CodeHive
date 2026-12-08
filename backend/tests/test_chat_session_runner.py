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


@pytest.mark.asyncio
async def test_session_runner_ui_slots_cache_status_direct_slots_and_reconnect_replay(
    monkeypatch, tmp_path: Path
) -> None:
    from app.services.chat.session_runner import get_run_status

    clear_runs()
    conv_id = uuid.uuid4()
    assert get_run_status(str(conv_id))["ui_slots"] == []

    async def mock_stream_with_slots(prepared: PreparedChat, *, runtime: Any = None):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        await asyncio.sleep(0.02)
        yield (
            "ui_slot",
            {
                "action": "upsert",
                "area": "status",
                "slot_id": "s-active",
                "slot": {"id": "s-active", "area": "status", "title": "构建", "text": "运行中"},
            },
        )
        await asyncio.sleep(0.02)
        yield (
            "ui_slot",
            {
                "action": "upsert",
                "area": "footer",
                "slot_id": "s-cleared",
                "slot": {"id": "s-cleared", "area": "footer", "title": "临时", "text": "1"},
            },
        )
        await asyncio.sleep(0.02)
        yield (
            "ui_slot",
            {
                "action": "clear",
                "area": "footer",
                "slot_id": "s-cleared",
            },
        )
        await asyncio.sleep(0.05)
        yield "delta", {"text": "ok"}
        await asyncio.sleep(0.02)
        yield "done", {"message_id": "m2", "content": "ok"}

    monkeypatch.setattr(bridge_runner, "stream_chat_events", mock_stream_with_slots)

    direct_slot = {
        "action": "upsert",
        "area": "widget",
        "slot_id": "direct-w",
        "slot": {"id": "direct-w", "area": "widget", "title": "命令槽位", "text": "已触发"},
    }
    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
        context_stats={"direct_ui_slots": [direct_slot]},  # type: ignore[dict-item]
    )

    run = await get_or_start_run(prepared)
    # _run_worker 启动前已弹出 direct_ui_slots，不污染 context_stats
    await asyncio.sleep(0.04)
    assert "direct_ui_slots" not in prepared.context_stats

    first_events = []
    async for seq, event, payload in subscribe_run(run):
        first_events.append((seq, event, payload))
        if event == "ui_slot" and payload.get("action") == "clear":
            break

    # 此时 s-cleared 已清理，direct-w 与 s-active 仍活跃
    status = get_run_status(str(conv_id))
    active_ids = {item["id"] for item in status["ui_slots"]}
    assert active_ids == {"direct-w", "s-active"}

    last_seq = first_events[-1][0]
    await asyncio.sleep(0.12)

    reconnected = [item async for item in subscribe_run(run, last_event_id=last_seq)]
    snapshot_slots = [p["slot_id"] for _s, e, p in reconnected if e == "ui_slot"]
    assert set(snapshot_slots) == {"direct-w", "s-active"}
    assert "s-cleared" not in snapshot_slots
    assert any(e == "done" for _s, e, _p in reconnected)
    clear_runs()

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.harness.contracts import LedgerEvent
from app.harness.ledger import (
    InMemoryLedger,
    LedgerSequenceError,
    ProjectionRegistry,
    chat_snapshot_fold,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def make_event(
    seq: int, *, event_type: str = "user/message", model_visible: bool = True
) -> LedgerEvent:
    return LedgerEvent.model_validate(
        {
            "event_id": f"event-{seq}",
            "stream_id": "session-1",
            "stream_kind": "session",
            "seq": seq,
            "type": event_type,
            "actor": "user" if event_type == "user/message" else "agent",
            "workspace_id": "workspace-1",
            "snapshot_id": "snapshot-1",
            "policy_id": "policy-read-only",
            "model_visible": model_visible,
            "payload": {"text": f"message {seq}"},
            "created_at": NOW.isoformat(),
        }
    )


def test_append_enforces_contiguous_seq_and_unique_event_id() -> None:
    ledger = InMemoryLedger()
    first = ledger.append(make_event(1))
    second = ledger.append(make_event(2, event_type="assistant/message"))
    assert first.cursor == "1:1"
    assert second.cursor == "1:2"
    assert second.head_seq == 2

    with pytest.raises(LedgerSequenceError, match="seq gap"):
        ledger.append(make_event(4))
    duplicate = make_event(2)
    with pytest.raises(LedgerSequenceError, match="duplicate event_id"):
        ledger.append(duplicate)


def test_replace_bumps_generation_and_rejects_gaps() -> None:
    ledger = InMemoryLedger()
    ledger.append(make_event(1))
    window = ledger.replace(
        "session-1",
        [
            make_event(2, event_type="assistant/message"),
            make_event(1),
        ],
    )
    assert window.generation == 2
    assert [event.seq for event in window.events] == [1, 2]
    assert window.cursor == "2:2"

    with pytest.raises(LedgerSequenceError, match="seq gap"):
        ledger.replace("session-1", [make_event(1), make_event(3)])


def test_page_and_window_are_deterministic() -> None:
    ledger = InMemoryLedger()
    for seq in range(1, 6):
        ledger.append(make_event(seq))
    assert [event.seq for event in ledger.page("session-1", after_seq=2, limit=2)] == [3, 4]
    snapshot = ledger.window("session-1")
    snapshot.events.clear()
    assert [event.seq for event in ledger.window("session-1").events] == [1, 2, 3, 4, 5]


def test_projection_replay_is_reconstructable() -> None:
    registry = ProjectionRegistry()
    registry.register("chat", chat_snapshot_fold)
    events = [
        make_event(1),
        make_event(2, event_type="assistant/message"),
        make_event(3, event_type="tool/result", model_visible=False),
    ]
    first = registry.replay("chat", events)
    second = registry.replay("chat", list(reversed(events)))
    assert first == second
    assert first["last_seq"] == 3
    assert first["model_visible_events"] == 2
    assert [item["type"] for item in first["messages"]] == [
        "user/message",
        "assistant/message",
    ]


def test_unknown_projection_is_rejected() -> None:
    registry = ProjectionRegistry()
    with pytest.raises(KeyError, match="unknown projection target"):
        registry.replay("missing", [make_event(1)])

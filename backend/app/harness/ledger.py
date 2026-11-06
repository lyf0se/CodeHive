from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.harness.contracts import LedgerEvent, StreamKind


class LedgerSequenceError(ValueError):
    pass


@dataclass(slots=True)
class LedgerWindow:
    generation: int
    stream_id: str
    events: list[LedgerEvent] = field(default_factory=list)

    @property
    def head_seq(self) -> int:
        return self.events[-1].seq if self.events else 0

    @property
    def cursor(self) -> str:
        return f"{self.generation}:{self.head_seq}"


class InMemoryLedger:
    def __init__(self) -> None:
        self._events: dict[str, list[LedgerEvent]] = {}
        self._event_ids: dict[str, set[str]] = {}
        self._generation: dict[str, int] = {}

    def append(self, event: LedgerEvent) -> LedgerWindow:
        stream_id = event.stream_id
        events = self._events.setdefault(stream_id, [])
        event_ids = self._event_ids.setdefault(stream_id, set())
        generation = self._generation.setdefault(stream_id, 1)

        if event.event_id in event_ids:
            raise LedgerSequenceError(f"duplicate event_id: {event.event_id}")
        expected_seq = len(events) + 1
        if event.seq != expected_seq:
            raise LedgerSequenceError(
                f"seq gap for {stream_id}: expected {expected_seq}, got {event.seq}"
            )
        events.append(event)
        event_ids.add(event.event_id)
        return self.window(stream_id, generation=generation)

    def replace(self, stream_id: str, events: list[LedgerEvent]) -> LedgerWindow:
        sorted_events = sorted(events, key=lambda item: item.seq)
        seen: set[str] = set()
        for index, event in enumerate(sorted_events, start=1):
            if event.stream_id != stream_id:
                raise LedgerSequenceError("event stream_id does not match window")
            if event.seq != index:
                raise LedgerSequenceError(f"replace has seq gap at {event.seq}")
            if event.event_id in seen:
                raise LedgerSequenceError(f"duplicate event_id: {event.event_id}")
            seen.add(event.event_id)
        generation = self._generation.get(stream_id, 1) + 1
        self._events[stream_id] = list(sorted_events)
        self._event_ids[stream_id] = seen
        self._generation[stream_id] = generation
        return self.window(stream_id, generation=generation)

    def page(self, stream_id: str, after_seq: int, limit: int = 50) -> list[LedgerEvent]:
        if after_seq < 0 or limit < 1:
            raise ValueError("after_seq must be non-negative and limit must be positive")
        return [
            event
            for event in self._events.get(stream_id, [])
            if event.seq > after_seq
        ][:limit]

    def window(self, stream_id: str, *, generation: int | None = None) -> LedgerWindow:
        current_generation = generation or self._generation.get(stream_id, 1)
        return LedgerWindow(
            generation=current_generation,
            stream_id=stream_id,
            events=list(self._events.get(stream_id, [])),
        )


ProjectionFold = Callable[[dict[str, Any], LedgerEvent], dict[str, Any]]


class ProjectionRegistry:
    def __init__(self) -> None:
        self._folds: dict[str, ProjectionFold] = {}

    def register(self, target: str, fold: ProjectionFold) -> None:
        if target in self._folds:
            raise ValueError(f"projection already registered: {target}")
        self._folds[target] = fold

    def replay(self, target: str, events: list[LedgerEvent]) -> dict[str, Any]:
        if target not in self._folds:
            raise KeyError(f"unknown projection target: {target}")
        state: dict[str, Any] = {}
        for event in sorted(events, key=lambda item: item.seq):
            state = self._folds[target](state, event)
        return state


def chat_snapshot_fold(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
    next_state = dict(state)
    messages = list(next_state.get("messages", []))
    if event.stream_kind is StreamKind.SESSION and event.type in {
        "user/message",
        "assistant/message",
    }:
        messages.append(
            {
                "event_id": event.event_id,
                "type": event.type,
                "actor": event.actor.value,
                "payload": event.payload,
            }
        )
    next_state["messages"] = messages
    next_state["last_seq"] = event.seq
    next_state["model_visible_events"] = (
        int(next_state.get("model_visible_events", 0)) + int(event.model_visible)
    )
    return next_state

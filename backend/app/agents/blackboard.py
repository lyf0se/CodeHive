from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Blackboard:
    """Shared memory passed between agent roles and rendered in the trace view."""

    goal: str
    task_type: str = "analysis"
    plan: list[dict[str, Any]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)
    context: str = ""
    review: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    attempts: int = 0
    spec: dict[str, Any] = field(default_factory=dict)

    def add_finding(self, agent: str, summary: str, data: dict[str, Any] | None = None) -> None:
        self.findings.append({"agent": agent, "summary": summary, "data": data or {}})

    def note(self, message: str) -> None:
        self.notes.append(message)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "task_type": self.task_type,
            "plan": self.plan,
            "spec": self.spec,
            "findings": self.findings,
            "context": self.context[:4000],
            "review": self.review,
            "notes": self.notes,
            "attempts": self.attempts,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Blackboard":
        return cls(
            goal=payload.get("goal", ""),
            task_type=payload.get("task_type", "analysis"),
            plan=payload.get("plan", []),
            spec=payload.get("spec", {}),
            findings=payload.get("findings", []),
            context=payload.get("context", ""),
            review=payload.get("review", {}),
            notes=payload.get("notes", []),
            attempts=payload.get("attempts", 0),
        )

"""Run-level progress ledger stored in ``AgentRun.result``.

The ledger is intentionally small and JSON-only: it survives context
compaction and process restarts because the run result is persisted, and it
gives the retry path a stable place to read the last phase, iteration and
workspace SHAs. It is not a replacement for AgentStep: steps are the detailed
trace, the ledger is the recovery map.
"""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from typing import Any

LEDGER_KEY = "ledger"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def git_head(root_path: str | None) -> str:
    """Best-effort workspace HEAD; non-git workspaces simply return ``""``."""
    if not root_path:
        return ""
    try:
        completed = subprocess.run(
            ["git", "-C", root_path, "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def ensure_ledger(run: Any) -> dict[str, Any]:
    result = dict(getattr(run, "result", None) or {})
    ledger = result.get(LEDGER_KEY)
    if not isinstance(ledger, dict):
        ledger = {
            "run_id": str(getattr(run, "id", "") or ""),
            "goal": str(getattr(run, "goal", "") or ""),
            "status": "running",
            "phase": "",
            "iteration": 0,
            "resume_count": 0,
            "base_sha": "",
            "head_sha": "",
            "created_at": _now(),
            "updated_at": _now(),
            "tasks": [],
            "events": [],
            "rulings": [],
        }
        result[LEDGER_KEY] = ledger
        run.result = result
    return ledger


def _save(run: Any, ledger: dict[str, Any]) -> dict[str, Any]:
    ledger["updated_at"] = _now()
    result = dict(getattr(run, "result", None) or {})
    result[LEDGER_KEY] = ledger
    run.result = result
    return ledger


def update(run: Any, **fields: Any) -> dict[str, Any]:
    ledger = ensure_ledger(run)
    ledger.update(fields)
    return _save(run, ledger)


def event(run: Any, kind: str, **detail: Any) -> dict[str, Any]:
    ledger = ensure_ledger(run)
    events = list(ledger.get("events") or [])
    events.append({"at": _now(), "kind": kind, **detail})
    ledger["events"] = events[-100:]
    return _save(run, ledger)


def record_tasks(run: Any, tasks: list[dict[str, Any]]) -> dict[str, Any]:
    ledger = ensure_ledger(run)
    ledger["tasks"] = [
        {
            "id": f"t{index + 1}",
            "title": str(task.get("title") or task.get("detail") or ""),
            "agent": str(task.get("agent") or ""),
            "status": "pending",
        }
        for index, task in enumerate(tasks[:20])
    ]
    return _save(run, ledger)


def mark_task(run: Any, task_id: str, status: str, **detail: Any) -> dict[str, Any]:
    ledger = ensure_ledger(run)
    tasks = list(ledger.get("tasks") or [])
    for task in tasks:
        if task.get("id") == task_id:
            task["status"] = status
            task.update(detail)
            break
    ledger["tasks"] = tasks
    return _save(run, ledger)


def mark_agent(run: Any, agent: str, status: str, **detail: Any) -> dict[str, Any]:
    ledger = ensure_ledger(run)
    tasks = list(ledger.get("tasks") or [])
    for task in tasks:
        if task.get("agent") == agent:
            task["status"] = status
            task.update(detail)
    ledger["tasks"] = tasks
    return _save(run, ledger)


def ruling(run: Any, decision: str, why: str, cost_if_wrong: str = "") -> dict[str, Any]:
    ledger = ensure_ledger(run)
    rulings = list(ledger.get("rulings") or [])
    rulings.append(
        {
            "at": _now(),
            "decision": decision,
            "why": why,
            "cost_if_wrong": cost_if_wrong,
        }
    )
    ledger["rulings"] = rulings[-50:]
    return _save(run, ledger)

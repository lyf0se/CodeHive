"""向后兼容门面：会话后台运行管理器已收口至 ``app.agent.bridge.session_runner``。"""

from __future__ import annotations

from app.agent.bridge.session_runner import (
    SessionRun,
    abort_run,
    clear_runs,
    follow_up_run,
    get_or_start_run,
    get_run,
    get_run_status,
    has_active_run,
    reserve_conversation_run,
    steer_run,
    subscribe_run,
)

__all__ = [
    "SessionRun",
    "abort_run",
    "clear_runs",
    "follow_up_run",
    "get_or_start_run",
    "get_run",
    "get_run_status",
    "has_active_run",
    "reserve_conversation_run",
    "steer_run",
    "subscribe_run",
]

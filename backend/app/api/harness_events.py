"""只读会话树与轨迹投影查询接口。

从新版 JSONL 会话树读取记录并即时折叠为兼容前端 ``TrajectoryPanel`` 的只读快照，
替代原有臃肿的数据库 Ledger 轮询与投影体系。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.agent.session.store import JsonlSessionStore, default_session_file

router = APIRouter(prefix="/api/harness", tags=["harness"])

ALLOWED_PROJECTION_TARGETS = ("chat", "trajectory", "session-list")


def _fold_trajectory(stream_id: str) -> tuple[int, dict[str, Any]]:
    path = default_session_file(stream_id)
    if not path.is_file():
        return 0, {
            "run_id": None,
            "status": None,
            "nodes": {},
            "settlement": None,
            "last_seq": 0,
        }
    store = JsonlSessionStore(path, session_id=stream_id)
    entries = store.tree.get_branch()
    last_seq = entries[-1].seq if entries else 0
    return last_seq, {
        "run_id": stream_id if entries else None,
        "status": "completed" if entries else None,
        "nodes": {},
        "settlement": {"entry_count": len(entries), "_seq": last_seq} if entries else None,
        "last_seq": last_seq,
    }


@router.get("/streams/{stream_id}/projection/{target}")
async def read_projection(stream_id: str, target: str) -> dict[str, Any]:
    """只读返回会话投影快照；空会话返回合法空状态。"""
    if target not in ALLOWED_PROJECTION_TARGETS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown projection target: {target!r}",
        )
    if target == "trajectory":
        last_seq, state = _fold_trajectory(stream_id)
        return {
            "stream_id": stream_id,
            "target": target,
            "last_seq": last_seq,
            "schema_version": 2,
            "state": state,
        }
    if target == "chat":
        path = default_session_file(stream_id)
        if not path.is_file():
            return {
                "stream_id": stream_id,
                "target": target,
                "last_seq": 0,
                "schema_version": 2,
                "state": {"messages": [], "last_seq": 0},
            }
        store = JsonlSessionStore(path, session_id=stream_id)
        entries = store.tree.get_branch()
        last_seq = entries[-1].seq if entries else 0
        return {
            "stream_id": stream_id,
            "target": target,
            "last_seq": last_seq,
            "schema_version": 2,
            "state": {
                "messages": [e.to_dict() for e in entries if e.kind == "message"],
                "last_seq": last_seq,
            },
        }
    return {
        "stream_id": stream_id,
        "target": target,
        "last_seq": 0,
        "schema_version": 2,
        "state": {"sessions": []},
    }


@router.get("/streams/{stream_id}/trajectory")
async def read_trajectory(stream_id: str) -> dict[str, Any]:
    return await read_projection(stream_id, "trajectory")

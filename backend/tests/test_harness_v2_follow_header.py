"""H2 收口：``follow`` opening frame 的 ``header`` 与 generation 语义。

覆盖 docs/25 §6.3 的两块收口：

1. **``header``**：opening frame 的头部元信息由后端**真实查询**得到
   （``stream_id`` / ``stream_kind`` / ``workspace_id`` / ``first_seq`` /
   ``last_seq`` / ``event_count``），空 stream 时 ``header=None``；
2. **generation**：不再恒为 ``1``，而是取 ``LedgerStore.generation(stream_id)``
   ——该 stream 有 ``chat`` 投影行时用其 ``schema_version``，否则 ``1``；
   ``cursor`` 仍为 ``"<generation>:<seq>"``；
3. **gap repair**：``page(after_seq)`` 当 ``after_seq`` 落后于现存最早事件时返回
   ``gap=true``，否则 ``gap=false``。

测试沿用既有 follow 用例的「短超时」手法（``FOLLOW_IDLE_TIMEOUT`` /
``FOLLOW_POLL_INTERVAL`` 调小），因为 ``httpx.ASGITransport`` 会等应用跑完才
返回响应，无法在流未结束时读到首帧。所有 DB 用例使用唯一 ``stream_id``，
``finally`` 中清理该 stream 的 ``ledger_events`` / ``projection_snapshots`` 行。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.api import harness_events
from app.harness import sse_compat
from app.harness.contracts import LedgerEvent
from app.harness.ledger_store import LedgerStore
from app.main import app
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
STREAM_PREFIX = "h2-follow-header"
WORKSPACE_ID = "workspace-h2-follow-header"

_ACTOR_BY_TYPE: dict[str, str] = {
    "user/message": "user",
    "assistant/message": "agent",
    "tool/call": "tool",
}


# --------------------------------------------------------------------- helpers


def make_event(
    stream_id: str,
    seq: int,
    event_type: str = "user/message",
    payload: dict[str, Any] | None = None,
    *,
    workspace_id: str = WORKSPACE_ID,
    stream_kind: str = "session",
) -> LedgerEvent:
    """构造一条字段完整的最小 H0 事件（纯对象，不写库）。"""
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": stream_kind,
            "seq": seq,
            "type": event_type,
            "actor": _ACTOR_BY_TYPE.get(event_type, "system"),
            "workspace_id": workspace_id,
            "snapshot_id": "snapshot-h2-follow-header",
            "policy_id": "policy-read-only",
            "model_visible": True,
            "payload": payload if payload is not None else {"text": f"message {seq}"},
            "created_at": NOW,
        }
    )


def parse_sse_frames(text: str) -> list[tuple[str, dict[str, Any]]]:
    """把 SSE 文本解析成 ``[(event_name, payload)]``（严格校验帧形状）。"""
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        name: str | None = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event: "):
                name = line[len("event: ") :]
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        assert name is not None, f"frame without event name: {block!r}"
        frames.append((name, json.loads("\n".join(data_lines))))
    return frames


async def write_events(
    db_session, stream_id: str, specs: list[tuple[str, dict[str, Any]]]
) -> LedgerStore:
    """按 seq 1..N 经 ``LedgerStore.append`` 写入并 commit（真实 Postgres）。"""
    store = LedgerStore(db_session)
    for seq, (event_type, payload) in enumerate(specs, start=1):
        await store.append(make_event(stream_id, seq, event_type, payload))
    await db_session.commit()
    return store


async def write_raw_events(
    db_session, stream_id: str, seqs: list[int]
) -> None:
    """直接插入指定 seq 的事件行，模拟「早期 seq 已被裁剪」的现存流。

    ``LedgerStore.append`` 强制 seq 连续从 1 开始，无法造出「最早事件 seq > 1」
    的流；gap 用例需要这样的流，故选在持久层直接插入（仍走同一张表/约束）。
    """
    for seq in seqs:
        db_session.add(
            LedgerEventRecord(
                event_id=f"{stream_id}-raw-{seq}",
                stream_id=stream_id,
                stream_kind="session",
                seq=seq,
                type="user/message",
                actor="user",
                workspace_id=WORKSPACE_ID,
                model_visible=True,
                payload={"text": f"message {seq}"},
                created_at=NOW,
            )
        )
    await db_session.commit()


# ------------------------------------------------------------------- fixtures


@pytest_asyncio.fixture(loop_scope="session")
async def stream_id(db_session):
    """每个用例唯一的 stream_id，结束时清掉该 stream 的事件与投影行。"""
    value = f"{STREAM_PREFIX}-{uuid.uuid4().hex}"
    try:
        yield value
    finally:
        await db_session.execute(
            delete(LedgerEventRecord).where(LedgerEventRecord.stream_id == value)
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == value
            )
        )
        await db_session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def api_client():
    """指向真实 ``app`` 的 ASGI 客户端（与 db_session 同 session-loop）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        yield client


async def _read_baseline(api_client, stream_id: str) -> dict[str, Any]:
    """请求 ``follow`` 并返回首帧 ``baseline`` payload（短超时下流会自然结束）。"""
    response = await api_client.get(f"/api/harness/streams/{stream_id}/follow")
    assert response.status_code == 200
    frames = parse_sse_frames(response.text)
    assert frames, "follow 必须至少发一帧 baseline"
    name, baseline = frames[0]
    assert name == "baseline"
    return baseline


# ------------------------------------------------------- 纯函数：header 契约


def test_stream_header_none_for_empty_stream() -> None:
    """空 stream（首事件缺失）→ ``header=None``。"""
    assert (
        sse_compat.stream_header(
            stream_id="s1", first_event=None, last_seq=0, event_count=0
        )
        is None
    )


def test_stream_header_reports_first_event_facts() -> None:
    event = make_event("s1", 1, "user/message", {"text": "hi"})
    header = sse_compat.stream_header(
        stream_id="s1", first_event=event, last_seq=3, event_count=3
    )
    assert header == {
        "stream_id": "s1",
        "stream_kind": "session",
        "workspace_id": WORKSPACE_ID,
        "first_seq": 1,
        "last_seq": 3,
        "event_count": 3,
    }


def test_baseline_frame_header_is_optional_backward_compatible() -> None:
    """不传 header 时保持既有 5 键；显式传 None 时带 ``header=None``。"""
    legacy = sse_compat.baseline_frame(
        stream_id="s1", generation=1, cursor="1:0", tail=[], projection=None
    )
    assert set(legacy) == {
        "stream_id",
        "generation",
        "cursor",
        "tail_page",
        "projection_baseline",
    }

    with_header = sse_compat.baseline_frame(
        stream_id="s1",
        generation=1,
        cursor="1:0",
        tail=[],
        projection=None,
        header=None,
    )
    assert with_header["header"] is None


# ---------------------------------------------------------------- API：header


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_empty_stream_header_is_none(api_client, monkeypatch) -> None:
    """空 stream → ``header=None``、generation=1、cursor="1:0"。"""
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.3)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)

    missing = f"{STREAM_PREFIX}-missing-{uuid.uuid4().hex}"
    baseline = await _read_baseline(api_client, missing)
    assert baseline["header"] is None
    assert baseline["generation"] == 1
    assert baseline["cursor"] == "1:0"
    assert baseline["tail_page"] == []
    assert baseline["projection_baseline"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_header_reports_stream_metadata(
    db_session, stream_id, api_client, monkeypatch
) -> None:
    """有 3 条事件的 stream → header 的 stream_kind/first_seq/last_seq/event_count 正确。"""
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.3)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)

    await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "定位登录逻辑"}),
            ("assistant/message", {"content": "登录逻辑位于 auth.py:12"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )

    baseline = await _read_baseline(api_client, stream_id)
    header = baseline["header"]
    assert header is not None
    assert header["stream_id"] == stream_id
    assert header["stream_kind"] == "session"
    assert header["workspace_id"] == WORKSPACE_ID
    assert header["first_seq"] == 1
    assert header["last_seq"] == 3
    assert header["event_count"] == 3


# ------------------------------------------------------------ API：generation


@pytest.mark.asyncio(loop_scope="session")
async def test_generation_follows_chat_projection_schema_version(
    db_session, stream_id, api_client, monkeypatch
) -> None:
    """有 chat 投影（schema_version=2）→ generation()==2，cursor 前缀为 "2:"。"""
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.3)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)

    store = await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "一"}),
            ("assistant/message", {"content": "二"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )
    await store.put_projection(
        stream_id,
        harness_events.PROJECTION_TARGET,
        last_seq=3,
        snapshot={"messages": [], "last_seq": 3},
        schema_version=2,
    )
    await db_session.commit()

    assert await store.generation(stream_id) == 2

    baseline = await _read_baseline(api_client, stream_id)
    assert baseline["generation"] == 2
    assert baseline["cursor"].startswith("2:")

    page = await api_client.get(f"/api/harness/streams/{stream_id}/page")
    assert page.status_code == 200
    assert page.json()["cursor"].startswith("2:")


# ---------------------------------------------------------------- API：gap repair


@pytest.mark.asyncio(loop_scope="session")
async def test_page_gap_flag_true_when_after_seq_behind_earliest(
    db_session, stream_id, api_client
) -> None:
    """现存最早事件 seq=5：after_seq=0 落后 → gap=true；after_seq=4 → gap=false。"""
    await write_raw_events(db_session, stream_id, [5, 6, 7])

    too_old = await api_client.get(
        f"/api/harness/streams/{stream_id}/page", params={"after_seq": 0}
    )
    assert too_old.status_code == 200
    body = too_old.json()
    assert body["gap"] is True
    assert [item["seq"] for item in body["events"]] == [5, 6, 7]
    assert body["cursor"] == "1:7"

    normal = await api_client.get(
        f"/api/harness/streams/{stream_id}/page", params={"after_seq": 4}
    )
    assert normal.status_code == 200
    normal_body = normal.json()
    assert normal_body["gap"] is False
    assert [item["seq"] for item in normal_body["events"]] == [5, 6, 7]

    # 从现存范围内续读（after_seq=5）同样不算 gap。
    in_range = await api_client.get(
        f"/api/harness/streams/{stream_id}/page", params={"after_seq": 5}
    )
    assert in_range.json()["gap"] is False
    assert [item["seq"] for item in in_range.json()["events"]] == [6, 7]


@pytest.mark.asyncio(loop_scope="session")
async def test_page_gap_false_for_normal_stream(
    db_session, stream_id, api_client
) -> None:
    """连续 stream（seq 从 1 开始）：任意合法 after_seq 都 gap=false。"""
    await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "一"}),
            ("assistant/message", {"content": "二"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )
    for after_seq in (0, 1, 3):
        response = await api_client.get(
            f"/api/harness/streams/{stream_id}/page",
            params={"after_seq": after_seq},
        )
        assert response.status_code == 200
        assert response.json()["gap"] is False, after_seq

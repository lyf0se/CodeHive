"""H2：v1 SSE 兼容翻译层 + ``follow`` / ``page`` 只读接口的测试。

分两部分：

1. **纯函数**（无 DB）：``sse_compat`` 的 v1 事件映射、``format_sse`` 帧形状、
   ``baseline_frame`` / ``page_frame`` 的字段契约。事件名与最小字段用
   ``tests/fixtures/harness_v2/sse_v1_events.json`` 反查，防止实现与 v1 权威
   清单漂移（docs/25 §6.3、§11.2「v1 SSE 兼容」）。
2. **API**（真实 Postgres + ``httpx.ASGITransport``，真实发出 HTTP 请求）：
   ``GET /api/harness/streams/{id}/page`` 的分页 / 游标 / 越界 422，以及
   ``GET /api/harness/streams/{id}/follow`` 的首帧 ``baseline``。

关于 ``follow`` 的测试写法：``httpx`` 0.28 的 ``ASGITransport`` 会**等应用跑完**
（``await self.app(scope, receive, send)``）才返回响应，无法在服务端流未结束时
读到首帧。因此用例把 ``FOLLOW_IDLE_TIMEOUT`` / ``FOLLOW_POLL_INTERVAL`` 调小
（0.4s / 0.05s），让流按设计在空转上限处自然结束，再对收到的帧做断言——仍是
一次真实 HTTP 请求，只是不依赖「读到首帧就关闭」的传输能力（docs/36 §3.5）。

每个 DB 用例使用唯一 ``stream_id``，``finally`` 中删除该 stream 的
``ledger_events`` / ``projection_snapshots`` 行并 commit，不污染开发库。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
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

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
STREAM_PREFIX = "h2-sse"

#: 每个 v1 事件名对应的「能产出它」的 ledger 事件（type, payload）。
#: 用于证明 fixtures 里的每个 v1 事件名都有映射，而不是只覆盖了一部分。
_SAMPLE_V1_EVENTS: dict[str, tuple[str, dict[str, Any]]] = {
    "meta": (
        "user/message",
        {
            "conversation_id": "conv-1",
            "citations": [],
            "injection_warnings": [],
            "skill": None,
            "compacted": False,
            "text": "定位登录逻辑",
        },
    ),
    "step": (
        "run/step",
        {"id": "step-1", "tool": "search_code", "status": "running", "args": "login"},
    ),
    "todo": ("todo/updated", {"items": [{"content": "定位登录逻辑", "status": "in_progress"}]}),
    "approval": (
        "approval/asked",
        {"id": "approval-1", "tool": "run_command", "args": "pytest -q", "server": None},
    ),
    "question": (
        "question/asked",
        {
            "id": "question-1",
            "question": "使用哪个方案？",
            "options": ["A", "B"],
            "allow_free_text": True,
        },
    ),
    "delta": ("assistant/delta", {"text": "登录逻辑位于 "}),
    "error": ("error", {"message": "回答已生成，但保存失败。"}),
    "done": (
        "assistant/message",
        {
            "conversation_id": "conv-1",
            "message_id": "msg-1",
            "citations": [],
            "content": "登录逻辑位于 auth.py:12",
        },
    ),
}

_ACTOR_BY_TYPE: dict[str, str] = {
    "user/message": "user",
    "assistant/message": "agent",
    "assistant/delta": "agent",
    "run/step": "agent",
    "tool/call": "tool",
    "tool/result": "tool",
    "todo/updated": "agent",
    "approval/asked": "human",
    "question/asked": "human",
    "error": "system",
    "run/error": "system",
}


# --------------------------------------------------------------------- helpers


def load_sse_fixture() -> dict[str, Any]:
    return json.loads((FIXTURES / "sse_v1_events.json").read_text(encoding="utf-8"))


def make_event(
    stream_id: str,
    seq: int,
    event_type: str = "user/message",
    payload: dict[str, Any] | None = None,
    *,
    actor: str | None = None,
    event_id: str | None = None,
    model_visible: bool = True,
) -> LedgerEvent:
    """构造一条字段完整的最小 H0 事件（纯对象，不写库）。"""
    return LedgerEvent.model_validate(
        {
            "event_id": event_id or f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": "session",
            "seq": seq,
            "type": event_type,
            "actor": actor or _ACTOR_BY_TYPE.get(event_type, "system"),
            "workspace_id": "workspace-h2-sse",
            "snapshot_id": "snapshot-h2-sse",
            "policy_id": "policy-read-only",
            "model_visible": model_visible,
            "payload": payload if payload is not None else {"text": f"message {seq}"},
            "created_at": NOW,
        }
    )


def sample_event(v1_name: str) -> LedgerEvent:
    event_type, payload = _SAMPLE_V1_EVENTS[v1_name]
    return make_event("session-sample", 1, event_type, dict(payload))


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
            delete(ProjectionSnapshotRecord).where(ProjectionSnapshotRecord.stream_id == value)
        )
        await db_session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def api_client():
    """指向真实 ``app`` 的 ASGI 客户端（同 session-loop，与 DB 夹具对齐）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def write_events(
    db_session, stream_id: str, specs: list[tuple[str, dict[str, Any]]]
) -> LedgerStore:
    """按 seq 1..N 写入事件并 commit（真实 Postgres）。"""
    store = LedgerStore(db_session)
    for seq, (event_type, payload) in enumerate(specs, start=1):
        await store.append(make_event(stream_id, seq, event_type, payload))
    await db_session.commit()
    return store


# ------------------------------------------------------- 纯函数：v1 常量与映射


def test_v1_constants_match_golden_fixture() -> None:
    """翻译层的事件名与最小字段必须来自 v1 权威清单，不得自创。"""
    fixture = load_sse_fixture()
    assert fixture["schema"] == "codehive.sse.v1.compat"
    fixture_events = {item["event"]: item["data"] for item in fixture["events"]}

    assert set(sse_compat.V1_EVENTS) == set(fixture_events)
    assert set(sse_compat.V1_MINIMUM_FIELDS) == set(fixture_events)
    for name, payload in fixture_events.items():
        assert set(sse_compat.V1_MINIMUM_FIELDS[name]) <= set(payload)
    assert set(sse_compat.LEDGER_TO_V1.values()) - {None} <= set(sse_compat.V1_EVENTS)


def test_every_v1_event_name_has_a_producer() -> None:
    """fixtures 里的每个 v1 事件名，都能由某个 ledger 类型翻译出来。"""
    assert set(_SAMPLE_V1_EVENTS) == set(sse_compat.V1_EVENTS)
    produced = {_SAMPLE_V1_EVENTS[name][0] for name in sse_compat.V1_EVENTS}
    assert produced <= set(sse_compat.LEDGER_TO_V1)


@pytest.mark.parametrize("v1_name", sorted(sse_compat.V1_EVENTS))
def test_each_v1_event_maps_with_minimum_fields(v1_name: str) -> None:
    """每个 v1 事件名都能产出 ``(name, payload)``，且 payload 覆盖最小字段。"""
    translated = sse_compat.to_v1_event(sample_event(v1_name))
    assert translated is not None
    name, payload = translated
    assert name == v1_name
    assert name in sse_compat.V1_EVENTS
    for field in sse_compat.V1_MINIMUM_FIELDS[v1_name]:
        assert field in payload, f"{v1_name} missing minimum field {field}"
    # payload 必须可 JSON 序列化（页帧会直接进 SSE data）。
    assert json.loads(json.dumps(payload, ensure_ascii=False)) == payload


def test_events_without_v1_counterpart_return_none() -> None:
    """无对应的事件返回 ``None``：不猜事件名、也不伪装成 error。"""
    assert sse_compat.LEDGER_TO_V1["approval/decided"] is None
    cases = [
        make_event(
            "s1", 1, "approval/decided", {"request_id": "approval-1", "outcome": "rejected"}
        ),
        make_event("s1", 2, "run/settled", {"status": "cancelled"}),
        make_event("s1", 3, "knowledge/pack-attached", {"pack_id": "pack-1"}),
        # user/message 不带会话信息 → 跳过（避免每条消息重复 meta）。
        make_event("s1", 4, "user/message", {"text": "定位登录逻辑"}),
        # todo 没有 items → 不伪造待办。
        make_event("s1", 5, "todo/updated", {}),
        # question 没有题干 → 不伪造问题。
        make_event("s1", 6, "question/asked", {"id": "question-1", "options": []}),
    ]
    for event in cases:
        assert sse_compat.to_v1_event(event) is None, event.type
        item = sse_compat.to_event_item(event)
        assert item["supported"] is False
        assert item["event"] is None
        assert item["data"] is None
        assert item["seq"] == event.seq
        assert item["type"] == event.type


def test_known_events_are_marked_supported_in_items() -> None:
    item = sse_compat.to_event_item(sample_event("done"))
    assert item["supported"] is True
    assert item["event"] == "done"
    assert item["data"]["content"] == "登录逻辑位于 auth.py:12"


def test_tool_and_step_payloads_follow_v1_card_shape() -> None:
    """v1 step / approval / question 卡片的字段类型与最小字段（前端契约）。"""
    call = sse_compat.to_v1_event(
        make_event(
            "s1",
            1,
            "tool/call",
            {"call_id": "call-1", "tool": "read_file", "args": {"path": "a.py"}},
        )
    )
    assert call == (
        "step",
        {"id": "call-1", "tool": "read_file", "status": "running", "args": '{"path": "a.py"}'},
    )

    failed = sse_compat.to_v1_event(
        make_event(
            "s1", 2, "tool/result", {"call_id": "call-1", "tool": "read_file", "status": "failed"}
        )
    )
    assert failed is not None
    assert failed[0] == "step"
    assert failed[1]["status"] == "error"

    ok = sse_compat.to_v1_event(
        make_event("s1", 3, "tool/result", {"call_id": "call-1", "tool": "read_file"})
    )
    assert ok is not None
    assert ok[1]["status"] == "done"

    approval = sse_compat.to_v1_event(
        make_event(
            "s1",
            4,
            "approval/asked",
            {"request_id": "approval-1", "kind": "tool", "args": "pytest -q"},
        )
    )
    assert approval is not None
    assert approval[0] == "approval"
    assert approval[1] == {"id": "approval-1", "tool": "tool", "args": "pytest -q", "server": None}

    unknown_status = sse_compat.to_v1_event(
        make_event("s1", 5, "run/step", {"id": "step-1", "tool": "kb.query", "status": "waiting"})
    )
    assert unknown_status is not None
    assert unknown_status[1]["status"] == "running"


# --------------------------------------------------------------- 纯函数：帧


def test_format_sse_shape() -> None:
    frame = sse_compat.format_sse("delta", {"text": "登录逻辑位于 auth.py:12"})
    assert frame.startswith("event: delta\n")
    assert frame.endswith("\n\n")
    lines = frame.split("\n")
    assert lines[0] == "event: delta"
    assert lines[1].startswith("data: ")
    assert lines[2] == ""
    assert json.loads(lines[1][len("data: ") :]) == {"text": "登录逻辑位于 auth.py:12"}
    # 非 ASCII 不转义，与 chat.py 的既有 format_sse 一致。
    assert "登录逻辑" in frame

    with pytest.raises(ValueError):
        sse_compat.format_sse("", {})
    with pytest.raises(ValueError):
        sse_compat.format_sse("bad\nname", {})


def test_baseline_frame_carries_opening_fields() -> None:
    tail = [
        make_event("s1", 1, "user/message", {"text": "定位登录逻辑"}),
        make_event("s1", 2, "assistant/message", {"content": "登录逻辑位于 auth.py:12"}),
    ]
    projection = {"last_seq": 2, "schema_version": 1, "snapshot": {"messages": []}}
    frame = sse_compat.baseline_frame(
        stream_id="s1", generation=1, cursor="1:2", tail=tail, projection=projection
    )
    assert set(frame) == {
        "stream_id",
        "generation",
        "cursor",
        "tail_page",
        "projection_baseline",
    }
    assert frame["stream_id"] == "s1"
    assert frame["generation"] == 1
    assert frame["cursor"] == "1:2"
    assert [item["seq"] for item in frame["tail_page"]] == [1, 2]
    assert frame["tail_page"][0]["supported"] is False
    assert frame["tail_page"][1]["event"] == "done"
    assert frame["projection_baseline"] == projection

    empty = sse_compat.baseline_frame(
        stream_id="missing", generation=1, cursor="1:0", tail=[], projection=None
    )
    assert empty["tail_page"] == []
    assert empty["projection_baseline"] is None


def test_page_frame_shape_and_cursor() -> None:
    events = [
        make_event("s1", 2, "assistant/message", {"content": "ok"}),
        make_event("s1", 3, "tool/call", {"tool": "search_code", "args": "login"}),
    ]
    frame = sse_compat.page_frame(events, stream_id="s1", cursor="1:3")
    assert set(frame) == {"stream_id", "cursor", "events"}
    assert frame["stream_id"] == "s1"
    assert frame["cursor"] == "1:3"
    assert [item["seq"] for item in frame["events"]] == [2, 3]
    assert [item["event"] for item in frame["events"]] == ["done", "step"]

    assert sse_compat.make_cursor(1, 3) == "1:3"
    assert sse_compat.make_cursor(7, 0) == "7:0"
    # generation 语义：本切片无 replace/compact，固定为 1（docs/36 §3.3）。
    assert sse_compat.stream_generation() == 1


# ------------------------------------------------------------ API：page（真实 PG）


@pytest.mark.asyncio(loop_scope="session")
async def test_page_returns_events_after_seq(db_session, stream_id, api_client) -> None:
    await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "定位登录逻辑"}),
            ("assistant/message", {"content": "登录逻辑位于 auth.py:12"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )

    response = await api_client.get(
        f"/api/harness/streams/{stream_id}/page", params={"after_seq": 1}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["stream_id"] == stream_id
    assert [item["seq"] for item in body["events"]] == [2, 3]
    assert [item["event"] for item in body["events"]] == ["done", "step"]
    assert body["cursor"] == "1:3"

    limited = await api_client.get(
        f"/api/harness/streams/{stream_id}/page", params={"after_seq": 1, "limit": 1}
    )
    assert limited.status_code == 200
    assert [item["seq"] for item in limited.json()["events"]] == [2]
    assert limited.json()["cursor"] == "1:2"

    # 已到 head：合法空帧，cursor 回落到请求的 after_seq。
    empty = await api_client.get(f"/api/harness/streams/{stream_id}/page", params={"after_seq": 3})
    assert empty.status_code == 200
    assert empty.json()["events"] == []
    assert empty.json()["cursor"] == "1:3"


@pytest.mark.asyncio(loop_scope="session")
async def test_page_rejects_out_of_range_limit(stream_id, api_client) -> None:
    """越界显式 422（不静默夹取）：gap repair 需要知道 limit 是否被兑现。"""
    url = f"/api/harness/streams/{stream_id}/page"
    for params in ({"after_seq": -1}, {"limit": 0}, {"limit": 201}, {"limit": -5}):
        response = await api_client.get(url, params=params)
        assert response.status_code == 422, params
    assert harness_events.MAX_PAGE_LIMIT == 200


@pytest.mark.asyncio(loop_scope="session")
async def test_page_for_unknown_stream_returns_empty_frame(api_client) -> None:
    missing = f"{STREAM_PREFIX}-missing-{uuid.uuid4().hex}"
    response = await api_client.get(f"/api/harness/streams/{missing}/page")
    assert response.status_code == 200
    assert response.json() == {
        "stream_id": missing,
        "cursor": "1:0",
        "events": [],
        "gap": False,
    }


# ---------------------------------------------------------- API：follow（真实 PG）


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_first_frame_is_baseline(
    db_session, stream_id, api_client, monkeypatch
) -> None:
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.4)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)

    store = await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "定位登录逻辑"}),
            ("assistant/message", {"content": "登录逻辑位于 auth.py:12"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )
    await store.put_projection(
        stream_id,
        harness_events.PROJECTION_TARGET,
        last_seq=3,
        snapshot={"messages": [{"type": "assistant/message"}], "last_seq": 3},
    )
    await db_session.commit()

    async with api_client.stream("GET", f"/api/harness/streams/{stream_id}/follow") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        await response.aread()
        text = response.text

    frames = parse_sse_frames(text)
    assert frames, "follow 必须至少发一帧 baseline"
    name, baseline = frames[0]
    assert name == "baseline"
    assert set(baseline) == {
        "stream_id",
        "generation",
        "header",
        "cursor",
        "tail_page",
        "projection_baseline",
    }
    assert baseline["stream_id"] == stream_id
    assert baseline["generation"] == 1
    assert baseline["cursor"] == "1:3"
    assert [item["seq"] for item in baseline["tail_page"]] == [1, 2, 3]
    assert [item["event"] for item in baseline["tail_page"]] == ["meta", "done", "step"]
    assert baseline["projection_baseline"] is not None
    assert baseline["projection_baseline"]["last_seq"] == 3
    assert baseline["projection_baseline"]["snapshot"] == {
        "messages": [{"type": "assistant/message"}],
        "last_seq": 3,
    }
    # 期间没有新事件：只有 baseline，空转上限到点后自然结束。
    assert [frame_name for frame_name, _ in frames] == ["baseline"]


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_unknown_stream_returns_empty_baseline(api_client, monkeypatch) -> None:
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.3)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)

    missing = f"{STREAM_PREFIX}-missing-{uuid.uuid4().hex}"
    response = await api_client.get(f"/api/harness/streams/{missing}/follow")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")

    frames = parse_sse_frames(response.text)
    assert len(frames) == 1
    name, baseline = frames[0]
    assert name == "baseline"
    assert baseline["stream_id"] == missing
    assert baseline["generation"] == 1
    assert baseline["cursor"] == "1:0"
    assert baseline["tail_page"] == []
    assert baseline["projection_baseline"] is None


@pytest.mark.asyncio(loop_scope="session")
async def test_follow_tail_is_window_tail_not_head_page(
    db_session, stream_id, api_client, monkeypatch
) -> None:
    """尾部窗口是「最后 N 条」而不是「从 0 开始的前 N 条」。"""
    monkeypatch.setattr(harness_events, "FOLLOW_IDLE_TIMEOUT", 0.3)
    monkeypatch.setattr(harness_events, "FOLLOW_POLL_INTERVAL", 0.05)
    monkeypatch.setattr(harness_events, "DEFAULT_PAGE_LIMIT", 2)

    await write_events(
        db_session,
        stream_id,
        [
            ("user/message", {"conversation_id": "conv-1", "text": "一"}),
            ("assistant/message", {"content": "二"}),
            ("tool/call", {"tool": "search_code", "args": "login"}),
        ],
    )

    response = await api_client.get(f"/api/harness/streams/{stream_id}/follow")
    assert response.status_code == 200
    frames = parse_sse_frames(response.text)
    assert len(frames) == 1
    baseline = frames[0][1]
    assert [item["seq"] for item in baseline["tail_page"]] == [2, 3]
    assert baseline["cursor"] == "1:3"

"""H2 退出条件：v1 SSE 逐字段兼容对照（生产输出 vs golden fixture）。

本测试**真实驱动生产路径**：直接调用 ``app.services.chat.stream.stream_answer``
（``POST /workspaces/{id}/chat/stream`` 的同一生成器），再用
``app.api.chat.format_sse`` 把每个 ``(event, payload)`` 序列化成线上 SSE 帧，
解析回 ``(event, payload)`` 后，与
``tests/fixtures/harness_v2/sse_v1_events.json`` 定义的 v1 事件名集合和
``tests/test_harness_v2_contracts.py`` 的 ``SSE_MINIMUM_FIELDS`` 逐字段对照。

对照的四类结论（详见 docs/70）：

1. 生产实际发出的 v1 事件名 ⊆ fixture 定义的 v1 事件名集合；
2. 每种实际事件都包含该事件要求的**全部**最小字段（逐字段断言，不只看事件名）；
3. 事件顺序符合 fixture 记载的顺序约束（``meta`` 首、``done`` 末、``delta`` 在
   ``done`` 前、``step`` / ``todo`` 在 ``done`` 前）；
4. 生产事件可带**额外字段**（向后兼容），但必须落在已登记的白名单内，不静默漂移。

不在 fixture（H0 golden）内、但生产 ``/chat/stream`` 仍会发出的历史传输事件
（``persisted`` / ``reasoning`` / ``part``）单独登记为
:data:`KNOWN_NON_V1_TRANSPORT_EVENTS`，见 docs/70 §3。

真实 DB（``db_session``）落库，清理方式照 ``tests/test_chat_contract.py`` 与
docs/43：按 ``stream_id == 本用例会话 id`` 精确删除 ``ledger_events`` /
``projection_snapshots``，不做全表删除。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agents.gateway import LLMGateway, ToolCall, ToolLLMResult
from app.ai.runtime import env_config
from app.api.chat import format_sse
from app.harness import sse_compat
from app.harness.contracts import LedgerEvent
from app.services.chat import stream as chat_stream
from app.services.chat.stream import stream_answer
from app.services.chat.types import PreparedChat
from test_harness_v2_contracts import SSE_MINIMUM_FIELDS as CONTRACT_MINIMUM_FIELDS

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"

#: 与 ``tests/test_harness_v2_contracts.py::SSE_MINIMUM_FIELDS`` 逐字一致。
#: 此处显式复写一份，并由 ``test_fixture_matches_authority_constants`` 与之反查，
#: 防止 fixture / 契约 / 生产翻译层三者漂移。
SSE_MINIMUM_FIELDS: dict[str, tuple[str, ...]] = {
    "meta": ("conversation_id", "citations", "injection_warnings", "skill", "compacted"),
    "step": ("id", "tool", "status"),
    "todo": ("items",),
    "approval": ("id", "tool", "args"),
    "question": ("id", "question", "options", "allow_free_text"),
    "delta": ("text",),
    "error": ("message",),
    "done": ("conversation_id", "message_id", "citations", "content"),
}

#: 生产 ``/chat/stream`` 仍会发出、但 **H0 golden fixture 未收录**的历史传输事件。
#: 它们不是「未定义的 v1 事件名」，而是 fixture 之外既有的非 v1 传输帧：
#: - ``persisted``：落库完成通知（前端忽略；docs/40、docs/49 §1.2）；
#: - ``reasoning``：推理模型思考片段（前端折叠展示；docs/24、docs/49 §1.2）；
#: - ``part``：有序过程片段（reasoning/text；docs/24、前端 api.ts）。
KNOWN_NON_V1_TRANSPORT_EVENTS: frozenset[str] = frozenset(
    {"persisted", "reasoning", "part"}
)

#: 允许出现的「最小字段之外的额外字段」（向后兼容；docs/70 §2 登记）。
EXPECTED_EXTRA_FIELDS: dict[str, frozenset[str]] = {
    "meta": frozenset(),
    "step": frozenset({"args", "summary"}),
    "todo": frozenset(),
    "approval": frozenset({"server"}),
    "question": frozenset(),
    "delta": frozenset(),
    "error": frozenset(),
    "done": frozenset({"unverified_refs", "rewritten_refs", "changed_files"}),
}

#: 本文件两个场景实际能触达的 v1 事件（其余 fixture 事件走未在本刀覆盖的分支，
#: 见 ``test_fixture_events_not_exercised_are_documented`` 与 docs/70 §4）。
EXPECTED_SCENARIO_V1_EVENTS: frozenset[str] = frozenset(
    {"meta", "step", "todo", "delta", "done"}
)


# --------------------------------------------------------------------- fixture


def _load_fixture() -> dict[str, Any]:
    return json.loads((FIXTURES / "sse_v1_events.json").read_text(encoding="utf-8"))


FIXTURE_EVENT_NAMES: frozenset[str] = frozenset(
    item["event"] for item in _load_fixture()["events"]
)


# --------------------------------------------------------------------- helpers


def _stub_gateway(
    *,
    content: str = "回答正文",
    tokens_in: int = 100,
    tokens_out: int = 50,
) -> MagicMock:
    """与 ``tests/test_chat_contract.py::_stub_gateway`` 同款 stub。"""
    gateway = MagicMock(spec=LLMGateway)
    gateway.configured = True
    gateway.config = env_config()
    gateway.model_for.return_value = "test-model"
    gateway._default_max_tokens.return_value = 2048

    async def _stream(*args, **kwargs):
        for piece in [content[:10], content[10:]]:
            if piece:
                yield "content", piece

    gateway.stream = _stream
    gateway.complete_with_tools = AsyncMock(
        return_value=ToolLLMResult(
            content="",
            model="test-model",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tool_calls=None,
        )
    )
    return gateway


def _stub_prepared(workspace, conversation_id: uuid.UUID, **overrides) -> PreparedChat:
    base = dict(
        conversation_id=conversation_id,
        index_job_id=uuid.UUID(int=0),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "问题"},
        ],
        injection_warnings=[],
        root=str(workspace.root_path),
        workspace_id=workspace.id,
        question="测试问题",
        context_stats={},
        approval_mode="full",
    )
    base.update(overrides)
    return PreparedChat(**base)


async def _make_conversation(db_session, workspace_id: uuid.UUID) -> uuid.UUID:
    """创建一个真实 Conversation，避免消息/ledger 落库时 FK 违反。"""
    from app.models.chat import Conversation

    conv = Conversation(workspace_id=workspace_id, title="sse-v1-compat")
    db_session.add(conv)
    await db_session.commit()
    return conv.id


async def _delete_ledger_rows(db_session, conversation_id: uuid.UUID) -> None:
    """按本用例唯一的会话 id 精确清理其写进 ledger 的事件与投影行（docs/43）。"""
    from sqlalchemy import delete, or_

    from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

    stream_id = str(conversation_id)
    await db_session.execute(
        delete(LedgerEventRecord).where(
            or_(
                LedgerEventRecord.stream_id == stream_id,
                LedgerEventRecord.event_id.like(f"{stream_id}:%"),
            )
        )
    )
    await db_session.execute(
        delete(ProjectionSnapshotRecord).where(
            ProjectionSnapshotRecord.stream_id == stream_id
        )
    )
    await db_session.commit()


async def _collect(prepared: PreparedChat) -> list[tuple[str, dict[str, Any]]]:
    return [item async for item in stream_answer(prepared)]


def _frames(events: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """用生产 ``format_sse`` 序列化再解析，证明线上帧形状与事件名一致。"""
    frames: list[tuple[str, dict[str, Any]]] = []
    for name, payload in events:
        text = format_sse(name, payload)
        assert text.startswith(f"event: {name}\n"), text
        assert text.endswith("\n\n"), text
        header, data = text.rstrip("\n").split("\n", 1)
        assert header == f"event: {name}"
        assert data.startswith("data: "), data
        frames.append((name, json.loads(data[len("data: ") :])))
    return frames


def _assert_minimum_fields(name: str, payload: dict[str, Any]) -> None:
    """逐字段断言：该事件的最小字段一个都不能少。"""
    for field in SSE_MINIMUM_FIELDS[name]:
        assert field in payload, (
            f"事件 {name!r} 缺少最小字段 {field!r}；实际字段={sorted(payload)}"
        )


def _extra_fields(name: str, payload: dict[str, Any]) -> set[str]:
    """返回最小字段之外的额外字段，并断言都在已登记白名单内。"""
    extras = set(payload) - set(SSE_MINIMUM_FIELDS[name])
    allowed = EXPECTED_EXTRA_FIELDS[name]
    assert extras <= allowed, (
        f"事件 {name!r} 出现未登记的额外字段 {sorted(extras - allowed)}；"
        f"已登记白名单={sorted(allowed)}"
    )
    return extras


def _by_name(
    frames: list[tuple[str, dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for name, payload in frames:
        grouped.setdefault(name, []).append(payload)
    return grouped


# ----------------------------------------------------- 权威常量与 fixture 对齐


def test_fixture_matches_authority_constants() -> None:
    """fixture / 契约 SSE_MINIMUM_FIELDS / sse_compat 三处必须逐字一致。"""
    fixture = _load_fixture()
    assert fixture["schema"] == "codehive.sse.v1.compat"
    assert FIXTURE_EVENT_NAMES == set(SSE_MINIMUM_FIELDS)
    assert dict(CONTRACT_MINIMUM_FIELDS) == SSE_MINIMUM_FIELDS
    assert sse_compat.V1_EVENTS == FIXTURE_EVENT_NAMES
    assert dict(sse_compat.V1_MINIMUM_FIELDS) == SSE_MINIMUM_FIELDS


def test_approval_decided_has_no_v1_frame() -> None:
    """``approval/decided`` 在 v1 协议里没有对应帧（sse_compat 返回 None）。

    这是 fixture 事件设计的真实缺口：v1 前端在 ``POST .../interactions`` 决策后
    自行清卡，因此 ledger 的 ``approval/decided`` 不翻译成任何 v1 事件。
    """
    event = LedgerEvent.model_validate(
        {
            "event_id": "evt-decided-1",
            "stream_id": "session-1",
            "stream_kind": "session",
            "seq": 2,
            "type": "approval/decided",
            "actor": "human",
            "workspace_id": "workspace-1",
            "snapshot_id": "snapshot-1",
            "policy_id": "policy-read-only",
            "model_visible": True,
            "payload": {
                "request_id": "request-1",
                "outcome": "allowed-once",
                "decided_seq": 2,
            },
            "created_at": "2026-11-06T00:00:00Z",
        }
    )
    assert sse_compat.to_v1_event(event) is None


# ------------------------------------------------------- 场景 1：无工具普通问答


@pytest.mark.asyncio(loop_scope="session")
async def test_v1_sse_fields_no_tool(db_session, workspace) -> None:
    """① 无工具普通问答：meta → delta* →（persisted）→ done，逐字段对照。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    prepared = _stub_prepared(workspace, conv_id)
    answer = "登录逻辑位于 auth.py:12，这是一段足够长、会被切分成多片的回答正文。"
    gateway = _stub_gateway(content=answer)
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = await _collect(prepared)
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    frames = _frames(events)
    names = [name for name, _ in frames]

    # 条件 1：事件名只能落在 fixture v1 集合或已登记的非 v1 传输事件内。
    assert set(names) <= FIXTURE_EVENT_NAMES | KNOWN_NON_V1_TRANSPORT_EVENTS
    assert set(names) & FIXTURE_EVENT_NAMES == {"meta", "delta", "done"}

    # 条件 3：顺序约束。
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert names.count("done") == 1
    assert names.index("delta") < names.index("done")
    if "persisted" in names:
        assert names.index("persisted") < names.index("done")

    grouped = _by_name(frames)

    # meta：5 个最小字段逐字段断言 + 与生产 PreparedChat 逐字段等值。
    meta = grouped["meta"][0]
    _assert_minimum_fields("meta", meta)
    assert meta["conversation_id"] == str(conv_id)
    assert meta["citations"] == []
    assert isinstance(meta["citations"], list)
    assert meta["injection_warnings"] == []
    assert isinstance(meta["injection_warnings"], list)
    assert meta["skill"] is None
    assert meta["compacted"] is False
    assert _extra_fields("meta", meta) == set()

    # delta：text 必填、非空；所有 delta 拼接包含回答关键片段。
    assert grouped["delta"], "无工具场景应至少产生一个 delta"
    for delta in grouped["delta"]:
        _assert_minimum_fields("delta", delta)
        assert isinstance(delta["text"], str)
        assert delta["text"] != ""
        assert _extra_fields("delta", delta) == set()
    assert "登录逻辑位于" in "".join(item["text"] for item in grouped["delta"])

    # done：4 个最小字段 + 3 个登记过的额外字段逐字段断言。
    done = grouped["done"][0]
    _assert_minimum_fields("done", done)
    assert done["conversation_id"] == str(conv_id)
    uuid.UUID(done["message_id"])  # message_id 是可解析的真实 UUID
    assert isinstance(done["citations"], list)
    assert done["citations"] == []
    assert isinstance(done["content"], str)
    assert "登录逻辑位于" in done["content"]
    assert isinstance(done["unverified_refs"], list)
    assert all(isinstance(item, str) for item in done["unverified_refs"])
    assert done["rewritten_refs"] == 0
    assert done["changed_files"] == []
    assert _extra_fields("done", done) == {
        "unverified_refs",
        "rewritten_refs",
        "changed_files",
    }


# ------------------------------------------------- 场景 2：带工具调用（step/todo）


@pytest.mark.asyncio(loop_scope="session")
async def test_v1_sse_fields_with_tools_step_todo(db_session, workspace) -> None:
    """② 带工具调用：meta → step(running/done) → todo → delta →（persisted）→ done。"""
    conv_id = await _make_conversation(db_session, workspace.id)
    tool_calls = [
        ToolCall(
            id="call-todo-1",
            name="todo_write",
            arguments=json.dumps(
                {"items": [{"content": "定位登录逻辑", "status": "in_progress"}]},
                ensure_ascii=False,
            ),
        )
    ]
    prepared = _stub_prepared(
        workspace,
        conv_id,
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "帮我定位登录逻辑"},
        ],
    )
    gateway = _stub_gateway(content="已完成定位。")
    gateway.complete_with_tools = AsyncMock(
        side_effect=[
            ToolLLMResult(
                content="", model="test-model", tokens_in=10, tokens_out=5, tool_calls=tool_calls
            ),
            ToolLLMResult(content="已完成定位。", model="test-model", tokens_in=20, tokens_out=10),
        ]
    )
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = await _collect(prepared)
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    frames = _frames(events)
    names = [name for name, _ in frames]

    # 条件 1：事件名闭包。
    assert set(names) <= FIXTURE_EVENT_NAMES | KNOWN_NON_V1_TRANSPORT_EVENTS
    assert {"meta", "step", "todo", "delta", "done"} <= set(names)

    # 条件 3：顺序——meta 首、done 末、step/todo/delta 都在 done 前。
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert names.count("done") == 1
    for required in ("step", "todo", "delta"):
        assert names.index(required) < names.index("done")
    assert names.index("step") < names.index("todo")

    grouped = _by_name(frames)

    # meta：最小字段齐全并与会话一致。
    meta = grouped["meta"][0]
    _assert_minimum_fields("meta", meta)
    assert meta["conversation_id"] == str(conv_id)
    assert meta["citations"] == []
    assert meta["injection_warnings"] == []
    assert meta["skill"] is None
    assert meta["compacted"] is False

    # step：两个卡片（running → done），逐字段 + 额外字段白名单。
    steps = grouped["step"]
    assert len(steps) >= 2
    for step in steps:
        _assert_minimum_fields("step", step)
        assert isinstance(step["id"], str) and step["id"]
        assert step["tool"] == "todo_write"
        assert step["status"] in {"running", "done", "error"}
        _extra_fields("step", step)
    assert [step["status"] for step in steps] == ["running", "done"]

    # todo：仅 items 一个最小字段；内容等于工具返回的规范化待办。
    todo = grouped["todo"][0]
    _assert_minimum_fields("todo", todo)
    assert isinstance(todo["items"], list)
    assert todo["items"] == [{"content": "定位登录逻辑", "status": "in_progress"}]
    assert _extra_fields("todo", todo) == set()

    # delta：tool_answer 被作为 delta 发出。
    assert grouped["delta"], "工具场景应至少产生一个 delta"
    for delta in grouped["delta"]:
        _assert_minimum_fields("delta", delta)
        assert isinstance(delta["text"], str) and delta["text"]
    assert any("已完成定位" in item["text"] for item in grouped["delta"])

    # done：终态字段逐字段。
    done = grouped["done"][0]
    _assert_minimum_fields("done", done)
    assert done["conversation_id"] == str(conv_id)
    uuid.UUID(done["message_id"])
    assert isinstance(done["content"], str) and done["content"]
    assert done["changed_files"] == []


# --------------------------------------------- 未覆盖的 fixture 事件（条件 5）


def test_fixture_events_not_exercised_are_documented() -> None:
    """fixture 里未被本刀两个场景触发的 v1 事件，逐项说明（不得静默忽略）。

    本文件的两个场景覆盖 ``meta/step/todo/delta/done``；``approval`` /
    ``question`` / ``error`` 是生产里真实存在但需特定分支才发出的**条件帧**，
    不是「v2 删除的 v1 事件」：

    - ``approval``：技能 ``!command`` 或 MCP/写工具在非 full 权限下触发审批
      （``stream._expand_commands_stream`` / ``tools._run_tool_loop``）；
    - ``question``：模型调用 ``ask_user`` 时触发（``tools._run_tool_loop``）；
    - ``error``：落库失败时发出（``stream._stream_answer`` 的 persist 异常分支）。

    另：ledger 侧 ``approval/decided`` 在 v1 协议里本就无对应帧
    （见 ``test_approval_decided_has_no_v1_frame``）。
    """
    uncovered = FIXTURE_EVENT_NAMES - EXPECTED_SCENARIO_V1_EVENTS
    assert uncovered == {"approval", "question", "error"}
    # 三个「未覆盖」事件仍是 v1 合法事件（在 fixture 与 sse_compat 中均有定义）。
    assert uncovered <= sse_compat.V1_EVENTS

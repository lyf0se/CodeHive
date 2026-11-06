"""H0 golden 真实行为补全：fork / compact / export、SSE 审批、引用校验、测试沙箱、四臂。

golden fixture 位于 ``tests/fixtures/harness_v2/``：
``fork_compact_export.json``、``sse_approval_events.json``、
``citation_verification.json``、``test_sandbox_command_result.json``、
``run_four_arms_structural.json``。本文件**真实驱动**对应实现（真实 Postgres 会话 /
真实 SSE 生成器 / 真实验证函数 / 真实 subprocess / 真实四臂调度链），逐字段断言
fixture 中冻结的形状与判定矩阵，不用手写期望值自证。

冻结来源：
- ``app/services/chat/fork.py:18``、``app/services/chat/extras.py:48,92``
- ``app/api/chat.py:37,137,148,204,287``
- ``app/services/chat/stream.py:442,457``、``app/agents/interactions.py:29-59``
- ``app/kb/citations.py:57,126,183``
- ``app/harness/sandbox.py:177,222,312,322``
- ``app/harness/benchmark_arms.py:58,86,220,254``、``app/harness/presets.py:278``

边界：测试沙箱与四臂是**结构性 golden**（执行边界 / 调度层），只冻结字段形状、
超时语义与图结构；真实 LLM 文本、召回质量（mrr/top1）不在冻结范围，四臂的
``duration_ms`` / ``spec_hash`` 因每次运行不同也显式不冻结。LLM 与 ``!command``
的 shell 输出按既有测试手法打桩，因为它们不是对应 fixture 的对象。

不写产品代码、不建表、不 mock 掉被测语义。
"""

from __future__ import annotations

import json
import re
import sys
import uuid
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_type_hints
from unittest.mock import MagicMock

import pytest
from sqlalchemy import delete, select

from app.agents import interactions
from app.api.chat import (
    ForkRequest,
    compact_conversation_route,
    export_conversation_route,
    fork_conversation_route,
    format_sse,
    router,
)
from app.core.errors import AppError, app_error_handler
from app.harness.benchmark_arms import ARMS, compare_arms, run_all_arms
from app.harness.contracts import Enforcement
from app.harness.sandbox import CommandResult, SubprocessSandbox
from app.kb.citations import rewrite_citations, verify_references
from app.models.chat import Conversation, Message
from app.models.index import IndexJob, RepoFile
from app.services.chat import stream as chat_stream
from app.services.chat.extras import COMPACT_SYSTEM, compact_conversation, export_conversation
from app.services.chat.fork import fork_conversation
from app.services.chat.persist import _conversation_out
from app.services.chat.types import PreparedChat

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"
REPO_ROOT = Path(__file__).resolve().parents[2]


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


FORK_GOLDEN = load_fixture("fork_compact_export.json")
SSE_GOLDEN = load_fixture("sse_approval_events.json")
CITATION_GOLDEN = load_fixture("citation_verification.json")
SANDBOX_GOLDEN = load_fixture("test_sandbox_command_result.json")
ARMS_GOLDEN = load_fixture("run_four_arms_structural.json")

MESSAGE_SPECS: list[dict[str, Any]] = [
    {
        "role": "user",
        "content": "定位登录逻辑",
        "citations": [{"path": "backend/app/auth.py", "start_line": 12, "end_line": 20}],
        "tokens_in": 11,
        "tokens_out": 0,
    },
    {
        "role": "assistant",
        "content": "登录逻辑在 backend/app/auth.py:12-20",
        "steps": [{"id": "step-1", "tool": "search_code", "status": "done"}],
        "todos": [{"content": "补充测试", "status": "pending"}],
        "changed_files": [{"path": "backend/app/auth.py", "status": "M"}],
        "tokens_in": 30,
        "tokens_out": 40,
    },
    {
        "role": "user",
        "content": "再补一个边界用例",
        "tokens_in": 7,
        "tokens_out": 0,
    },
]


# --------------------------------------------------------------------- helpers


async def _make_conversation(
    db_session, workspace_id: uuid.UUID, *, title: str = "golden-会话"
) -> Conversation:
    conversation = Conversation(workspace_id=workspace_id, title=title)
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    return conversation


async def _add_messages(
    db_session, conversation_id: uuid.UUID, specs: list[dict[str, Any]]
) -> list[Message]:
    """显式给每条消息不同的 created_at，避免 server_default 同事务取同一时间。"""
    base = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    rows: list[Message] = []
    for index, spec in enumerate(specs):
        created = base + timedelta(minutes=index)
        row = Message(
            conversation_id=conversation_id,
            role=spec["role"],
            content=spec["content"],
            citations=spec.get("citations", []),
            steps=spec.get("steps", []),
            todos=spec.get("todos", []),
            changed_files=spec.get("changed_files", []),
            tokens_in=spec.get("tokens_in", 0),
            tokens_out=spec.get("tokens_out", 0),
            created_at=created,
            updated_at=created,
        )
        db_session.add(row)
        rows.append(row)
    await db_session.commit()
    for row in rows:
        await db_session.refresh(row)
    return rows


def _forked_ids(forked: Any, original_id: uuid.UUID) -> list[uuid.UUID]:
    return [original_id, *([forked.id] if forked is not None else [])]


async def _purge_conversations(db_session, conversation_ids: list[uuid.UUID]) -> None:
    if not conversation_ids:
        return
    await db_session.execute(
        delete(Message).where(Message.conversation_id.in_(conversation_ids))
    )
    await db_session.execute(
        delete(Conversation).where(Conversation.id.in_(conversation_ids))
    )
    await db_session.commit()


async def _purge_ledger(db_session, conversation_id: uuid.UUID) -> None:
    from sqlalchemy import or_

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


def _routes() -> dict[tuple[str, str], Any]:
    return {
        (route.path, method): route
        for route in router.routes
        for method in getattr(route, "methods", set())
    }


class _FakeResult:
    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, int]]:
        return self._rows

    def scalars(self):
        return iter([row[0] for row in self._rows])


class _FakeSession:
    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    async def execute(self, statement: Any):  # noqa: ANN001 - 只用于测试
        return _FakeResult(self._rows)


def _write_workspace_files(root: Path, files: dict[str, int]) -> None:
    for relative, lines in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("".join(f"line{index}\n" for index in range(lines)), encoding="utf-8")


def _sequence(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """把事件流投影成 fixture 里的 ``event`` / ``step:status`` 记号。"""
    return [
        f"{name}:{payload.get('status')}" if name == "step" else name
        for name, payload in events
    ]


def _prepared_chat(
    root: Path, *, approval_mode: str, commands: list[str]
) -> PreparedChat:
    return PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.UUID(int=0),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "技能正文 <<skill-command:0>>"}],
        injection_warnings=[],
        root=str(root),
        skill_commands=list(commands),
        skill_message_index=0,
        question="跑一下技能命令",
        approval_mode=approval_mode,
    )


class _CompactGateway:
    """``LLMGateway.complete`` 的最小桩：记录入参并返回固定 content。"""

    configured = True

    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []

    async def complete(self, messages, **kwargs):  # noqa: ANN001 - 只用于测试
        self.calls.append((messages, kwargs))
        return SimpleNamespace(content=self.content)


def _fixture_names() -> set[str]:
    return {path.name for path in FIXTURES.glob("*.json")}


def _assert_sources_exist(golden: dict[str, Any]) -> None:
    """fixture 里声明的 ``文件:行号`` 来源必须真实存在（防设计稿转抄）。"""
    for source in golden["sources"].values():
        module, _, line = source.partition(":")
        assert (REPO_ROOT / module).is_file(), source
        assert line.split()[0].isdigit(), source


# ------------------------------------------------------- fixture 自身的形状


def test_new_golden_fixtures_are_present_and_documented() -> None:
    names = _fixture_names()
    for name in (
        "fork_compact_export.json",
        "sse_approval_events.json",
        "citation_verification.json",
    ):
        assert name in names
    assert FORK_GOLDEN["schema"] == "codehive.harness.v2.h0.fork_compact_export"
    assert SSE_GOLDEN["schema"] == "codehive.harness.v2.h0.sse_approval"
    assert CITATION_GOLDEN["schema"] == "codehive.harness.v2.h0.citation_verification"
    for golden in (FORK_GOLDEN, SSE_GOLDEN, CITATION_GOLDEN):
        for source in golden["sources"].values():
            module, _, line = source.partition(":")
            assert (REPO_ROOT / module).is_file(), source
            assert line.split()[0].isdigit(), source


# ------------------------------------------------------- fork / compact / export


def test_routes_match_golden_endpoints() -> None:
    routes = _routes()
    fork_route = routes[(FORK_GOLDEN["fork"]["endpoint"]["path"], "POST")]
    assert fork_route.response_model.__name__ == FORK_GOLDEN["fork"]["endpoint"][
        "response_model"
    ]
    compact_route = routes[(FORK_GOLDEN["compact"]["endpoint"]["path"], "POST")]
    assert compact_route.response_model is dict
    export_route = routes[(FORK_GOLDEN["export"]["endpoint"]["path"], "GET")]
    assert export_route.response_model is None


@pytest.mark.asyncio(loop_scope="session")
async def test_fork_route_response_shape_and_state_copy(db_session, workspace) -> None:
    golden = FORK_GOLDEN["fork"]
    original = await _make_conversation(db_session, workspace.id, title="修复登录缺陷")
    original.goal = "旧目标"
    original.summary = "旧摘要"
    original.summary_count = 2
    await db_session.commit()
    messages = await _add_messages(db_session, original.id, MESSAGE_SPECS)
    forked: Conversation | None = None
    try:
        forked = await fork_conversation(db_session, workspace.id, original.id)
        payload = _conversation_out(forked).model_dump(mode="json")

        assert set(payload) == set(golden["response_fields"])
        assert payload["title"] == golden["title"]["prefix"] + original.title
        assert len(payload["title"]) <= golden["title"]["max_len"]
        assert payload["goal"] == golden["reset"]["goal"]
        assert payload["archived_at"] is None
        assert forked.summary == golden["reset"]["summary"]
        assert forked.summary_count == golden["reset"]["summary_count"]

        copied = list(
            (
                await db_session.execute(
                    select(Message)
                    .where(Message.conversation_id == forked.id)
                    .order_by(Message.created_at, Message.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(copied) == len(messages)
        for source, target in zip(messages, copied, strict=True):
            for field in golden["copied_message_fields"]:
                assert getattr(target, field) == getattr(source, field), field
            assert target.agent_run_id is None

        # 原会话不受影响
        assert original.summary == "旧摘要"
        assert original.summary_count == 2
        assert len(
            (
                await db_session.execute(
                    select(Message).where(Message.conversation_id == original.id)
                )
            )
            .scalars()
            .all()
        ) == len(messages)
    finally:
        await _purge_conversations(db_session, _forked_ids(forked, original.id))


@pytest.mark.asyncio(loop_scope="session")
async def test_fork_route_truncates_through_message_inclusive(db_session, workspace) -> None:
    golden = FORK_GOLDEN["fork"]
    original = await _make_conversation(db_session, workspace.id, title="分叉 · 已分叉标题")
    messages = await _add_messages(db_session, original.id, MESSAGE_SPECS)
    forked = None
    try:
        # 直接驱动路由函数：请求体 ForkRequest、响应模型 ConversationOut
        forked = await fork_conversation_route(
            workspace.id,
            original.id,
            payload=ForkRequest(message_id=messages[1].id),
            db=db_session,
        )
        # 标题前缀幂等：已带前缀不再叠加
        assert forked.title == "分叉 · 已分叉标题"
        assert forked.goal == golden["reset"]["goal"]
        copied = list(
            (
                await db_session.execute(
                    select(Message)
                    .where(Message.conversation_id == forked.id)
                    .order_by(Message.created_at, Message.id)
                )
            )
            .scalars()
            .all()
        )
        assert [item.content for item in copied] == [
            MESSAGE_SPECS[0]["content"],
            MESSAGE_SPECS[1]["content"],
        ]
    finally:
        await _purge_conversations(db_session, _forked_ids(forked, original.id))


@pytest.mark.asyncio(loop_scope="session")
async def test_fork_route_errors_match_golden_envelope(db_session, workspace) -> None:
    golden = FORK_GOLDEN["fork"]["errors"]
    original = await _make_conversation(db_session, workspace.id)
    other = await _make_conversation(db_session, workspace.id)
    other_messages = await _add_messages(db_session, other.id, MESSAGE_SPECS[:1])
    try:
        with pytest.raises(AppError) as missing:
            await fork_conversation(db_session, workspace.id, uuid.uuid4())
        assert (missing.value.status_code, missing.value.code) == (
            golden[0]["status"],
            golden[0]["code"],
        )
        response = await app_error_handler(None, missing.value)
        body = json.loads(response.body)
        assert set(body) == set(FORK_GOLDEN["error_envelope"]["body_keys"])
        assert set(body["error"]) == set(FORK_GOLDEN["error_envelope"]["error_keys"])
        assert body["error"]["details"] == FORK_GOLDEN["error_envelope"]["details_default"]

        with pytest.raises(AppError) as wrong_workspace:
            await fork_conversation(db_session, uuid.uuid4(), original.id)
        assert wrong_workspace.value.code == golden[0]["code"]

        with pytest.raises(AppError) as unknown_message:
            await fork_conversation(
                db_session, workspace.id, original.id, message_id=other_messages[0].id
            )
        assert (unknown_message.value.status_code, unknown_message.value.code) == (
            golden[1]["status"],
            golden[1]["code"],
        )
    finally:
        await _purge_conversations(db_session, [original.id, other.id])


@pytest.mark.asyncio(loop_scope="session")
async def test_compact_route_too_short_keeps_state(db_session, workspace, monkeypatch) -> None:
    golden = FORK_GOLDEN["compact"]
    conversation = await _make_conversation(db_session, workspace.id)
    conversation.summary = "旧摘要"
    conversation.summary_count = 2
    await db_session.commit()
    await _add_messages(db_session, conversation.id, MESSAGE_SPECS + MESSAGE_SPECS[:1])
    assert len(MESSAGE_SPECS) + 1 == golden["keep_recent_default"]

    def _no_gateway() -> None:
        raise AssertionError("too_short 分支不得调用 LLM")

    monkeypatch.setattr("app.agents.gateway.LLMGateway", _no_gateway)
    try:
        result = await compact_conversation_route(
            workspace.id, conversation.id, db=db_session
        )
        assert result == {
            "compacted": golden["too_short"]["compacted"],
            "summary_count": 2,
            "summary": "旧摘要",
            "reason": golden["too_short"]["reason"],
        }
        assert set(result) == set(golden["response_fields"])
        await db_session.refresh(conversation)
        assert conversation.summary == "旧摘要"
        assert conversation.summary_count == 2
    finally:
        await _purge_conversations(db_session, [conversation.id])


@pytest.mark.asyncio(loop_scope="session")
async def test_compact_route_freezes_summary_and_transcript_tail(
    db_session, workspace, monkeypatch
) -> None:
    golden = FORK_GOLDEN["compact"]
    conversation = await _make_conversation(db_session, workspace.id)
    specs = [
        {"role": "user", "content": "A" * 20000},
        {"role": "assistant", "content": "B"},
        {"role": "user", "content": "C"},
        {"role": "assistant", "content": "D"},
        {"role": "user", "content": "E"},
        {"role": "assistant", "content": "F"},
    ]
    await _add_messages(db_session, conversation.id, specs)
    gateway = _CompactGateway("  - 结论A\n- 改动B  ")
    monkeypatch.setattr("app.agents.gateway.LLMGateway", lambda: gateway)
    try:
        result = await compact_conversation(db_session, workspace.id, conversation.id)
        expected_count = len(specs) - golden["keep_recent_default"]
        assert result["compacted"] == expected_count
        assert result["summary_count"] == expected_count
        assert result["reason"] == golden["compacted"]["reason"]
        assert result["summary"] == "- 结论A\n- 改动B"

        messages, kwargs = gateway.calls[-1]
        assert messages[0]["content"] == COMPACT_SYSTEM
        transcript = messages[1]["content"]
        assert transcript.startswith("user: ")
        assert len(transcript) == golden["compacted"]["transcript_max_chars"]
        assert kwargs["temperature"] == golden["compacted"]["llm_call"]["temperature"]
        await db_session.refresh(conversation)
        assert conversation.summary == "- 结论A\n- 改动B"
        assert conversation.summary_count == expected_count
    finally:
        await _purge_conversations(db_session, [conversation.id])


@pytest.mark.asyncio(loop_scope="session")
async def test_compact_route_empty_model_summary_is_502(db_session, workspace, monkeypatch) -> None:
    golden = FORK_GOLDEN["compact"]["errors"][1]
    conversation = await _make_conversation(db_session, workspace.id)
    await _add_messages(db_session, conversation.id, MESSAGE_SPECS + MESSAGE_SPECS)
    gateway = _CompactGateway("   \n  ")
    monkeypatch.setattr("app.agents.gateway.LLMGateway", lambda: gateway)
    try:
        with pytest.raises(AppError) as error:
            await compact_conversation(db_session, workspace.id, conversation.id)
        assert (error.value.status_code, error.value.code) == (
            golden["status"],
            golden["code"],
        )
        await db_session.refresh(conversation)
        assert conversation.summary == ""
        assert conversation.summary_count == 0
    finally:
        await _purge_conversations(db_session, [conversation.id])


@pytest.mark.asyncio(loop_scope="session")
async def test_export_route_markdown_and_json_shapes(db_session, workspace) -> None:
    golden = FORK_GOLDEN["export"]
    conversation = await _make_conversation(db_session, workspace.id, title="导出会话")
    conversation.summary = "摘要S"
    conversation.summary_count = 2
    await db_session.commit()
    rows = await _add_messages(
        db_session,
        conversation.id,
        [
            {"role": "user", "content": "问题"},
            {"role": "assistant", "content": "回答"},
            {"role": "system", "content": "系统提示"},
        ],
    )
    try:
        markdown, service_media = await export_conversation(
            db_session, workspace.id, conversation.id
        )
        assert service_media == golden["formats"]["md"]["service_media_type"]
        assert markdown == (
            "# 导出会话\n\n"
            "## 你\n\n问题\n\n"
            "## CodeHive\n\n回答\n\n"
            "## 系统\n\n系统提示\n"
        )

        content, media_type = await export_conversation(
            db_session, workspace.id, conversation.id, fmt="json"
        )
        payload = json.loads(content)
        assert media_type == golden["formats"]["json"]["service_media_type"]
        assert set(payload) == set(golden["formats"]["json"]["top_level_fields"])
        assert payload["id"] == str(conversation.id)
        assert payload["title"] == "导出会话"
        assert payload["summary"] == "摘要S"
        assert payload["summary_count"] == 2
        assert payload["created_at"] == conversation.created_at.isoformat()
        assert [item["role"] for item in payload["messages"]] == [
            "user",
            "assistant",
            "system",
        ]
        for index, item in enumerate(payload["messages"]):
            assert set(item) == set(golden["formats"]["json"]["message_fields"])
            assert datetime.fromisoformat(item["created_at"]) == rows[index].created_at

        response = await export_conversation_route(
            workspace.id, conversation.id, fmt="json", db=db_session
        )
        assert response.media_type == golden["formats"]["json"]["media_type"]
        assert response.headers["content-disposition"] == (
            golden["headers"]["content_disposition"]
            .replace("{conversation_id}", str(conversation.id))
            .replace("{fmt}", "json")
        )

        # 未知 fmt 退回 Markdown 渲染，但 filename 后缀仍用传入值
        fallback, fallback_media = await export_conversation(
            db_session, workspace.id, conversation.id, fmt="txt"
        )
        assert fallback == markdown
        assert fallback_media == golden["formats"]["md"]["service_media_type"]
    finally:
        await _purge_conversations(db_session, [conversation.id])


@pytest.mark.asyncio(loop_scope="session")
async def test_export_with_goal_line_and_missing_conversation(db_session, workspace) -> None:
    golden = FORK_GOLDEN["export"]
    conversation = await _make_conversation(db_session, workspace.id, title="目标会话")
    conversation.goal = "目标G"
    await db_session.commit()
    await _add_messages(db_session, conversation.id, [{"role": "user", "content": "问"}])
    try:
        markdown, _ = await export_conversation(db_session, workspace.id, conversation.id)
        assert markdown == "# 目标会话\n\n> 目标：目标G\n\n## 你\n\n问\n"

        error = golden["errors"][0]
        with pytest.raises(AppError) as missing:
            await export_conversation(db_session, workspace.id, uuid.uuid4())
        assert (missing.value.status_code, missing.value.code) == (
            error["status"],
            error["code"],
        )
    finally:
        await _purge_conversations(db_session, [conversation.id])


# --------------------------------------------------------------- SSE 审批


def test_sse_frame_is_single_line_json() -> None:
    payload = {"id": "approval-1", "tool": "skill_command", "args": "多行\n命令"}
    frame = format_sse("approval", payload)
    assert frame == f"event: approval\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    header, data = frame.strip().split("\n", 1)
    assert header == "event: approval"
    assert "\n" not in data
    assert json.loads(data[len("data: ") :]) == payload
    assert SSE_GOLDEN["frame"]["format"] == "event: {event}\ndata: {json}\n\n"


def test_sse_approval_mode_matrix_matches_golden() -> None:
    samples = SSE_GOLDEN["sample_commands"]
    assert chat_stream._needs_command_approval("ask", samples["safe"]) is True
    assert chat_stream._needs_command_approval("ask", samples["dangerous"]) is True
    for case in SSE_GOLDEN["approval_modes"]:
        for kind, command_key in (
            ("safe_command", "safe"),
            ("dangerous_command", "dangerous"),
        ):
            expected = case[kind]["requires_approval"]
            actual = chat_stream._needs_command_approval(
                case["mode"], samples[command_key]
            )
            assert actual is expected, (case["mode"], kind)


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_approval_denied_is_fail_closed_without_side_effects(
    tmp_path: Path, monkeypatch
) -> None:
    golden = SSE_GOLDEN
    command = golden["sample_commands"]["safe"]
    calls: list[tuple[Path, str]] = []

    async def _forbidden(root: Path, text: str) -> str:
        calls.append((root, text))
        raise AssertionError("审批被拒绝时不得执行命令")

    monkeypatch.setattr(chat_stream, "run_command", _forbidden)
    prepared = _prepared_chat(tmp_path, approval_mode="ask", commands=[command])

    stream = chat_stream._expand_commands_stream(prepared)
    running = await anext(stream)
    assert running[0] == "step"
    assert running[1]["status"] == "running"
    assert running[1]["tool"] == golden["ordering"]["step_tool"]
    assert running[1]["args"] == command

    name, payload = await anext(stream)
    assert name == "approval"
    assert set(payload) == set(golden["approval_event"]["required_fields"])
    assert set(golden["approval_event"]["v1_minimum_fields"]) <= set(payload)
    assert re.fullmatch(golden["approval_event"]["id_format"], payload["id"])
    assert payload["tool"] == golden["approval_event"]["tool_for_skill_command"]
    assert payload["server"] == golden["approval_event"]["server_for_skill_command"]
    assert payload["args"] == command
    assert calls == []

    assert interactions.resolve(payload["id"], approved=False) is True
    closing = await anext(stream)
    assert closing[0] == "step"
    assert closing[1]["id"] == running[1]["id"]
    assert closing[1]["status"] == golden["denied"]["step_status"]
    assert closing[1]["summary"] == golden["denied"]["step_summary"]
    assert len(calls) == golden["zero_side_effects_before_approval"][
        "run_command_calls_before_decision"
    ]
    assert calls == []
    with pytest.raises(StopAsyncIteration):
        await anext(stream)

    assert golden["denied"]["command_block_contains"] in prepared.messages[0]["content"]
    assert "<<skill-command:0>>" not in prepared.messages[0]["content"]


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_approval_none_decision_is_also_denied(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    async def _forbidden(root: Path, text: str) -> str:
        calls.append(text)
        raise AssertionError("approved=None 不得执行命令")

    monkeypatch.setattr(chat_stream, "run_command", _forbidden)
    prepared = _prepared_chat(tmp_path, approval_mode="ask", commands=["pytest -q"])
    stream = chat_stream._expand_commands_stream(prepared)
    await anext(stream)
    _, payload = await anext(stream)
    assert interactions.resolve(payload["id"], approved=None) is True
    closing = await anext(stream)
    assert closing[1]["status"] == SSE_GOLDEN["denied"]["step_status"]
    assert calls == []
    await stream.aclose()


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_approval_approved_runs_command_exactly_once(
    tmp_path: Path, monkeypatch
) -> None:
    golden = SSE_GOLDEN
    output = "PASSED" * 40  # 320 字符，用来冻结 summary 截断
    calls: list[tuple[Path, str]] = []

    async def _run(root: Path, text: str) -> str:
        calls.append((root, text))
        return output

    monkeypatch.setattr(chat_stream, "run_command", _run)
    prepared = _prepared_chat(tmp_path, approval_mode="ask", commands=["pytest -q"])
    stream = chat_stream._expand_commands_stream(prepared)
    running = await anext(stream)
    _, payload = await anext(stream)
    assert interactions.resolve(payload["id"], approved=True) is True
    closing = await anext(stream)

    assert calls == [(tmp_path, "pytest -q")]
    assert closing[1]["id"] == running[1]["id"]
    assert closing[1]["status"] == golden["approved"]["step_status"]
    assert closing[1]["summary"] == output[:120]
    block = golden["approved"]["command_block_wraps_output"].replace(
        "{command}", "pytest -q"
    )
    assert block in prepared.messages[0]["content"]
    assert output in prepared.messages[0]["content"]
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_approval_skipped_in_full_mode(tmp_path: Path, monkeypatch) -> None:
    calls: list[str] = []

    async def _run(root: Path, text: str) -> str:
        calls.append(text)
        return "ok"

    monkeypatch.setattr(chat_stream, "run_command", _run)
    prepared = _prepared_chat(tmp_path, approval_mode="full", commands=["pytest -q"])
    events = [item async for item in chat_stream._expand_commands_stream(prepared)]
    assert _sequence(events) == SSE_GOLDEN["sequences"]["no_approval"]
    assert [payload["status"] for _, payload in events] == ["running", "done"]
    assert calls == ["pytest -q"]


@pytest.mark.asyncio(loop_scope="session")
async def test_interaction_decision_protocol_is_fail_closed() -> None:
    golden = SSE_GOLDEN["decision_protocol"]
    assert interactions.resolve("missing-interaction", approved=True) is False

    item = interactions.create("approval", {"tool": "skill_command", "args": "pytest -q"})
    assert interactions.resolve(item.id, approved=True) is True
    assert await interactions.wait(item) == {"approved": True, "answer": None}
    assert interactions.resolve(item.id, approved=True) is golden["resolve_rules"][
        "already_resolved"
    ]

    pending = interactions.create("approval", {"tool": "skill_command", "args": "x"})
    assert await interactions.wait(pending, timeout=0.01) is None
    assert interactions.resolve(pending.id, approved=True) is False


@pytest.mark.asyncio(loop_scope="session")
async def test_sse_approval_precedes_done_in_full_stream(
    db_session, workspace, tmp_path: Path, monkeypatch
) -> None:
    golden = SSE_GOLDEN
    conversation = await _make_conversation(db_session, workspace.id)
    prepared = _prepared_chat(tmp_path, approval_mode="ask", commands=["pytest -q"])
    prepared.workspace_id = workspace.id
    prepared.conversation_id = conversation.id

    gateway = MagicMock()
    gateway.configured = False

    async def _run(root: Path, text: str) -> str:
        return "PASSED"

    monkeypatch.setattr(chat_stream, "LLMGateway", lambda: gateway)
    monkeypatch.setattr(chat_stream, "run_command", _run)

    events: list[tuple[str, dict[str, Any]]] = []
    stream = chat_stream.stream_answer(prepared)
    try:
        while True:
            try:
                event, payload = await anext(stream)
            except StopAsyncIteration:
                break
            events.append((event, payload))
            if event == "approval":
                assert interactions.resolve(payload["id"], approved=True) is True
    finally:
        await stream.aclose()
        await _purge_ledger(db_session, conversation.id)
        await _purge_conversations(db_session, [conversation.id])

    names = [name for name, _ in events]
    assert _sequence(events) == golden["sequences"]["full_stream_approved_without_llm"]
    assert names[-1] == "done"
    approval_index = names.index("approval")
    assert approval_index < names.index("done")
    steps = [payload for name, payload in events if name == "step"]
    assert [item["status"] for item in steps] == ["running", "done"]
    assert len({item["id"] for item in steps}) == 1


# ------------------------------------------------------------- 引用校验


@pytest.mark.parametrize(
    "case", CITATION_GOLDEN["verify_cases"], ids=lambda item: item["name"]
)
@pytest.mark.asyncio(loop_scope="session")
async def test_citation_verification_golden_matrix(case: dict[str, Any], tmp_path: Path) -> None:
    _write_workspace_files(tmp_path, case["workspace_files"])
    rows = [(item["path"], item["line_count"]) for item in case["repo_files"]]
    root = tmp_path if case["use_root"] else None

    check = await verify_references(_FakeSession(rows), uuid.uuid4(), case["text"], root)

    expected = case["expected"]
    assert check.total == expected["total"]
    assert [ref.path for ref in check.valid] == expected["valid"]
    assert check.unverified == expected["unverified"]
    assert check.unverified_count == len(expected["unverified"])


@pytest.mark.parametrize(
    "case", CITATION_GOLDEN["rewrite_cases"], ids=lambda item: item["name"]
)
def test_citation_rewrite_golden(case: dict[str, Any]) -> None:
    text, mapping = rewrite_citations(
        case["text"], case["known_paths"], case["workspace_paths"]
    )
    assert mapping == case["expected"]["mapping"]
    assert text == case["expected"]["text"]


@pytest.mark.asyncio(loop_scope="session")
async def test_citation_verification_against_real_repo_rows(db_session, workspace) -> None:
    """同一矩阵在真实 Postgres 的 files 行上复跑，冻结「假 session 与真库一致」。"""
    cases = [case for case in CITATION_GOLDEN["verify_cases"] if not case["use_root"]]
    job = IndexJob(workspace_id=workspace.id, status="completed")
    db_session.add(job)
    await db_session.flush()
    seen: dict[str, int] = {}
    for case in cases:
        for item in case["repo_files"]:
            seen[item["path"]] = item["line_count"]
    for path, line_count in seen.items():
        db_session.add(
            RepoFile(
                index_job_id=job.id,
                workspace_id=workspace.id,
                path=path,
                line_count=line_count,
                size_bytes=line_count * 10,
            )
        )
    await db_session.commit()
    try:
        for case in cases:
            check = await verify_references(db_session, job.id, case["text"])
            expected = case["expected"]
            assert check.total == expected["total"], case["name"]
            assert [ref.path for ref in check.valid] == expected["valid"], case["name"]
            assert check.unverified == expected["unverified"], case["name"]
    finally:
        await db_session.execute(delete(RepoFile).where(RepoFile.index_job_id == job.id))
        await db_session.execute(delete(IndexJob).where(IndexJob.id == job.id))
        await db_session.commit()


# --------------------------------------------------------------- 测试沙箱
#
# 结构性 golden（执行边界）：冻结 CommandResult 字段集合/顺序/类型、ok 派生语义、
# 超时映射（timed_out=True + returncode=-1）与 SubprocessSandbox 的能力事实。
# 不冻结命令输出内容与 duration_s 数值；DockerSandbox 需真实 Docker，不在本冻结范围。

_TYPE_NAMES = {
    int: "int",
    str: "str",
    float: "float",
    bool: "bool",
    Enforcement: "Enforcement",
}


def _sandbox_case(name: str) -> dict[str, Any]:
    return next(case for case in SANDBOX_GOLDEN["cases"] if case["name"] == name)


def _sandbox_argv(case: dict[str, Any]) -> list[str]:
    return [
        sys.executable if argument == "{python}" else argument
        for argument in case["argv"]
    ]


def test_command_result_contract_matches_golden() -> None:
    _assert_sources_exist(SANDBOX_GOLDEN)
    expected = SANDBOX_GOLDEN["result_fields"]

    hints = get_type_hints(CommandResult)
    actual = [
        {"name": field.name, "type": _TYPE_NAMES[hints[field.name]]}
        for field in fields(CommandResult)
    ]
    assert actual == expected
    assert [item["name"] for item in actual] == [item["name"] for item in expected]
    for name in SANDBOX_GOLDEN["derived_properties"]:
        assert isinstance(getattr(CommandResult, name), property)
    assert {member.value for member in Enforcement} == set(
        SANDBOX_GOLDEN["enforcement_values"].values()
    )


def test_subprocess_sandbox_availability_matches_golden() -> None:
    golden = SANDBOX_GOLDEN["provider"]
    provider = SubprocessSandbox()
    availability = provider.availability()

    assert provider.name == golden["name"]
    assert availability.full is golden["availability"]["full"]
    assert availability.partial is golden["availability"]["partial"]
    assert availability.enforcement is Enforcement.PARTIAL
    assert availability.enforcement.value == golden["availability"]["enforcement"]


@pytest.mark.asyncio(loop_scope="session")
async def test_subprocess_sandbox_success_matches_golden() -> None:
    case = _sandbox_case("success")
    result = await SubprocessSandbox().run_command(_sandbox_argv(case))
    expected = case["expected"]

    assert type(result) is CommandResult
    assert [field.name for field in fields(result)] == [
        item["name"] for item in SANDBOX_GOLDEN["result_fields"]
    ]
    assert type(result.returncode) is int
    assert result.returncode == expected["returncode"]
    assert type(result.stdout) is str
    assert result.stdout == expected["stdout"]
    assert type(result.stderr) is str
    assert result.stderr == expected["stderr"]
    assert type(result.duration_s) is float
    assert result.duration_s >= 0
    assert type(result.timed_out) is bool
    assert result.timed_out is expected["timed_out"]
    assert result.enforcement is Enforcement.PARTIAL
    assert result.enforcement.value == expected["enforcement"]
    assert result.ok is expected["ok"]


@pytest.mark.asyncio(loop_scope="session")
async def test_subprocess_sandbox_timeout_matches_golden() -> None:
    case = _sandbox_case("timeout")
    result = await SubprocessSandbox().run_command(
        _sandbox_argv(case), timeout_s=case["timeout_s"]
    )
    expected = case["expected"]

    # 超时不得抛出异常，而是映射为 timed_out=True 且 returncode=-1（sandbox.py:181）
    assert type(result) is CommandResult
    assert result.timed_out is expected["timed_out"]
    assert result.returncode == expected["returncode"]
    assert type(result.returncode) is int
    assert result.stdout == expected["stdout"]
    assert result.stderr == expected["stderr"]
    assert result.enforcement is Enforcement.PARTIAL
    assert result.ok is expected["ok"]
    # duration_s 数值不冻结，只证明它在超时点附近收敛（远小于命令自身 sleep 的 30s）
    assert type(result.duration_s) is float
    assert 0 < result.duration_s < 30


# --------------------------------------------- AgentRun 四臂（结构性 golden）


@pytest.mark.asyncio(loop_scope="session")
async def test_four_arms_structural_golden_matches_real_run() -> None:
    """结构性 golden（调度层）；真实 LLM 文本/质量不在冻结范围。

    真实驱动 ``run_all_arms``（默认注册表 = ``build_real_registry`` 真实 handler
    适配层：coder 无索引时 fail-closed 降级、tester 只跑无副作用命令），逐字段
    比对每臂的节点数 / 节点 id 有序列表 / 终态 / preset / 编译结果，并断言
    ``compare_arms`` 四项检查全绿。``duration_ms`` / ``spec_hash`` 每次运行可能
    不同，因此只做健全性断言、不冻结。
    """
    golden = ARMS_GOLDEN
    _assert_sources_exist(golden)
    assert golden["boundary"].startswith("结构性 golden")

    results = await run_all_arms(
        case_id="h0-golden-four-arms",
        goal="h0 golden four arms",
        workspace_id="workspace-arms",
    )

    assert list(results) == list(ARMS) == list(golden["arms"])
    for arm in ARMS:
        result = results[arm]
        expected = golden["arms"][arm]

        assert result["arm"] == arm
        assert result["compiled"] is expected["compiled"]
        assert result["status"] == expected["status"]
        assert result["preset"] == expected["preset"]
        assert result["node_count"] == expected["node_count"]
        assert list(result["node_statuses"]) == expected["node_ids"]
        assert len(result["node_statuses"]) == expected["node_count"]
        assert set(result["node_statuses"].values()) == {expected["status"]}
        assert result["harness_version"] == "v2"
        assert result["failure_kind"] is None
        # 不冻结项：只做健全性断言
        assert result["duration_ms"] >= 0
        assert len(result["spec_hash"]) == 64

    report = compare_arms(results)
    assert report["comparable"] is True
    assert report["checks"] == golden["compare_checks"]
    assert [row["arm"] for row in report["table"]] == list(ARMS)
    assert report["reasons"] == []

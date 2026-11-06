"""H2 写侧收口：v1 SSE 事件 ingest 面（``sse_ingest``）的测试。

分三部分：

1. **纯函数**（无 DB）：``v1_event_to_ledger_events`` 把 v1 权威清单的
   全部 8 种事件名（``tests/fixtures/harness_v2/sse_v1_events.json``）翻译成
   可 ``model_validate`` 的 ledger 事件；映射表与 ``sse_compat.LEDGER_TO_V1``
   严格互逆；未知事件名返回 ``[]``（不猜）。
2. **stream.py ingest 集成**（``_stub_gateway`` 风格 + 真实 Postgres）：跑一轮
   SSE，断言 ledger 中该 stream 的终态事件序列含 ``user/message`` /
   ``assistant/message``（来自 record_turn 钩子）与 ingest 的 ``run/step``；
   wire 形状断言：``meta`` / ``done`` 的键集合与
   ``test_harness_v2_contracts.SSE_MINIMUM_FIELDS`` / 金色夹具一致（不新增 key）。
3. **fail-closed**：``LedgerStore.append`` 抛异常 → SSE 仍完成、``done`` 正常、
   事件缺失但 ``chat.sse_ingest_failed`` 计数 +N。

以及 1 个**穿越测试**：``messages`` 的写入点是**显式白名单 + 生产/非生产分层**
（docs/25 §9.2「同一字段只有一个 writer」）。生产请求路径的 messages 主 writer
仍只有 ``services/chat/persist.py``（等既有写点）；``harness/messages_projection.py``
（docs/62 的投影对账工具）是**非生产** writer——写入只发生在显式调用
``MessageProjector.project`` 时、生产请求路径未启用，属 docs/25 §9.2「旧 messages
由 projector 写」的过渡期准备。切换 writer 属后续刀（docs/49 §3）。白名单必须
列出每个允许写 ``messages`` 的文件，多一个少一个都失败。

每个 DB 用例使用唯一 ``conv-<uuid4>`` 作为 ledger ``stream_id``，结束时按
``stream_id``（含同前缀 event_id）删除 ``ledger_events`` /
``projection_snapshots`` 行并 commit，不污染开发库（docs/43 的清理约定）。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agents.gateway import LLMGateway, LLMResult, ToolCall, ToolLLMResult
from app.ai.runtime import env_config
from app.core import metrics
from app.harness import sse_compat, sse_ingest
from app.harness.contracts import LedgerEvent
from app.harness.ledger_store import LedgerStore
from app.services.chat import stream as chat_stream
from app.services.chat_service import PreparedChat, stream_answer

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

#: 每个 v1 事件名的样例 payload（与金色夹具 sse_v1_events.json 一致）。
_SAMPLE_PAYLOADS: dict[str, dict[str, Any]] = {
    "meta": {
        "conversation_id": "conv-1",
        "citations": [],
        "injection_warnings": [],
        "skill": None,
        "compacted": False,
    },
    "step": {"id": "step-1", "tool": "search_code", "status": "running", "args": "login"},
    "todo": {"items": [{"content": "定位登录逻辑", "status": "in_progress"}]},
    "approval": {"id": "approval-1", "tool": "run_command", "args": "pytest -q", "server": None},
    "question": {
        "id": "question-1",
        "question": "使用哪个方案？",
        "options": ["A", "B"],
        "allow_free_text": True,
    },
    "delta": {"text": "登录逻辑位于 "},
    "error": {"message": "回答已生成，但保存失败。"},
    "done": {
        "conversation_id": "conv-1",
        "message_id": "msg-1",
        "citations": [],
        "unverified_refs": [],
        "content": "登录逻辑位于 auth.py:12",
        "rewritten_refs": 0,
        "changed_files": [],
    },
}


def load_sse_fixture() -> dict[str, Any]:
    return json.loads((FIXTURES / "sse_v1_events.json").read_text(encoding="utf-8"))


# ------------------------------------------------------- 纯函数：映射表与翻译


def test_reverse_map_is_inverse_of_sse_compat() -> None:
    """V1_TO_LEDGER 覆盖全部 8 个 v1 事件名，且与 sse_compat 互逆。"""
    fixture_events = {
        item["event"] for item in load_sse_fixture()["events"]
    }
    assert set(sse_ingest.V1_TO_LEDGER) == fixture_events
    assert fixture_events == set(sse_compat.V1_EVENTS)
    for v1_name, ledger_type in sse_ingest.V1_TO_LEDGER.items():
        assert sse_compat.LEDGER_TO_V1[ledger_type] == v1_name, v1_name


@pytest.mark.parametrize("v1_name", sorted(sse_ingest.V1_TO_LEDGER))
def test_each_v1_event_translates_to_model_valid_ledger_event(v1_name: str) -> None:
    """8 种 v1 事件名各产出恰好 1 条可 model_validate 的 ledger 事件。"""
    payload = dict(_SAMPLE_PAYLOADS[v1_name])
    events = sse_ingest.v1_event_to_ledger_events(
        v1_name,
        payload,
        stream_id="session-ingest",
        workspace_id="workspace-h2",
        seq=3,
    )
    assert len(events) == 1
    event = events[0]
    assert isinstance(event, LedgerEvent)  # model_validate 已在构造时执行
    assert event.type == sse_ingest.V1_TO_LEDGER[v1_name]
    assert event.actor == sse_ingest.V1_ACTOR[v1_name]
    assert event.stream_id == "session-ingest"
    assert event.workspace_id == "workspace-h2"
    assert event.seq == 3
    assert event.event_id == "session-ingest:3"
    assert event.stream_kind == "session"
    assert event.payload == payload  # payload 原样透传，不增删键

    # 往返自洽：产出的事件经 sse_compat 读侧翻译回到同一个 v1 事件名。
    translated = sse_compat.to_v1_event(event)
    assert translated is not None
    assert translated[0] == v1_name


def test_unknown_v1_event_names_return_empty() -> None:
    """非 v1 事件名（含内部事件）返回 []：不猜、不编造 ledger 类型。"""
    for name in ("persisted", "reasoning", "baseline", "", "unknown"):
        assert sse_ingest.v1_event_to_ledger_events(
            name,
            {"text": "x"},
            stream_id="s",
            workspace_id="w",
            seq=1,
        ) == [], name


def test_transient_events_can_be_marked_not_model_visible() -> None:
    """瞬态事件（delta）可显式 model_visible=False；默认 True。"""
    (visible,) = sse_ingest.v1_event_to_ledger_events(
        "delta", {"text": "片段"}, stream_id="s", workspace_id="w", seq=1
    )
    assert visible.model_visible is True
    (transient,) = sse_ingest.v1_event_to_ledger_events(
        "delta",
        {"text": "片段"},
        stream_id="s",
        workspace_id="w",
        seq=1,
        model_visible=False,
    )
    assert transient.model_visible is False


# ----------------------------------------------------------- 集成：stub 风格


def _stub_gateway(
    *,
    content: str = "回答正文",
    tokens_in: int = 100,
    tokens_out: int = 50,
    tool_calls: list[ToolCall] | None = None,
) -> MagicMock:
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
    gateway.complete = AsyncMock(
        return_value=LLMResult(
            content=content, model="test-model", tokens_in=tokens_in, tokens_out=tokens_out
        )
    )
    gateway.complete_with_tools = AsyncMock(
        return_value=ToolLLMResult(
            content="",
            model="test-model",
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tool_calls=tool_calls,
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
    """创建一个真实 Conversation，避免 FK 违反。"""
    from app.models.chat import Conversation

    conv = Conversation(workspace_id=workspace_id, title="sse-ingest-test")
    db_session.add(conv)
    await db_session.commit()
    return conv.id


async def _delete_ledger_rows(db_session, conversation_id: uuid.UUID) -> None:
    """按本用例唯一的会话 id 精确清理它写进 ledger 的行（docs/43 约定）。"""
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


@pytest.mark.asyncio(loop_scope="session")
async def test_stream_ingests_step_events_and_keeps_wire_shape(
    db_session, workspace
) -> None:
    """跑一轮带工具的 SSE：ingest 写 run/step，钩子写 2 条终态事件，wire 不变。"""
    from test_harness_v2_contracts import SSE_MINIMUM_FIELDS

    conv_id = await _make_conversation(db_session, workspace.id)
    tool_calls = [ToolCall(id="c1", name="search_code", arguments='{"query": "x"}')]
    prepared = _stub_prepared(
        workspace,
        conv_id,
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "find x"},
        ],
    )
    gateway = _stub_gateway(content="工具回答内容", tool_calls=tool_calls)
    gateway.complete_with_tools = AsyncMock(
        side_effect=[
            ToolLLMResult(
                content="", tool_calls=tool_calls, tokens_in=10, tokens_out=5
            ),
            ToolLLMResult(content="工具回答内容", tokens_in=20, tokens_out=10),
        ]
    )
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway
    try:
        events = [item async for item in stream_answer(prepared)]
        store = LedgerStore(db_session)
        window = await store.window(str(conv_id))
    finally:
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    # ---- wire 形状：meta / done 键集合与 v1 权威清单一致，不新增 key。
    fixture_events = {
        item["event"]: item["data"] for item in load_sse_fixture()["events"]
    }
    assert events, "流必须产出事件"
    first_name, meta_payload = events[0]
    assert first_name == "meta"
    assert set(meta_payload) == set(SSE_MINIMUM_FIELDS["meta"])
    assert set(meta_payload) == set(fixture_events["meta"])
    last_name, done_payload = events[-1]
    assert last_name == "done"
    assert set(SSE_MINIMUM_FIELDS["done"]) <= set(done_payload)
    assert set(done_payload) == set(fixture_events["done"])

    # ---- ledger：终态序列 = ingest 的 run/step（可能多条）+ 钩子的 2 条终态。
    types = [event.type for event in window]
    assert types[-2:] == ["user/message", "assistant/message"], types
    assert "run/step" in types, types
    # 同一事实只有一个 writer：终态事件恰好各 1 条，且来自钩子（在最后）。
    assert types.count("user/message") == 1
    assert types.count("assistant/message") == 1
    # ingest 的事件 payload 与 wire payload 一致（原样透传）。
    step_payloads = [
        event.payload for event in window if event.type == "run/step"
    ]
    assert step_payloads, "至少登记一条 step"
    wire_step_payloads = [payload for name, payload in events if name == "step"]
    for payload in step_payloads:
        assert payload in wire_step_payloads
    # 钩子的终态事件 payload 仍是 docs/34 的轻量形状，未被 ingest 改写。
    assert window[-2].payload == {"text": "测试问题"}
    assert window[-1].payload == {"text": "工具回答内容"}


@pytest.mark.asyncio(loop_scope="session")
async def test_ingest_failure_is_fail_closed(
    db_session, workspace, monkeypatch
) -> None:
    """append 抛异常：SSE 仍完整、done 正常、事件缺失但降级计数 +N。"""

    async def boom(*args, **kwargs):
        raise RuntimeError("ledger backend exploded")

    conv_id = await _make_conversation(db_session, workspace.id)
    tool_calls = [ToolCall(id="c1", name="search_code", arguments='{"query": "x"}')]
    prepared = _stub_prepared(workspace, conv_id)
    gateway = _stub_gateway(content="fail-closed 回答内容", tool_calls=tool_calls)
    gateway.complete_with_tools = AsyncMock(
        side_effect=[
            ToolLLMResult(
                content="", tool_calls=tool_calls, tokens_in=10, tokens_out=5
            ),
            ToolLLMResult(content="fail-closed 回答内容", tokens_in=20, tokens_out=10),
        ]
    )
    original = chat_stream.LLMGateway
    chat_stream.LLMGateway = lambda: gateway

    before_ingest = metrics.snapshot().get(
        chat_stream.INGEST_FAILURE_METRIC, {}
    ).get("count", 0)
    before_hook = (
        metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    )
    monkeypatch.setattr(LedgerStore, "append", boom)
    try:
        # 不包 pytest.raises：ingest / 钩子的异常若向上抛，这里直接 FAIL。
        events = [item async for item in stream_answer(prepared)]
        store = LedgerStore(db_session)
        window = await store.window(str(conv_id))
    finally:
        monkeypatch.undo()
        chat_stream.LLMGateway = original
        await _delete_ledger_rows(db_session, conv_id)

    # SSE 完整：meta 开头、done 结尾、persisted 在场；done payload 正常。
    names = [name for name, _ in events]
    assert names[0] == "meta"
    assert names[-1] == "done"
    assert "persisted" in names
    assert set(events[-1][1]) >= {"conversation_id", "message_id", "content"}

    # 事件缺失：ledger 没有写入任何行（ingest 与钩子都失败且不污染）。
    assert [event.type for event in window] == []

    # 降级计数：ingest 每个可登记事件 +1；钩子整体失败 +1。
    after_ingest = metrics.snapshot().get(
        chat_stream.INGEST_FAILURE_METRIC, {}
    ).get("count", 0)
    after_hook = (
        metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    )
    ingest_attempts = sum(1 for name, _ in events if name == "step")
    assert ingest_attempts >= 1
    assert after_ingest == before_ingest + ingest_attempts
    assert after_hook == before_hook + 1


# --------------------------------------------------- 穿越测试：messages 单 writer

#: **生产** messages writer：真实请求路径上写 ``messages`` 的文件。
#: 其中 ``services/chat/persist.py`` 是唯一生产主 writer（``_save_assistant`` +
#: interject）；其余为既有行为写点。生产路径「同一字段只有一个 writer」仍成立。
_PRODUCTION_MESSAGE_WRITERS = {
    "api/agents.py",  # AgentRun 占位 assistant 消息（既有行为）
    "services/chat/fork.py",  # fork 复制消息
    "services/chat/persist.py",  # _save_assistant + interject（生产唯一主 writer）
    "services/chat/prepare.py",  # prepare_chat 写 user 消息
}

#: **非生产** messages writer：docs/62 的投影对账工具。``MessageProjector.project``
#: 只在显式调用时 upsert，**生产请求路径未启用**；不在 SSE / chat 主链路被调用。
_NON_PRODUCTION_MESSAGE_WRITERS = {
    "harness/messages_projection.py",  # docs/62 MessageProjector.project（显式调用）
}

#: 合法 writer 全集 = 生产 ∪ 非生产（原「封闭集」升级为**显式白名单**）。
_ALLOWED_MESSAGE_WRITERS = (
    _PRODUCTION_MESSAGE_WRITERS | _NON_PRODUCTION_MESSAGE_WRITERS
)


def test_messages_writers_are_a_closed_set() -> None:
    """docs/25 §9.2「同一字段只有一个 writer」：messages 写入点 = 显式白名单。

    扫描整个 ``app/`` 源码中 ``Message(`` 的出现点（排除 ``class Message(``
    定义），结果必须**恰好**等于 :data:`_ALLOWED_MESSAGE_WRITERS`——白名单必须
    列出每个允许写 ``messages`` 的文件，多一个少一个都失败（不是放宽成「永远
    通过」）。

    分层口径（docs/62 §5 边界说明 / §7「过渡期双 writer 与不变量测试白名单」）：

    - **生产路径**：``services/chat/persist.py`` 是唯一主 writer（另有
      ``prepare`` / ``fork`` / ``api/agents`` 既有写点）；「同一字段只有一个
      writer」在**生产请求路径**仍成立。
    - **非生产路径**：``harness/messages_projection.py``（docs/62
      ``MessageProjector``）是**投影对账工具**，写入只发生在显式调用
      ``MessageProjector.project`` 时、**生产请求路径未启用**，属 docs/25 §9.2
      「旧 messages 由 projector 写」的过渡期准备；切换 writer 属后续刀。
    """
    app_root = Path(__file__).parents[1] / "app"
    pattern = re.compile(r"(?<!class )\bMessage\(")
    writers = sorted(
        path.relative_to(app_root).as_posix()
        for path in app_root.rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    )
    # 显式白名单：集合相等 + 个数相等（防重复登记 / 漏登记）。
    assert set(writers) == _ALLOWED_MESSAGE_WRITERS
    assert len(writers) == len(_ALLOWED_MESSAGE_WRITERS)
    # 生产 writer 层固定：四项全部仍在白名单内，persist.py 仍是生产主 writer。
    assert set(writers) & _PRODUCTION_MESSAGE_WRITERS == _PRODUCTION_MESSAGE_WRITERS
    assert "services/chat/persist.py" in _PRODUCTION_MESSAGE_WRITERS
    # harness/ 下只允许出现显式登记的非生产投影 writer，不得散落其它写点。
    harness_writers = {path for path in writers if path.startswith("harness/")}
    assert harness_writers == {"harness/messages_projection.py"}
    assert harness_writers <= _NON_PRODUCTION_MESSAGE_WRITERS

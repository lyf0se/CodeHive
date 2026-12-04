"""会话树导航 API 与 branch_summary 生成/回放测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.agent.bridge import session_runner
from app.agent.compaction.compaction import SummaryResult
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.session.tree import SessionEntry
from app.ai.types import AgentMessage
from app.core.errors import AppError, ConflictError
from app.main import app
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.services.chat import tree as tree_service
from app.services.chat.tree import conversation_tree, switch_conversation_branch

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _conversation(db_session, workspace_id: uuid.UUID) -> Conversation:
    conversation = Conversation(workspace_id=workspace_id, title="树状分支测试")
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    return conversation


def _open_store(tmp_path: Path, conversation_id: uuid.UUID) -> JsonlSessionStore:
    path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    return JsonlSessionStore(path, session_id=str(conversation_id))


def _seed_branching_tree(
    tmp_path: Path, conversation_id: uuid.UUID
) -> tuple[JsonlSessionStore, str, str]:
    """构造 u1 → a1 主线，再回溯 u1 派生 b1 的两分支会话树。"""
    store = _open_store(tmp_path, conversation_id)
    u1 = store.append_message(AgentMessage.user("第一问：" + "很长的背景描述" * 40))
    store.append_message(AgentMessage.assistant(text="主线回答 A1"))
    store.branch(u1.id)
    store.append_message(AgentMessage.assistant(text="分支回答 B1"))
    return store, u1.id, store.tree.leaf_id or ""


async def test_tree_nodes_roles_and_truncated_previews(db_session, workspace, tmp_path) -> None:
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)

    result = await conversation_tree(db_session, workspace.id, conversation.id)

    assert result["active_entry_id"] == b1_id
    nodes = result["nodes"]
    # branch_cursor 是内部游标记录，不应出现在树节点列表里。
    assert [node["kind"] for node in nodes] == ["message", "message", "message"]
    assert [node["role"] for node in nodes] == ["user", "assistant", "assistant"]
    by_id = {node["id"]: node for node in nodes}
    assert by_id[u1_id]["parent_id"] is None
    assert len(by_id[u1_id]["preview"]) <= tree_service.PREVIEW_MAX_CHARS
    assert by_id[u1_id]["preview"].endswith("…")
    assert by_id[b1_id]["preview"] == "分支回答 B1"
    assert isinstance(by_id[b1_id]["created_at"], float)


async def test_branch_switch_persists_cursor(db_session, workspace, tmp_path) -> None:
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, u1_id, summary=False
    )

    assert result == {
        "conversation_id": str(conversation.id),
        "entry_id": u1_id,
        "summary_added": False,
    }
    # 新开一个 store 模拟重启，确认 branch_cursor 已写盘并生效。
    reloaded = _open_store(tmp_path, conversation.id)
    assert reloaded.tree.leaf_id == u1_id
    assert [m.text_content() for m in reloaded.tree.build_messages()] == [
        "第一问：" + "很长的背景描述" * 40
    ]


async def test_branch_switch_generates_summary_and_replays(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    # 切换到主线 a1：被放弃的是 u1 → b1 这一段。
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id != u1_id and entry.id != b1_id
    )
    captured: dict[str, object] = {}

    async def fake_summarize(gateway, previous, rows, *, custom_instructions=""):
        captured["texts"] = [row.text_content() for row in rows]
        captured["focus"] = custom_instructions
        return SummaryResult(text="用户曾尝试分支 B1，但未完成。", covered=len(rows))

    class _ConfiguredGateway:
        configured = True

    monkeypatch.setattr(tree_service, "LLMGateway", lambda config=None: _ConfiguredGateway())
    monkeypatch.setattr(tree_service.compaction, "summarize", fake_summarize)

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, a1_id, summary=True
    )

    assert result["summary_added"] is True
    assert captured["texts"] == ["分支回答 B1"]
    assert "被放弃" in str(captured["focus"])
    reloaded = _open_store(tmp_path, conversation.id)
    summary_entry = reloaded.tree.entries[-1]
    assert summary_entry.kind == "branch_summary"
    assert summary_entry.parent_id == a1_id
    assert summary_entry.payload["generated_by"] == "llm"
    assert reloaded.tree.leaf_id == summary_entry.id
    # build_messages 必须把 branch_summary 作为 system-reminder 回放。
    replayed = reloaded.tree.build_messages()
    assert "分支切换背景摘要" in replayed[-1].text_content()
    assert "用户曾尝试分支 B1" in replayed[-1].text_content()
    # 树视图应把 branch_summary 作为独立节点返回，并指向新的活跃游标。
    tree_after = await conversation_tree(db_session, workspace.id, conversation.id)
    assert tree_after["active_entry_id"] == summary_entry.id
    assert any(
        node["kind"] == "branch_summary" and "用户曾尝试分支 B1" in node["preview"]
        for node in tree_after["nodes"]
    )


async def test_branch_summary_falls_back_when_llm_fails(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)

    class _ConfiguredGateway:
        configured = True

    def fake_gateway(config=None):
        return _ConfiguredGateway()

    async def boom(*args, **kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(tree_service, "LLMGateway", fake_gateway)
    monkeypatch.setattr(tree_service.compaction, "summarize", boom)

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, u1_id, summary=True
    )

    assert result["summary_added"] is True
    reloaded = _open_store(tmp_path, conversation.id)
    summary_entry = reloaded.tree.entries[-1]
    assert summary_entry.kind == "branch_summary"
    assert summary_entry.payload["generated_by"] == "fallback"
    assert "分支切换摘要（确定性生成）" in summary_entry.payload["summary"]
    assert b1_id in {entry.id for entry in reloaded.tree.entries}


async def test_branch_switch_is_serialized_per_conversation(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """并发切换同一会话必须串行执行，避免 branch_cursor/摘要节点交错写入。"""
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id not in {u1_id, b1_id}
    )
    gate = {"active": 0, "max": 0}

    async def slow_summary(segment, *, gateway=None):
        gate["active"] += 1
        gate["max"] = max(gate["max"], gate["active"])
        await asyncio.sleep(0.05)
        gate["active"] -= 1
        return "串行摘要", "fallback"

    monkeypatch.setattr(tree_service, "_generate_branch_summary", slow_summary)

    results = await asyncio.gather(
        switch_conversation_branch(db_session, workspace.id, conversation.id, a1_id, summary=True),
        switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id, summary=True),
    )

    assert gate["max"] == 1
    assert all(item["summary_added"] for item in results)


async def test_branch_switch_rejects_unknown_entry_and_foreign_conversation(
    db_session, workspace, tmp_path
) -> None:
    conversation = await _conversation(db_session, workspace.id)
    _seed_branching_tree(tmp_path, conversation.id)

    with pytest.raises(AppError) as missing:
        await switch_conversation_branch(db_session, workspace.id, conversation.id, "ent-missing")
    assert missing.value.status_code == 404
    assert missing.value.code == "entry_not_found"

    with pytest.raises(AppError) as foreign:
        await switch_conversation_branch(db_session, uuid.uuid4(), conversation.id, "ent-missing")
    assert foreign.value.status_code == 404
    assert foreign.value.code == "conversation_not_found"

    with pytest.raises(AppError) as empty:
        await switch_conversation_branch(db_session, workspace.id, conversation.id, "  ")
    assert empty.value.status_code == 400
    assert empty.value.code == "invalid_entry_id"


async def test_branch_switch_rejects_active_run(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)
    monkeypatch.setattr(session_runner, "get_run", lambda conv_id: SimpleNamespace(finished=False))

    with pytest.raises(ConflictError) as conflict:
        await switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id)
    assert conflict.value.status_code == 409
    assert conflict.value.code == "conversation_running"


async def test_tree_handles_parent_cycle_without_recursing(db_session, workspace, tmp_path) -> None:
    """损坏的 JSONL（父子互指成环）不得导致路径回溯死循环。"""
    conversation = await _conversation(db_session, workspace.id)
    path = default_session_file(str(conversation.id), workspace_root=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def _line(entry_id: str, parent_id: str, seq: int) -> str:
        entry = SessionEntry(
            id=entry_id,
            parent_id=parent_id,
            seq=seq,
            kind="message",
            payload={"message": {"id": f"msg-{entry_id}", "role": "user", "blocks": []}},
        )
        return json.dumps(entry.to_dict(), ensure_ascii=False)

    path.write_text(
        "\n".join([_line("ent-a", "ent-b", 1), _line("ent-b", "ent-a", 2)]) + "\n",
        encoding="utf-8",
    )

    result = await conversation_tree(db_session, workspace.id, conversation.id)
    assert len(result["nodes"]) == 2
    switched = await switch_conversation_branch(db_session, workspace.id, conversation.id, "ent-a")
    assert switched["summary_added"] is False
    reloaded = _open_store(tmp_path, conversation.id)
    assert reloaded.tree.leaf_id == "ent-a"


async def test_tree_and_branch_http_contract(db_session, workspace, tmp_path) -> None:
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        tree_resp = await client.get(
            f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/tree"
        )
        assert tree_resp.status_code == 200
        payload = tree_resp.json()
        assert payload["active_entry_id"] == b1_id
        assert len(payload["nodes"]) == 3

        branch_resp = await client.post(
            f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/branch",
            json={"entry_id": u1_id, "summary": False},
        )
        assert branch_resp.status_code == 200
        assert branch_resp.json() == {
            "conversation_id": str(conversation.id),
            "entry_id": u1_id,
            "summary_added": False,
        }

        missing_resp = await client.post(
            f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/branch",
            json={"entry_id": "ent-missing"},
        )
        assert missing_resp.status_code == 404
        assert missing_resp.json()["error"]["code"] == "entry_not_found"


# ---------------------------------------------------------------------------
# P1-5：分支切换与运行的互斥、摘要超时与会话级模型配置
# ---------------------------------------------------------------------------


async def _seed_db_messages(
    db_session,
    conversation: Conversation,
    specs: list[tuple[str, str]],
) -> list[Message]:
    """按 (role, content) 顺序写入 DB 消息，时间戳递增，返回消息列表。"""
    base = datetime(2026, 3, 1, 8, 0, 0, tzinfo=timezone.utc)
    rows: list[Message] = []
    for index, (role, content) in enumerate(specs):
        row = Message(
            conversation_id=conversation.id,
            role=role,
            content=content,
            created_at=base + timedelta(seconds=index),
        )
        db_session.add(row)
        rows.append(row)
    await db_session.commit()
    return rows


async def test_branch_switch_rejects_pending_start_window(db_session, workspace, tmp_path) -> None:
    """POST /chat 已占位但尚未登记 SessionRun 时，切换也必须 409（补 TOCTOU 窗口）。"""
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)
    conv_key = str(conversation.id)

    async with session_runner.reserve_conversation_run(conv_key):
        # 占位已登记、_RUNS 仍为空：只查 get_run 的实现会误判为空闲。
        assert session_runner.get_run(conv_key) is None
        assert session_runner.conversation_in_flight(conv_key) is True
        with pytest.raises(ConflictError) as conflict:
            await switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id)
    assert conflict.value.status_code == 409
    assert conflict.value.code == "conversation_running"
    # 占位释放后切换恢复正常。
    result = await switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id)
    assert result["entry_id"] == u1_id


async def test_non_stream_chat_rejected_while_switch_holds_reservation(
    db_session, workspace, tmp_path
) -> None:
    """切换持有会话占位期间，非流式 POST /chat 同样被 409 拒绝。"""
    from app.schemas.chat import ChatRequest
    from app.services.chat.answer import answer_question

    conversation = await _conversation(db_session, workspace.id)
    _seed_branching_tree(tmp_path, conversation.id)

    async with session_runner.reserve_conversation_run(str(conversation.id)):
        with pytest.raises(ConflictError) as conflict:
            await answer_question(
                db_session,
                workspace,
                ChatRequest(message="占位期间的并发提问", conversation_id=conversation.id),
            )
    assert conflict.value.status_code == 409


async def test_branch_summary_timeout_falls_back_without_blocking_switch(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """摘要上游卡住时按独立超时降级为确定性摘要，切换本身不被拖住。"""
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id not in {u1_id, b1_id}
    )

    class _ConfiguredGateway:
        configured = True

    async def hanging_summarize(gateway, previous, rows, *, custom_instructions=""):
        await asyncio.sleep(5)
        return SummaryResult(text="不应到达", covered=len(rows))

    monkeypatch.setattr(tree_service, "LLMGateway", lambda config=None: _ConfiguredGateway())
    monkeypatch.setattr(tree_service.compaction, "summarize", hanging_summarize)
    monkeypatch.setattr(tree_service, "BRANCH_SUMMARY_TIMEOUT_SECONDS", 0.05)

    loop = asyncio.get_running_loop()
    started = loop.time()
    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, a1_id, summary=True
    )
    elapsed = loop.time() - started

    assert result["summary_added"] is True
    assert elapsed < 1.0
    reloaded = _open_store(tmp_path, conversation.id)
    summary_entry = reloaded.tree.entries[-1]
    assert summary_entry.kind == "branch_summary"
    assert summary_entry.payload["generated_by"] == "fallback"
    assert "分支切换摘要（确定性生成）" in summary_entry.payload["summary"]


async def test_branch_summary_uses_conversation_model_config(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """摘要网关必须继承会话级模型选择，而不是始终使用全局配置。"""
    conversation = await _conversation(db_session, workspace.id)
    conversation.context_stats = {
        "session_model": {"model": "session-model-x", "provider": "openai"}
    }
    await db_session.commit()
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id not in {u1_id, b1_id}
    )
    captured: dict[str, object] = {}

    class _CaptureGateway:
        configured = True

        def __init__(self, config=None):
            captured["config"] = config

    async def fake_summarize(gateway, previous, rows, *, custom_instructions=""):
        captured["gateway"] = gateway
        return SummaryResult(text="会话模型生成的摘要", covered=len(rows))

    monkeypatch.setattr(tree_service, "LLMGateway", _CaptureGateway)
    monkeypatch.setattr(tree_service.compaction, "summarize", fake_summarize)

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, a1_id, summary=True
    )

    assert result["summary_added"] is True
    config = captured["config"]
    assert config is not None
    assert config.llm_model == "session-model-x"
    assert config.llm_provider == "openai"


# ---------------------------------------------------------------------------
# P1-6：切换分支后的消息视图、摘要可见、regenerate 锚点与旧预热关闭
# ---------------------------------------------------------------------------


def _seed_linked_tree(
    tmp_path: Path,
    conversation_id: uuid.UUID,
    u1_id: uuid.UUID,
    a1_id: uuid.UUID,
    b1_id: uuid.UUID,
) -> tuple[JsonlSessionStore, str, str, str]:
    """构造 u1 → a1 与 u1 → b1 两条分支，节点携带对应 DB 消息 ID。"""
    store = _open_store(tmp_path, conversation_id)
    e_u1 = store.append_message(
        AgentMessage.user("分支问题一", metadata={"message_id": str(u1_id)})
    )
    e_a1 = store.append_message(
        AgentMessage.assistant(text="主线回答", metadata={"message_id": str(a1_id)})
    )
    store.branch(e_u1.id)
    e_b1 = store.append_message(
        AgentMessage.assistant(text="分支回答", metadata={"message_id": str(b1_id)})
    )
    return store, e_u1.id, e_a1.id, e_b1.id


async def test_messages_follow_active_branch_and_show_branch_summary(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/messages 必须按分支游标过滤 DB 消息，并在切换后展示 branch_summary。"""
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, b1 = await _seed_db_messages(
        db_session,
        conversation,
        [("user", "分支问题一"), ("assistant", "主线回答"), ("assistant", "分支回答")],
    )
    _, e_u1, e_a1, e_b1 = _seed_linked_tree(tmp_path, conversation.id, u1.id, a1.id, b1.id)

    class _ConfiguredGateway:
        configured = True

    async def fake_summarize(gateway, previous, rows, *, custom_instructions=""):
        return SummaryResult(text="被放弃分支的摘要内容", covered=len(rows))

    monkeypatch.setattr(tree_service, "LLMGateway", lambda config=None: _ConfiguredGateway())
    monkeypatch.setattr(tree_service.compaction, "summarize", fake_summarize)

    # 当前活跃分支是 u1 → b1：只应看到分支消息。
    before_switch = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in before_switch] == ["分支问题一", "分支回答"]

    # 切到主线并生成摘要：消息视图切换到 u1 → a1，尾部出现摘要。
    await switch_conversation_branch(db_session, workspace.id, conversation.id, e_a1, summary=True)
    after_switch = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in after_switch[:2]] == ["分支问题一", "主线回答"]
    assert "被放弃分支的摘要内容" in after_switch[-1].content
    summary_id = after_switch[-1].id

    # 摘要伪消息 ID 可作为分页游标。
    older = await list_messages(
        db_session, workspace.id, conversation.id, limit=1, before=summary_id
    )
    assert [row.content for row in older] == ["主线回答"]

    # 切回分支：摘要节点不在该分支路径上，视图只保留分支自己的消息。
    await switch_conversation_branch(db_session, workspace.id, conversation.id, e_b1)
    back_to_branch = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in back_to_branch] == ["分支问题一", "分支回答"]


async def test_regenerate_uses_latest_user_message_on_current_branch(
    db_session, workspace, tmp_path
) -> None:
    """切换分支后 regenerate 必须锚定该分支的最后一条用户消息，而非 DB 最新。"""
    from app.schemas.chat import ChatRequest
    from app.services.chat.prepare import prepare_chat

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, u2, a2 = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "公共问题"),
            ("assistant", "公共回答"),
            ("user", "主线后续问题"),
            ("assistant", "主线后续回答"),
        ],
    )
    # 主线 u1 → a1 → u2 → a2；再从 a1 派生一条更早写入的探索分支 u3 → b1。
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("公共问题", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(
        AgentMessage.assistant(text="公共回答", metadata={"message_id": str(a1.id)})
    )
    branch_user = Message(
        conversation_id=conversation.id,
        role=MessageRole.USER.value,
        content="分支后续问题",
    )
    branch_answer = Message(
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT.value,
        content="分支后续回答",
    )
    db_session.add_all([branch_user, branch_answer])
    await db_session.commit()
    store.append_message(
        AgentMessage.user("分支后续问题", metadata={"message_id": str(branch_user.id)})
    )
    e_b1 = store.append_message(
        AgentMessage.assistant(text="分支后续回答", metadata={"message_id": str(branch_answer.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("主线后续问题", metadata={"message_id": str(u2.id)}))
    store.append_message(
        AgentMessage.assistant(text="主线后续回答", metadata={"message_id": str(a2.id)})
    )
    # 切到探索分支 b1（它比主线 u2 更早写入，DB 最新用户仍是 u2）。
    await switch_conversation_branch(db_session, workspace.id, conversation.id, e_b1.id)

    prepared = await prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="重新生成", conversation_id=conversation.id, regenerate=True),
    )

    assert prepared.user_message_id == branch_user.id
    assert "分支后续问题" in prepared.messages[-1]["content"]
    # 主线分支的后续消息不能被 regenerate 的时间清理误删。
    assert await db_session.get(Message, u2.id) is not None
    assert await db_session.get(Message, a2.id) is not None
    assert await db_session.get(Message, branch_user.id) is not None


async def test_branch_switch_closes_old_branch_cache_manager(
    db_session, workspace, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切换分支后旧分支的预热前缀失效，必须关闭会话级缓存管理器。"""
    import app.agent.cache as cache_module

    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)
    closed: list[str] = []
    monkeypatch.setattr(cache_module, "close_cache_manager", lambda conv_id: closed.append(conv_id))

    await switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id)

    assert closed == [str(conversation.id)]


async def test_messages_keep_pre_tree_legacy_history_visible(
    db_session, workspace, tmp_path
) -> None:
    """树建立之前的旧 DB 消息没有节点关联，分支视图仍需把它们补回最前面。"""
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    legacy_user, legacy_answer, u1, a1, b1 = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "树建立前的旧问题"),
            ("assistant", "树建立前的旧回答"),
            ("user", "分支问题一"),
            ("assistant", "主线回答"),
            ("assistant", "分支回答"),
        ],
    )
    # 树只从 u1 开始建立关联，前两条旧消息刻意不写入树。
    _, e_u1, e_a1, e_b1 = _seed_linked_tree(tmp_path, conversation.id, u1.id, a1.id, b1.id)

    rows = await list_messages(db_session, workspace.id, conversation.id)

    assert [row.content for row in rows] == [
        "树建立前的旧问题",
        "树建立前的旧回答",
        "分支问题一",
        "分支回答",
    ]
    assert rows[0].id == legacy_user.id
    assert rows[1].id == legacy_answer.id

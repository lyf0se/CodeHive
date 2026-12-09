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
    # 历史只取当前分支：主线后续消息不能进入该分支的上下文（R4-P1-5）。
    assert all("主线后续问题" not in str(item.get("content") or "") for item in prepared.messages)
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


# ---------------------------------------------------------------------------
# R4-P0-2：真实 db_message_link 形态的投影与 follow_up 顺序
# ---------------------------------------------------------------------------


class _StoreRuntime:
    """最小运行时替身：只暴露消息落库关联需要的会话树接口。"""

    def __init__(self, store: JsonlSessionStore) -> None:
        self.session_store = store
        self.session = store.tree

    def _append_entry(self, kind: str, payload: dict) -> SessionEntry:
        return self.session_store.append(kind, payload)

    def _append_to_session(self, message: AgentMessage) -> SessionEntry:
        return self.session_store.append_message(message)


def _prepared_chat(conversation: Conversation, workspace_id, tmp_path, **overrides):
    from app.services.chat.types import PreparedChat

    values = {
        "conversation_id": conversation.id,
        "index_job_id": None,
        "citations": [],
        "hits": [],
        "messages": [],
        "injection_warnings": [],
        "context_stats": {"total": 10},
        "root": str(tmp_path),
        "workspace_root": str(tmp_path),
        "workspace_id": workspace_id,
    }
    values.update(overrides)
    return PreparedChat(**values)


async def test_real_assistant_link_keeps_answer_visible_after_branch_switch(
    db_session, workspace, tmp_path
) -> None:
    """切换分支到真实助手节点后回答不能消失（R4-P0-2 回归）。"""
    from app.agent.bridge import chat_adapter
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    (u1,) = await _seed_db_messages(db_session, conversation, [("user", "第一问")])
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("第一问", metadata={"message_id": str(u1.id)}))
    e_asst = store.append_message(AgentMessage.assistant(text="真实回答"))
    runtime = _StoreRuntime(store)
    prepared = _prepared_chat(conversation, workspace.id, tmp_path, user_message_id=u1.id)

    message, _ = await chat_adapter._persist_turn_assistant(
        prepared, runtime, "真实回答", [], [], [], ""
    )

    # 真实形态：助手节点自身没有 message_id，关联在随后追加的 db_message_link 上。
    link_entry = store.tree.entries[-1]
    assert link_entry.kind == "custom"
    assert link_entry.payload == {
        "type": "db_message_link",
        "entry_id": e_asst.id,
        "message_id": str(message.id),
    }
    asst_node = next(entry for entry in store.tree.entries if entry.id == e_asst.id)
    assert "message_id" not in asst_node.payload["message"]["metadata"]

    # 用户在树里点击该助手节点切换分支：回答必须仍然可见。
    await switch_conversation_branch(db_session, workspace.id, conversation.id, e_asst.id)
    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in rows] == ["第一问", "真实回答"]


async def test_follow_up_messages_keep_true_order_with_whole_tree_links(
    db_session, workspace, tmp_path
) -> None:
    """follow_up 的 db_message_link 落在后续用户消息之后时顺序不得倒置（R4-P0-2）。"""
    from app.agent.bridge import chat_adapter
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, u2 = await _seed_db_messages(
        db_session, conversation, [("user", "用户一"), ("user", "用户二")]
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("用户一", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(AgentMessage.assistant(text="回答一"))
    e_u2 = store.append_message(AgentMessage.user("用户二", metadata={"message_id": str(u2.id)}))
    runtime = _StoreRuntime(store)
    prepared = _prepared_chat(conversation, workspace.id, tmp_path, user_message_id=u2.id)

    # 首轮回答在 follow_up 用户消息之后才落库：真实流程中 link 位于 u2 之后。
    await chat_adapter._persist_turn_assistant(
        prepared, runtime, "回答一", [], [], [], "", target_asst_entry_id=e_a1.id
    )
    link_index = next(
        idx
        for idx, entry in enumerate(store.tree.entries)
        if entry.kind == "custom" and entry.payload.get("entry_id") == e_a1.id
    )
    u2_index = next(idx for idx, entry in enumerate(store.tree.entries) if entry.id == e_u2.id)
    assert link_index > u2_index

    store.append_message(AgentMessage.assistant(text="回答二"))
    await chat_adapter._persist_turn_assistant(prepared, runtime, "回答二", [], [], [], "")

    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in rows] == ["用户一", "回答一", "用户二", "回答二"]


# ---------------------------------------------------------------------------
# R4-P1-4：配置同步、摘要写盘竞态与非流式新建会话占位
# ---------------------------------------------------------------------------


async def test_branch_switch_syncs_ai_settings(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """切换/摘要路径必须先对齐 AI 配置（R4-P1-4）。"""
    from app.services import ai_settings_service

    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)
    calls: list[object] = []

    async def fake_ensure(db) -> None:
        calls.append(db)

    monkeypatch.setattr(ai_settings_service, "ensure_current", fake_ensure)
    await switch_conversation_branch(db_session, workspace.id, conversation.id, u1_id)
    assert len(calls) == 1


async def test_branch_summary_discards_write_when_tree_changed_during_generation(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """摘要生成期间游标被并发改动时放弃写盘，不能覆盖新游标（R4-P1-4）。"""
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id not in {u1_id, b1_id}
    )

    async def racing_summary(segment, *, gateway=None):
        # 模拟 /compact 等并发写树：摘要在飞时把游标切回旧祖先。
        other = _open_store(tmp_path, conversation.id)
        other.branch(u1_id)
        return "基于旧树的摘要", "llm"

    monkeypatch.setattr(tree_service, "_generate_branch_summary", racing_summary)

    with pytest.raises(ConflictError) as conflict:
        await switch_conversation_branch(
            db_session, workspace.id, conversation.id, a1_id, summary=True
        )
    assert conflict.value.status_code == 409
    assert conflict.value.code == "conversation_tree_changed"

    reloaded = _open_store(tmp_path, conversation.id)
    assert reloaded.tree.leaf_id == u1_id
    assert all(entry.kind != "branch_summary" for entry in reloaded.tree.entries)


async def test_non_stream_new_conversation_reserves_run_during_execution(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """非流式新建会话在 prepare 之后、执行结束之前必须持有运行占位（R4-P1-4）。"""
    from app.schemas.chat import ChatRequest
    from app.services.chat import answer as answer_module

    captured: dict[str, bool] = {}

    async def fake_run(prepared):
        conv_key = str(prepared.conversation_id)
        captured["in_flight"] = session_runner.conversation_in_flight(conv_key)
        try:
            async with session_runner.reserve_conversation_run(conv_key):
                captured["blocked"] = False
        except ConflictError:
            captured["blocked"] = True
        return {
            "conversation_id": conv_key,
            "message_id": str(uuid.uuid4()),
            "content": "ok",
            "citations": [],
            "unverified_refs": [],
            "changed_files": [],
        }

    monkeypatch.setattr(answer_module, "run_chat_once", fake_run)
    response = await answer_module.answer_question(
        db_session, workspace, ChatRequest(message="新建会话请求")
    )

    assert captured == {"in_flight": True, "blocked": True}
    assert session_runner.conversation_in_flight(str(response.conversation_id)) is False


# ---------------------------------------------------------------------------
# R4-P1-5：分支边界一致性
# ---------------------------------------------------------------------------


async def test_approve_plan_reads_plan_from_active_branch(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """approve_plan 必须取当前活跃分支的计划，而非 DB 最新助手消息。"""
    from app.api import chat as chat_api
    from app.schemas.chat import ApprovePlanRequest
    from app.services import ai_settings_service
    from app.services.chat.types import PreparedChat

    conversation = await _conversation(db_session, workspace.id)
    u1, a_branch, a_main = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "做计划"),
            ("assistant", "分支计划内容"),
            ("assistant", "主线计划内容"),
        ],
    )
    store = _open_store(tmp_path, conversation.id)
    e_u1 = store.append_message(AgentMessage.user("做计划", metadata={"message_id": str(u1.id)}))
    e_branch = store.append_message(
        AgentMessage.assistant(text="分支计划内容", metadata={"message_id": str(a_branch.id)})
    )
    store.branch(e_u1.id)
    store.append_message(
        AgentMessage.assistant(text="主线计划内容", metadata={"message_id": str(a_main.id)})
    )
    # 活跃分支切回分支节点，但 DB 最新助手仍是主线消息（时间更晚）。
    store.branch(e_branch.id)

    captured: dict[str, str] = {}

    async def fake_prepare(db, ws, payload):
        captured["message"] = payload.message
        return PreparedChat(
            conversation_id=conversation.id,
            index_job_id=None,
            citations=[],
            hits=[],
            messages=[],
            injection_warnings=[],
            root=str(tmp_path),
            workspace_id=ws.id,
        )

    async def fake_get_or_start(prepared, *, runtime=None):
        task = asyncio.create_task(asyncio.sleep(0))
        return session_runner.SessionRun(conversation_id=str(prepared.conversation_id), task=task)

    async def fake_ensure(db) -> None:
        return None

    monkeypatch.setattr(chat_api.chat_service, "prepare_chat", fake_prepare)
    monkeypatch.setattr(chat_api.session_runner, "get_or_start_run", fake_get_or_start)
    monkeypatch.setattr(ai_settings_service, "ensure_current", fake_ensure)

    await chat_api.approve_plan(
        workspace.id,
        conversation.id,
        ApprovePlanRequest(plan_text=""),
        db=db_session,
    )

    assert "分支计划内容" in captured["message"]
    assert "主线计划内容" not in captured["message"]


async def test_approve_plan_falls_back_to_db_for_legacy_jsonl_without_links(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """旧版 JSONL 无任何消息关联时，approve_plan 回退 DB 最新计划而非 400。"""
    from app.api import chat as chat_api
    from app.schemas.chat import ApprovePlanRequest
    from app.services import ai_settings_service
    from app.services.chat.types import PreparedChat

    conversation = await _conversation(db_session, workspace.id)
    await _seed_db_messages(
        db_session,
        conversation,
        [("user", "做计划"), ("assistant", "旧版计划内容")],
    )
    # 旧版 JSONL：消息节点既无 metadata.message_id，也没有 db_message_link，
    # 分支视图解析不到任何 DB 关联，必须整体回退 DB 最新 assistant。
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("做计划"))
    store.append_message(AgentMessage.assistant(text="旧版计划内容"))

    captured: dict[str, str] = {}

    async def fake_prepare(db, ws, payload):
        captured["message"] = payload.message
        return PreparedChat(
            conversation_id=conversation.id,
            index_job_id=None,
            citations=[],
            hits=[],
            messages=[],
            injection_warnings=[],
            root=str(tmp_path),
            workspace_id=ws.id,
        )

    async def fake_get_or_start(prepared, *, runtime=None):
        task = asyncio.create_task(asyncio.sleep(0))
        return session_runner.SessionRun(conversation_id=str(prepared.conversation_id), task=task)

    async def fake_ensure(db) -> None:
        return None

    monkeypatch.setattr(chat_api.chat_service, "prepare_chat", fake_prepare)
    monkeypatch.setattr(chat_api.session_runner, "get_or_start_run", fake_get_or_start)
    monkeypatch.setattr(ai_settings_service, "ensure_current", fake_ensure)

    await chat_api.approve_plan(
        workspace.id,
        conversation.id,
        ApprovePlanRequest(plan_text=""),
        db=db_session,
    )

    assert "旧版计划内容" in captured["message"]


async def test_approve_plan_does_not_cross_branches_when_active_branch_has_no_assistant(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """新树当前分支只有 user 时不得回退执行其他分支的计划（复审阻断项）。"""
    from app.api import chat as chat_api
    from app.schemas.chat import ApprovePlanRequest
    from app.services import ai_settings_service

    conversation = await _conversation(db_session, workspace.id)
    u1, a_main = await _seed_db_messages(
        db_session,
        conversation,
        [("user", "做计划"), ("assistant", "另一分支计划内容")],
    )
    store = _open_store(tmp_path, conversation.id)
    e_u1 = store.append_message(AgentMessage.user("做计划", metadata={"message_id": str(u1.id)}))
    store.append_message(
        AgentMessage.assistant(text="另一分支计划内容", metadata={"message_id": str(a_main.id)})
    )
    # 活跃游标切回 user 节点：当前分支只有已关联的 user，没有任何 assistant。
    store.branch(e_u1.id)

    prepared_calls: list[object] = []

    async def fake_prepare(db, ws, payload):
        prepared_calls.append(payload)
        raise AssertionError("当前分支没有计划时不应进入准备阶段")

    async def fake_ensure(db) -> None:
        return None

    monkeypatch.setattr(chat_api.chat_service, "prepare_chat", fake_prepare)
    monkeypatch.setattr(ai_settings_service, "ensure_current", fake_ensure)

    with pytest.raises(AppError) as error:
        await chat_api.approve_plan(
            workspace.id,
            conversation.id,
            ApprovePlanRequest(plan_text=""),
            db=db_session,
        )

    assert error.value.status_code == 400
    assert error.value.code == "plan_not_found"
    assert prepared_calls == []


async def test_fork_uses_active_branch_and_accepts_branch_summary_id(
    db_session, workspace, tmp_path
) -> None:
    """fork 只复制活跃分支，且 branch_summary 伪 ID 可作为截断点（R4-P1-5）。"""
    from sqlalchemy import select

    from app.services.chat.fork import fork_conversation
    from app.services.chat.persist import _branch_summary_message_id

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, u2, a2, b1 = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "公共问题"),
            ("assistant", "公共回答"),
            ("user", "主线问题"),
            ("assistant", "主线回答"),
            ("assistant", "分支回答"),
        ],
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("公共问题", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(
        AgentMessage.assistant(text="公共回答", metadata={"message_id": str(a1.id)})
    )
    store.branch(e_a1.id)
    e_b1 = store.append_message(
        AgentMessage.assistant(text="分支回答", metadata={"message_id": str(b1.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("主线问题", metadata={"message_id": str(u2.id)}))
    store.append_message(
        AgentMessage.assistant(text="主线回答", metadata={"message_id": str(a2.id)})
    )

    async def _contents(forked_id: uuid.UUID) -> list[str]:
        rows = (
            await db_session.execute(
                select(Message)
                .where(Message.conversation_id == forked_id)
                .order_by(Message.created_at, Message.id)
            )
        ).scalars()
        return [row.content for row in rows]

    main_fork = await fork_conversation(
        db_session, workspace.id, conversation.id, workspace_root=tmp_path
    )
    assert await _contents(main_fork.id) == ["公共问题", "公共回答", "主线问题", "主线回答"]

    # 切到探索分支后再分叉：主线后续消息不得被复制。
    store.branch(e_b1.id)
    branch_fork = await fork_conversation(
        db_session, workspace.id, conversation.id, workspace_root=tmp_path
    )
    assert await _contents(branch_fork.id) == ["公共问题", "公共回答", "分支回答"]

    # branch_summary 伪 ID：按摘要节点位置截断，不能 404。
    summary_entry = store.append(
        "branch_summary",
        {"summary": "分支摘要内容", "target_entry_id": e_b1.id},
        parent_id=e_b1.id,
    )
    summary_id = _branch_summary_message_id(conversation.id, summary_entry.id)
    summary_fork = await fork_conversation(
        db_session,
        workspace.id,
        conversation.id,
        message_id=summary_id,
        workspace_root=tmp_path,
    )
    assert await _contents(summary_fork.id) == ["公共问题", "公共回答", "分支回答"]
    forked_store = JsonlSessionStore(
        default_session_file(str(summary_fork.id), workspace_root=tmp_path),
        session_id=str(summary_fork.id),
    )
    assert any(entry.kind == "branch_summary" for entry in forked_store.tree.entries)
    assert "分支摘要内容" in forked_store.tree.build_messages()[-1].text_content()


async def test_edit_common_ancestor_keeps_other_branch_messages(
    db_session, workspace, tmp_path
) -> None:
    """编辑未入树的公共祖先时只清理当前分支后续消息，其他探索分支不得被误删（R4-P1-5）。"""
    from sqlalchemy import select

    from app.services.chat.prepare import _edited_user_message

    conversation = await _conversation(db_session, workspace.id)
    legacy, a1, ub, ab, um, am = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "树建立前的公共问题"),
            ("assistant", "公共回答"),
            ("user", "分支问题"),
            ("assistant", "分支回答"),
            ("user", "主线问题"),
            ("assistant", "主线回答"),
        ],
    )
    # 会话树从 a1 才开始建立：legacy 这条公共祖先没有节点关联。旧实现会因
    # branch_messages_after() 返回 None 而回退全表时间戳删除，误伤其他分支。
    store = _open_store(tmp_path, conversation.id)
    e_a1 = store.append_message(
        AgentMessage.assistant(text="公共回答", metadata={"message_id": str(a1.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("分支问题", metadata={"message_id": str(ub.id)}))
    store.append_message(
        AgentMessage.assistant(text="分支回答", metadata={"message_id": str(ab.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("主线问题", metadata={"message_id": str(um.id)}))
    store.append_message(
        AgentMessage.assistant(text="主线回答", metadata={"message_id": str(am.id)})
    )

    await _edited_user_message(
        db_session, conversation, legacy.id, "改写后的公共问题", workspace_root=tmp_path
    )
    await db_session.flush()

    remaining = set(
        (
            await db_session.execute(
                select(Message.id).where(Message.conversation_id == conversation.id)
            )
        ).scalars()
    )
    # 编辑公共祖先：其他分支自己的消息必须保留，当前分支后续消息被清理。
    assert {ub.id, ab.id} <= remaining
    assert um.id not in remaining
    assert am.id not in remaining
    assert a1.id not in remaining
    assert legacy.id in remaining


async def test_edit_message_on_other_branch_only_cleans_that_branch(
    db_session, workspace, tmp_path
) -> None:
    """编辑非当前分支消息时只清理该分支后续消息，不回退全表时间戳删除（R4-P1-5）。"""
    from sqlalchemy import select

    from app.services.chat.prepare import _edited_user_message

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, ub, ab, um, am = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "公共问题"),
            ("assistant", "公共回答"),
            ("user", "分支问题"),
            ("assistant", "分支回答"),
            ("user", "主线问题"),
            ("assistant", "主线回答"),
        ],
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("公共问题", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(
        AgentMessage.assistant(text="公共回答", metadata={"message_id": str(a1.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("分支问题", metadata={"message_id": str(ub.id)}))
    store.append_message(
        AgentMessage.assistant(text="分支回答", metadata={"message_id": str(ab.id)})
    )
    store.branch(e_a1.id)
    store.append_message(AgentMessage.user("主线问题", metadata={"message_id": str(um.id)}))
    store.append_message(
        AgentMessage.assistant(text="主线回答", metadata={"message_id": str(am.id)})
    )

    await _edited_user_message(
        db_session, conversation, ub.id, "改写后的分支问题", workspace_root=tmp_path
    )
    await db_session.flush()

    remaining = set(
        (
            await db_session.execute(
                select(Message.id).where(Message.conversation_id == conversation.id)
            )
        ).scalars()
    )
    assert ab.id not in remaining
    assert ub.id in remaining
    assert {um.id, am.id, u1.id, a1.id} <= remaining


async def test_list_messages_before_cursor_miss_returns_empty_page(
    db_session, workspace, tmp_path
) -> None:
    """before 游标未命中当前分支时不能回退成最新一页（R4-P1-5）。"""
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1 = await _seed_db_messages(
        db_session, conversation, [("user", "问题"), ("assistant", "回答")]
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("问题", metadata={"message_id": str(u1.id)}))
    store.append_message(AgentMessage.assistant(text="回答", metadata={"message_id": str(a1.id)}))

    rows = await list_messages(
        db_session, workspace.id, conversation.id, limit=1, before=uuid.uuid4()
    )
    assert rows == []


async def test_list_messages_deleted_rows_do_not_consume_page_quota(
    db_session, workspace, tmp_path
) -> None:
    """分支上已被删除的 DB 消息不占 limit 配额（R4-P1-5）。"""
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    m1, m2, m3, m4 = await _seed_db_messages(
        db_session,
        conversation,
        [("user", "一"), ("assistant", "二"), ("user", "三"), ("assistant", "四")],
    )
    store = _open_store(tmp_path, conversation.id)
    for message in (m1, m2, m3, m4):
        store.append_message(
            AgentMessage.user(message.content, metadata={"message_id": str(message.id)})
            if message.role == MessageRole.USER.value
            else AgentMessage.assistant(
                text=message.content, metadata={"message_id": str(message.id)}
            )
        )
    await db_session.delete(m4)
    await db_session.commit()

    rows = await list_messages(db_session, workspace.id, conversation.id, limit=2)
    assert [row.content for row in rows] == ["二", "三"]


async def test_branch_summary_without_links_keeps_db_history_visible(
    db_session, workspace, tmp_path
) -> None:
    """旧 JSONL 无消息关联时，生成 branch_summary 后不得隐藏全量 DB 历史（R4-P1-5）。"""
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1 = await _seed_db_messages(
        db_session, conversation, [("user", "旧问题"), ("assistant", "旧回答")]
    )
    store = _open_store(tmp_path, conversation.id)
    # 老版本 JSONL：消息节点没有 message_id，也没有 db_message_link。
    store.append_message(AgentMessage.user("旧问题"))
    store.append_message(AgentMessage.assistant(text="旧回答"))
    store.append("branch_summary", {"summary": "旧分支摘要", "target_entry_id": ""})

    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in rows[:2]] == ["旧问题", "旧回答"]
    assert [row.id for row in rows[:2]] == [u1.id, a1.id]
    assert "旧分支摘要" in rows[-1].content


async def test_branch_messages_after_excludes_target_message(
    db_session, workspace, tmp_path
) -> None:
    """branch_messages_after 必须排除目标消息自身，避免编辑时误删目标（R4-P1-5）。"""
    from app.services.chat.persist import branch_messages_after

    conversation = await _conversation(db_session, workspace.id)
    (u1,) = await _seed_db_messages(db_session, conversation, [("user", "问题")])
    store = _open_store(tmp_path, conversation.id)
    entry = store.append_message(AgentMessage.user("问题", metadata={"message_id": str(u1.id)}))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": entry.id, "message_id": str(u1.id)},
    )

    ids = await branch_messages_after(db_session, tmp_path, conversation.id, u1)
    assert ids == []


async def test_load_history_only_reads_active_branch(db_session, workspace, tmp_path) -> None:
    """编辑/重生成的历史加载只读取当前分支（R4-P1-5）。"""
    from app.services.chat.prepare import _load_history

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, ub, ab, um, am = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "公共问题"),
            ("assistant", "公共回答"),
            ("user", "分支问题"),
            ("assistant", "分支回答"),
            ("user", "主线问题"),
            ("assistant", "主线回答"),
        ],
    )

    history = await _load_history(
        db_session,
        conversation,
        exclude_message_id=ub.id,
        branch_ids=[u1.id, a1.id, ub.id, ab.id],
    )

    assert [item["content"] for item in history] == ["公共问题", "公共回答", "分支回答"]
    assert all("主线" not in str(item["content"]) for item in history)


# ---------------------------------------------------------------------------
# S3-P2-2：摘要脱敏/多行保留与分支锁回收
# ---------------------------------------------------------------------------


async def test_branch_summary_redacts_secrets_and_tool_markup(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """branch_summary 写入前必须脱敏并清理工具调用残留文本（S3-P2-2）。"""
    conversation = await _conversation(db_session, workspace.id)
    store, u1_id, b1_id = _seed_branching_tree(tmp_path, conversation.id)
    a1_id = next(
        entry.id
        for entry in store.tree.entries
        if entry.kind == "message" and entry.id not in {u1_id, b1_id}
    )
    secret = "sk-" + "a" * 24

    async def leaking_summary(segment, *, gateway=None):
        return (
            f'密钥 {secret} 已写入\n<invoke name="read_file">{{"path": "a.py"}}</invoke>\n结束',
            "llm",
        )

    monkeypatch.setattr(tree_service, "_generate_branch_summary", leaking_summary)

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, a1_id, summary=True
    )
    assert result["summary_added"] is True
    reloaded = _open_store(tmp_path, conversation.id)
    summary = reloaded.tree.entries[-1].payload["summary"]
    assert secret not in summary
    assert "[REDACTED]" in summary
    assert "<invoke" not in summary
    assert "\n" in summary


async def test_fallback_branch_summary_preserves_newlines(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """确定性兜底摘要必须保留多行结构（S3-P2-2）。"""
    conversation = await _conversation(db_session, workspace.id)
    _, u1_id, _ = _seed_branching_tree(tmp_path, conversation.id)

    class _UnconfiguredGateway:
        configured = False

    monkeypatch.setattr(tree_service, "LLMGateway", lambda config=None: _UnconfiguredGateway())

    result = await switch_conversation_branch(
        db_session, workspace.id, conversation.id, u1_id, summary=True
    )
    assert result["summary_added"] is True
    reloaded = _open_store(tmp_path, conversation.id)
    summary = reloaded.tree.entries[-1].payload["summary"]
    assert "\n- " in summary
    assert reloaded.tree.entries[-1].payload["generated_by"] == "fallback"


async def test_branch_locks_are_weak_and_reclaimed() -> None:
    """分支锁按事件循环/会话弱引用持有，切换结束后可回收（S3-P2-2）。"""
    import gc
    import weakref

    conversation_id = uuid.uuid4()
    first = tree_service._conversation_branch_lock(conversation_id)
    second = tree_service._conversation_branch_lock(conversation_id)
    assert first is second

    reference = weakref.ref(first)
    del first, second
    gc.collect()

    assert reference() is None
    loop = asyncio.get_running_loop()
    locks = tree_service._BRANCH_LOCKS.get(loop)
    assert locks is not None
    assert str(conversation_id) not in locks


# ---------------------------------------------------------------------------
# R4-P1-5：直接答复、无 LLM 兜底与部分答案的入树可见性
# ---------------------------------------------------------------------------


async def test_direct_answer_is_visible_in_tree_conversation(
    db_session, workspace, tmp_path
) -> None:
    """/memory 等直接答复在已建树会话中必须入树并可见（R4-P1-5）。"""
    from app.agent.bridge import chat_adapter
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1 = await _seed_db_messages(
        db_session, conversation, [("user", "旧问题"), ("assistant", "旧回答")]
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("旧问题", metadata={"message_id": str(u1.id)}))
    store.append_message(AgentMessage.assistant(text="旧回答", metadata={"message_id": str(a1.id)}))
    memory_user = Message(
        conversation_id=conversation.id,
        role=MessageRole.USER.value,
        content="/memory",
    )
    db_session.add(memory_user)
    await db_session.commit()
    prepared = _prepared_chat(
        conversation,
        workspace.id,
        tmp_path,
        messages=[{"role": "user", "content": "问题：/memory"}],
        user_message_id=memory_user.id,
    )

    await chat_adapter._persist_turn_assistant(prepared, None, "记忆已整理", [], [], [], "")

    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in rows] == ["旧问题", "旧回答", "/memory", "记忆已整理"]
    reloaded = _open_store(tmp_path, conversation.id)
    assert reloaded.tree.find_entry_for_db_message(str(memory_user.id)) is not None


async def test_partial_answer_is_visible_and_merges_context_stats(
    db_session, workspace, tmp_path
) -> None:
    """中断的部分答案必须入树可见，并合并更新会话 context_stats（R4-P1-5）。"""
    from app.agent.bridge import chat_adapter
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    (u1,) = await _seed_db_messages(db_session, conversation, [("user", "问题")])
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("问题", metadata={"message_id": str(u1.id)}))
    runtime = _StoreRuntime(store)
    prepared = _prepared_chat(
        conversation,
        workspace.id,
        tmp_path,
        context_stats={"total": 5, "tokens_in": 3, "tokens_out": 1, "cost_usd": 0.01},
        user_message_id=u1.id,
    )

    await chat_adapter._persist_partial_answer(prepared, "半截回答", [], False, runtime=runtime)

    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.content for row in rows[:-1]] == ["问题"]
    assert rows[-1].content.startswith("半截回答")
    await db_session.refresh(conversation)
    assert conversation.context_stats["tokens_in"] == 3
    assert conversation.context_stats["cost_usd"] == pytest.approx(0.01)


async def test_branch_messages_after_handles_real_db_message_link_in_followup_and_switched_branch(
    db_session, workspace, tmp_path
) -> None:
    """真实 db_message_link 形态：follow_up 改第 2 轮不误删第 1 轮，切到助手节点改前轮可清理旧答。"""
    from app.services.chat.persist import branch_messages_after, list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, u2, a2 = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "第1问"),
            ("assistant", "第1答"),
            ("user", "第2问"),
            ("assistant", "第2答"),
        ],
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("第1问", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(AgentMessage.assistant(text="第1答"))  # 真实入树无 message_id
    store.append_message(AgentMessage.user("第2问", metadata={"message_id": str(u2.id)}))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_a1.id, "message_id": str(a1.id)},
    )
    e_a2 = store.append_message(AgentMessage.assistant(text="第2答"))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_a2.id, "message_id": str(a2.id)},
    )

    # follow_up 下编辑/重生成第 2 轮 u2：只能清理 a2，绝不能误删 e_u2 之后 link 指向的 a1
    after_u2 = await branch_messages_after(db_session, tmp_path, conversation.id, u2)
    assert after_u2 == [a2.id]

    # 切分支到真实助手节点 e_a1（当前路径不含 e_link1）：编辑/重生成 u1 必须清理旧 a1
    store.branch(e_a1.id)
    after_u1 = await branch_messages_after(db_session, tmp_path, conversation.id, u1)
    assert after_u1 == [a1.id]

    # 再派生一条并行分支到 e_u_alt，验证非当前分支中对 u2 的子树清理同样不误删祖先 a1
    e_u_alt = store.append_message(AgentMessage.user("旁支"))
    store.branch(e_u_alt.id)
    after_u2_other_branch = await branch_messages_after(db_session, tmp_path, conversation.id, u2)
    assert after_u2_other_branch == [a2.id]
    rows = await list_messages(db_session, workspace.id, conversation.id)
    assert [row.id for row in rows] == [u1.id, a1.id]


async def test_fork_conversation_preserves_real_db_message_link_on_switched_and_followup_branch(
    db_session, workspace, tmp_path
) -> None:
    """切分支到真实助手节点后整段 fork、以及 follow_up 按第 1 轮助手 fork 均不得丢助手回答。"""
    from app.services.chat.fork import fork_conversation
    from app.services.chat.persist import list_messages

    conversation = await _conversation(db_session, workspace.id)
    u1, a1, u2, a2 = await _seed_db_messages(
        db_session,
        conversation,
        [
            ("user", "问题1"),
            ("assistant", "回答1"),
            ("user", "问题2"),
            ("assistant", "回答2"),
        ],
    )
    store = _open_store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("问题1", metadata={"message_id": str(u1.id)}))
    e_a1 = store.append_message(AgentMessage.assistant(text="回答1"))
    store.append_message(AgentMessage.user("问题2", metadata={"message_id": str(u2.id)}))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_a1.id, "message_id": str(a1.id)},
    )
    e_a2 = store.append_message(AgentMessage.assistant(text="回答2"))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_a2.id, "message_id": str(a2.id)},
    )

    # 场景 A：follow_up 全分支下按 a1 截断分叉
    fork_a = await fork_conversation(
        db_session,
        workspace.id,
        conversation.id,
        message_id=a1.id,
        workspace_root=tmp_path,
    )
    rows_a = await list_messages(db_session, workspace.id, fork_a.id)
    assert [row.content for row in rows_a] == ["问题1", "回答1"]

    # 场景 B：先切换分支到真实助手节点 e_a1（当前路径不含 db_message_link），再整段分叉
    store.branch(e_a1.id)
    fork_b = await fork_conversation(
        db_session,
        workspace.id,
        conversation.id,
        workspace_root=tmp_path,
    )
    rows_b = await list_messages(db_session, workspace.id, fork_b.id)
    assert [row.content for row in rows_b] == ["问题1", "回答1"]


async def test_tree_nodes_expose_message_id_and_is_tool_turn(
    db_session, workspace, tmp_path
) -> None:
    """`/tree` 需返回关联的 DB message_id 与纯工具调用助手步标记 `is_tool_turn`。"""
    from app.ai.types import ToolCallBlock

    conversation = await _conversation(db_session, workspace.id)
    u1, a1 = await _seed_db_messages(
        db_session,
        conversation,
        [("user", "分析入口"), ("assistant", "分析完成")],
    )
    store = _open_store(tmp_path, conversation.id)
    e_u1 = store.append_message(AgentMessage.user("分析入口", metadata={"message_id": str(u1.id)}))
    e_tool = store.append_message(
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c1", name="read_file", arguments={"path": "main.py"})]
        )
    )
    store.append_message(
        AgentMessage.tool_result(tool_call_id="c1", tool_name="read_file", content="ok")
    )
    e_final = store.append_message(AgentMessage.assistant(text="分析完成"))
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_final.id, "message_id": str(a1.id)},
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/tree"
        )
        assert resp.status_code == 200
        by_id = {node["id"]: node for node in resp.json()["nodes"]}
        assert by_id[e_u1.id]["message_id"] == str(u1.id)
        assert by_id[e_u1.id]["is_tool_turn"] is False
        assert by_id[e_tool.id]["is_tool_turn"] is True
        assert by_id[e_final.id]["message_id"] == str(a1.id)
        assert by_id[e_final.id]["is_tool_turn"] is False

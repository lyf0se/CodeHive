"""会话树导航 API 与 branch_summary 生成/回放测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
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
from app.models.chat import Conversation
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

    monkeypatch.setattr(tree_service, "LLMGateway", lambda: _ConfiguredGateway())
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

    def fake_gateway():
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

    async def slow_summary(segment):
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

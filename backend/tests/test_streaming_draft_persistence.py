"""流式草稿实时增量落库与中断归一化回归测试。"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app.agent.bridge.chat_adapter import (
    _checkpoint_draft_assistant,
    _compose_live_steps,
    _persist_turn_assistant,
)
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.ai.types import AgentMessage
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.services.chat.persist import _save_assistant, list_messages
from app.services.chat.types import PreparedChat

# 非 async 测试不挂全局 asyncio mark，避免 PytestWarning
async_mark = pytest.mark.asyncio(loop_scope="session")


class _StubRuntime:
    """最小化模拟 AgentRuntime 的会话树写入能力。"""

    def __init__(self, store: JsonlSessionStore) -> None:
        self.session_store = store
        self.session = store.tree

    def _append_entry(self, kind: str, payload: dict[str, object]) -> None:
        self.session_store.append(kind, payload)  # type: ignore[arg-type]

    def _append_to_session(self, msg: AgentMessage) -> None:
        self.session_store.append_message(msg)


def test_compose_live_steps_captures_active_thinking_and_marks_interrupted() -> None:
    base_steps = [
        {"id": "tool-1", "tool": "write_file", "status": "done", "summary": "ok"},
        {"id": "tool-2", "tool": "bash", "status": "running", "args": "pytest"},
    ]
    live = _compose_live_steps(
        base_steps,
        ["先检查测试", "环境"],
        0.0,
        round_seq=2,
        mark_interrupted=False,
    )
    assert len(live) == 3
    assert live[1]["status"] == "running"
    assert live[2]["tool"] == "thinking"
    assert live[2]["status"] == "running"
    assert live[2]["text"] == "先检查测试环境"
    # 原始 steps 不得被原地改写
    assert len(base_steps) == 2

    interrupted = _compose_live_steps(
        base_steps,
        ["正在思考未完成"],
        0.0,
        round_seq=2,
        mark_interrupted=True,
    )
    assert interrupted[1]["status"] == "error"
    assert interrupted[2]["status"] == "error"
    assert interrupted[2]["text"] == "正在思考未完成"


@async_mark
async def test_save_assistant_existing_message_id_updates_in_place(db_session, workspace) -> None:
    conversation = Conversation(workspace_id=workspace.id, title="原位更新测试")
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)

    try:
        first = await _save_assistant(
            db_session,
            conversation.id,
            "",
            [],
            steps=[{"id": "think-0", "tool": "thinking", "status": "running", "text": "思考中"}],
        )
        updated = await _save_assistant(
            db_session,
            conversation.id,
            "完整回答",
            [],
            steps=[{"id": "think-0", "tool": "thinking", "status": "done", "text": "思考中"}],
            existing_message_id=first.id,
        )
        assert updated.id == first.id
        rows = (
            (
                await db_session.execute(
                    select(Message).where(Message.conversation_id == conversation.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].content == "完整回答"
        assert rows[0].steps[0]["status"] == "done"
    finally:
        await db_session.execute(delete(Message).where(Message.conversation_id == conversation.id))
        await db_session.execute(delete(Conversation).where(Conversation.id == conversation.id))
        await db_session.commit()


@async_mark
async def test_checkpoint_draft_survives_restart_normalizes_and_dedups_on_finish(
    db_session, workspace, tmp_path: Path
) -> None:
    conversation = Conversation(workspace_id=workspace.id, title="崩溃恢复测试")
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)

    user_msg = Message(
        conversation_id=conversation.id,
        role=MessageRole.USER.value,
        content="帮我用 SVG 画一只鹈鹕",
    )
    db_session.add(user_msg)
    await db_session.commit()
    await db_session.refresh(user_msg)

    store = JsonlSessionStore(
        default_session_file(str(conversation.id), workspace_root=tmp_path),
        session_id=str(conversation.id),
    )
    u_entry = store.append_message(
        AgentMessage.user("帮我用 SVG 画一只鹈鹕", metadata={"message_id": str(user_msg.id)})
    )
    assert u_entry.id

    runtime = _StubRuntime(store)
    prepared = PreparedChat(
        conversation_id=conversation.id,
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "帮我用 SVG 画一只鹈鹕"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=workspace.id,
        user_message_id=user_msg.id,
        workspace_root=str(tmp_path),
        context_stats={"tokens_in": 100, "tokens_out": 50},
    )

    try:
        # 1. 运行期思考 + 工具执行中实时落库草稿
        live_steps_1 = _compose_live_steps(
            [{"id": "call-1", "tool": "write_file", "status": "done", "summary": "wrote svg"}],
            ["先绘制基本轮廓"],
            0.0,
            round_seq=1,
        )
        draft_id = await _checkpoint_draft_assistant(
            prepared,
            runtime,  # type: ignore[arg-type]
            None,
            "",
            live_steps_1,
            [],
            [],
        )
        assert isinstance(draft_id, uuid.UUID)

        # 2. 再次更新同一草稿（新增工具仍在 running），不新建重复行
        live_steps_2 = _compose_live_steps(
            [
                {"id": "call-1", "tool": "write_file", "status": "done", "summary": "wrote svg"},
                {"id": "call-2", "tool": "bash", "status": "running", "args": "python check.py"},
            ],
            ["正在验证 SVG 结构"],
            0.0,
            round_seq=1,
        )
        draft_id_2 = await _checkpoint_draft_assistant(
            prepared,
            runtime,  # type: ignore[arg-type]
            draft_id,
            "草稿正文片段",
            live_steps_2,
            [],
            [],
        )
        assert draft_id_2 == draft_id

        # 3. 模拟后端未调用 done 就直接重启：has_active_run 为 False，list_messages 必须能读出思考与工具并把 running 转为 error
        msgs = await list_messages(db_session, workspace.id, conversation.id)
        assert len(msgs) == 2
        assert msgs[0].role == "user"
        assert msgs[1].id == draft_id
        assert msgs[1].content == "草稿正文片段"
        assert [step["tool"] for step in msgs[1].steps] == ["write_file", "bash", "thinking"]
        assert msgs[1].steps[0]["status"] == "done"
        assert msgs[1].steps[1]["status"] == "error"
        assert msgs[1].steps[2]["status"] == "error"
        assert msgs[1].steps[2]["text"] == "正在验证 SVG 结构"

        # 4. 若正常收尾并把真实助手节点关联到同一 draft_id，数据库与会话树视图依然只有 1 条助手消息
        asst_entry = store.append_message(AgentMessage.assistant(text="最终完成答复"))
        await _persist_turn_assistant(
            prepared,
            runtime,  # type: ignore[arg-type]
            "最终完成答复",
            [{"id": "call-1", "tool": "write_file", "status": "done"}],
            [],
            [],
            "",
            target_asst_entry_id=asst_entry.id,
            existing_message_id=draft_id,
        )
        msgs_after = await list_messages(db_session, workspace.id, conversation.id)
        assert len(msgs_after) == 2
        assert msgs_after[1].id == draft_id
        assert msgs_after[1].content == "最终完成答复"

        db_rows = (
            (
                await db_session.execute(
                    select(Message).where(Message.conversation_id == conversation.id)
                )
            )
            .scalars()
            .all()
        )
        assert len(db_rows) == 2
        # 会话树转 LLM 上下文时不得因为 db_draft_link custom 节点污染消息序列
        llm_msgs = store.tree.build_messages()
        assert len(llm_msgs) == 2
        assert isinstance(SimpleNamespace(msgs=llm_msgs).msgs[0], AgentMessage)
    finally:
        await db_session.execute(delete(Message).where(Message.conversation_id == conversation.id))
        await db_session.execute(delete(Conversation).where(Conversation.id == conversation.id))
        await db_session.commit()

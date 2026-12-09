"""会话运行轨迹（DSH 风格 /trace 接口）单测。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agent.session.store import JsonlSessionStore, default_session_file
from app.ai.types import AgentMessage, ImageBlock, ToolCallBlock
from app.main import app
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.models.workspace import Workspace
from app.services.chat.trace import conversation_trace

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _make_conversation(
    db_session, workspace_id: uuid.UUID, title: str = "轨迹测试"
) -> Conversation:
    conv = Conversation(workspace_id=workspace_id, title=title)
    db_session.add(conv)
    await db_session.commit()
    await db_session.refresh(conv)
    return conv


async def test_trace_projects_jsonl_branch_with_timing_usage_and_schemas(
    db_session, workspace, tmp_path
) -> None:
    conv = await _make_conversation(db_session, workspace.id)
    store = JsonlSessionStore(
        default_session_file(str(conv.id), workspace_root=tmp_path),
        session_id=str(conv.id),
    )

    user_msg = AgentMessage.user(
        "还是延迟",
        images=[
            ImageBlock(
                mime_type="image/png", data="base64==", name="shot.png", attachment_id="att-1"
            )
        ],
    )
    store.append_message(user_msg)
    store.append_message(AgentMessage.reminder("Time sampled while preparing turn 1"))

    asst_msg = AgentMessage.assistant(
        thinking="先查目录确认源码结构",
        text="我先读取关键文件。",
        tool_calls=[
            ToolCallBlock(
                id="call-1",
                name="read_file",
                arguments={"path": "README.md", "start_line": 1, "end_line": 20},
            )
        ],
        metadata={
            "provider": "custom",
            "model": "deepseek-chat",
            "started_at_ms": 1_700_000_000_000,
            "completed_at_ms": 1_700_000_002_500,
            "duration_ms": 2500,
            "ttft_ms": 420,
            "decoding_ms": 2080,
            "usage": {"input_tokens": 1200, "output_tokens": 180, "cache_read_tokens": 600},
        },
    )
    store.append_message(asst_msg)
    store.append_message(
        AgentMessage.tool_result(
            tool_call_id="call-1",
            tool_name="read_file",
            content='{"ok": true, "content": "# CodeHive"}',
            details={"duration_s": 0.345, "started_at_ms": 1_700_000_002_600},
        )
    )
    store.append_compaction(
        summary="前期讨论已压缩归档",
        first_kept_entry_id=user_msg.id,
        tokens_before=4096,
    )

    result = await conversation_trace(db_session, workspace.id, conv.id)
    assert result.conversation_id == conv.id
    assert result.model == "deepseek-chat"
    assert result.provider == "custom"

    kinds = [entry.kind for entry in result.entries]
    assert kinds == ["user", "context", "message", "tool", "compacted"]

    u_entry, ctx_entry, m_entry, t_entry, c_entry = result.entries
    assert u_entry.turn == 1
    assert u_entry.label == "图片 ×1 · 还是延迟"
    assert len(u_entry.attachments) == 1
    assert ctx_entry.turn == 1
    assert "<system-reminder>" in (ctx_entry.output_detail or "")

    assert m_entry.turn == 1
    assert m_entry.step == 1
    assert m_entry.request_index == 1
    assert m_entry.thinking == "先查目录确认源码结构"
    assert m_entry.duration_ms == 2500
    assert m_entry.ttft_ms == 420
    assert m_entry.decoding_ms == 2080
    assert m_entry.usage is not None
    assert m_entry.usage.input_tokens == 1200

    assert t_entry.parent_id == m_entry.id
    assert t_entry.tool_name == "read_file"
    assert t_entry.duration_ms == 345
    assert t_entry.started_at_ms == 1_700_000_002_600
    assert "README.md" in t_entry.args_preview
    assert "read_file" in result.tool_schemas
    assert result.tool_schemas["read_file"].parameters

    assert c_entry.output_detail == "前期讨论已压缩归档"


async def test_trace_falls_back_to_db_messages_and_enforces_workspace_scope(
    db_session, workspace, tmp_path
) -> None:
    conv = await _make_conversation(db_session, workspace.id, title="DB 回退测试")
    t0 = datetime.now(timezone.utc)
    db_session.add(
        Message(
            conversation_id=conv.id,
            role=MessageRole.USER.value,
            content="检查构建脚本",
            citations=[],
            steps=[],
            todos=[],
            changed_files=[],
            created_at=t0,
        )
    )
    db_session.add(
        Message(
            conversation_id=conv.id,
            role=MessageRole.ASSISTANT.value,
            content="已检查完成",
            citations=[],
            steps=[
                {"id": "think-1", "tool": "thinking", "kind": "reasoning", "text": "先看脚本"},
                {
                    "id": "call-b1",
                    "tool": "bash",
                    "status": "done",
                    "args": '{"command": "echo ok"}',
                    "output": "ok\n",
                    "duration_s": 1.25,
                },
            ],
            todos=[],
            changed_files=[],
            tokens_in=500,
            tokens_out=120,
            created_at=t0 + timedelta(seconds=1),
        )
    )
    other_ws = Workspace(name="Other", root_path=str(tmp_path / "other"))
    db_session.add(other_ws)
    await db_session.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(f"/api/workspaces/{workspace.id}/conversations/{conv.id}/trace")
        assert resp.status_code == 200
        body = resp.json()
        assert [e["kind"] for e in body["entries"]] == ["user", "message", "tool"]
        assert body["entries"][1]["thinking"] == "先看脚本"
        assert body["entries"][1]["usage"]["input_tokens"] == 500
        assert body["entries"][2]["tool_name"] == "bash"
        assert body["entries"][2]["duration_ms"] == 1250
        assert "bash" in body["tool_schemas"]

        denied = await client.get(f"/api/workspaces/{other_ws.id}/conversations/{conv.id}/trace")
        assert denied.status_code == 404

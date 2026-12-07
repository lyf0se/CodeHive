"""交互式 HTML 导出、节点书签与命名节点 API 测试。"""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest

from app.agent.session.store import JsonlSessionStore, default_session_file
from app.ai.types import AgentMessage
from app.main import app
from app.models.chat import Conversation, Message
from app.services.chat.extras import export_conversation

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _conversation(db_session, workspace_id: uuid.UUID, title: str) -> Conversation:
    conversation = Conversation(workspace_id=workspace_id, title=title)
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    return conversation


async def _message(
    db_session,
    conversation_id: uuid.UUID,
    role: str,
    content: str,
) -> Message:
    message = Message(conversation_id=conversation_id, role=role, content=content)
    db_session.add(message)
    await db_session.commit()
    await db_session.refresh(message)
    return message


def _store(tmp_path: Path, conversation_id: uuid.UUID) -> JsonlSessionStore:
    path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    return JsonlSessionStore(
        path,
        session_id=str(conversation_id),
        conversation_id=str(conversation_id),
        workspace_id="test-workspace",
    )


async def test_html_export_is_self_contained_and_escaped(db_session, workspace, tmp_path) -> None:
    """导出为自包含 HTML：含树/label/session_info，正文与标签全部转义，密钥脱敏。"""
    conversation = await _conversation(db_session, workspace.id, "HTML 导出 <测试>")
    user = await _message(
        db_session,
        conversation.id,
        "user",
        "<script>alert(1)</script> 请解释这段代码",
    )
    secret = "sk-" + "A" * 24
    assistant = await _message(
        db_session,
        conversation.id,
        "assistant",
        f"这是回答，附带凭证 {secret}",
    )

    store = _store(tmp_path, conversation.id)
    user_entry = store.append_message(
        AgentMessage.user(
            "<script>alert(1)</script> 请解释这段代码",
            metadata={"message_id": str(user.id)},
        )
    )
    assistant_entry = store.append_message(
        AgentMessage.assistant(
            text=f"这是回答，附带凭证 {secret}",
            metadata={"message_id": str(assistant.id)},
        )
    )
    store.set_entry_label(assistant_entry.id, "<img src=x onerror=alert(1)>")
    store.append_session_info(
        title="里程碑 <script>alert(2)</script>",
        description="阶段说明",
        parent_id=user_entry.id,
    )

    content, media_type = await export_conversation(
        db_session, workspace.id, conversation.id, fmt="html"
    )

    assert media_type == "text/html"
    assert content.startswith("<!DOCTYPE html>")
    # 左侧树、label 与命名节点标题均存在。
    assert "tree-root" in content
    assert "里程碑" in content
    assert "&lt;img src=x onerror=alert(1)&gt;" in content
    # 严格转义：任何用户可控内容都不能还原成可执行标签。
    assert "<script>alert(1)</script>" not in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(2)</script>" not in content
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in content
    # 密钥脱敏。
    assert secret not in content
    assert "[REDACTED]" in content
    # 无外链资源。
    assert "<link" not in content
    assert "<script src" not in content
    assert 'src="http' not in content


async def test_export_endpoint_supports_html_and_keeps_other_formats(
    db_session, workspace, tmp_path
) -> None:
    """HTTP 导出：html 分支可用，文件名安全，md/json 旧行为不回归。"""
    conversation = await _conversation(db_session, workspace.id, "端到端导出")
    await _message(db_session, conversation.id, "user", "你好")
    store = _store(tmp_path, conversation.id)
    store.append_message(AgentMessage.user("你好"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        base = f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/export"
        html_resp = await client.get(base, params={"fmt": "html"})
        assert html_resp.status_code == 200
        assert html_resp.headers["content-type"].startswith("text/html")
        disposition = html_resp.headers["content-disposition"]
        assert disposition.startswith("attachment; filename=")
        assert disposition.endswith(f'conversation-{conversation.id}.html"')
        assert "\r" not in disposition and "\n" not in disposition
        assert "<!DOCTYPE html>" in html_resp.text

        md_resp = await client.get(base, params={"fmt": "md"})
        assert md_resp.status_code == 200
        assert md_resp.headers["content-type"].startswith("text/markdown")

        json_resp = await client.get(base, params={"fmt": "json"})
        assert json_resp.status_code == 200
        assert json_resp.headers["content-type"].startswith("application/json")


async def test_node_label_and_session_info_api(db_session, workspace, tmp_path) -> None:
    """label 设置/清除与 session_info 写入接口，且树读取随节点返回。"""
    conversation = await _conversation(db_session, workspace.id, "节点元数据")
    store = _store(tmp_path, conversation.id)
    first = store.append_message(AgentMessage.user("第一问"))
    second = store.append_message(AgentMessage.assistant(text="回答"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        prefix = f"/api/workspaces/{workspace.id}/conversations/{conversation.id}"

        set_resp = await client.put(
            f"{prefix}/entries/{second.id}/label",
            json={"label": "<b>关键回答</b>"},
        )
        assert set_resp.status_code == 200
        assert set_resp.json() == {"entry_id": second.id, "label": "<b>关键回答</b>"}

        tree_resp = await client.get(f"{prefix}/tree")
        assert tree_resp.status_code == 200
        nodes = {node["id"]: node for node in tree_resp.json()["nodes"]}
        assert nodes[second.id]["label"] == "<b>关键回答</b>"
        assert nodes[first.id]["label"] == ""

        info_resp = await client.post(
            f"{prefix}/session-info",
            json={
                "title": "阶段里程碑",
                "description": "第一阶段完成",
                "parent_entry_id": first.id,
            },
        )
        assert info_resp.status_code == 201
        info = info_resp.json()
        assert info["kind"] == "session_info"
        assert info["title"] == "阶段里程碑"
        # 命名节点不移动活跃游标。
        assert info["active_entry_id"] == second.id

        tree_resp = await client.get(f"{prefix}/tree")
        nodes = tree_resp.json()["nodes"]
        info_nodes = [node for node in nodes if node["kind"] == "session_info"]
        assert len(info_nodes) == 1
        assert info_nodes[0]["session_info"] == {
            "title": "阶段里程碑",
            "description": "第一阶段完成",
        }

        clear_resp = await client.delete(f"{prefix}/entries/{second.id}/label")
        assert clear_resp.status_code == 200
        assert clear_resp.json() == {"entry_id": second.id, "label": ""}
        tree_resp = await client.get(f"{prefix}/tree")
        nodes = {node["id"]: node for node in tree_resp.json()["nodes"]}
        assert nodes[second.id]["label"] == ""

        missing_resp = await client.put(f"{prefix}/entries/ent-missing/label", json={"label": "x"})
        assert missing_resp.status_code == 404

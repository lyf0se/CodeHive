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


async def test_html_export_active_branch_db_message_link_compression_and_deep_tree(
    db_session, workspace, tmp_path
) -> None:
    """S4-P0-11 & S4-P1-7 & S4-P2-3：真实 db_message_link 链路压缩、游标高亮、活跃分支投影、深树非递归与 SHA-256 CSP。"""
    conversation = await _conversation(db_session, workspace.id, "真实链路导出")
    u1 = await _message(db_session, conversation.id, "user", "第一轮问题")
    a1_old = await _message(db_session, conversation.id, "assistant", "被放弃分支回答")
    a1_new = await _message(db_session, conversation.id, "assistant", "活跃分支回答")

    store = _store(tmp_path, conversation.id)
    e_u1 = store.append_message(AgentMessage.user("第一轮问题"))
    e_u1_link = store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_u1.id, "message_id": str(u1.id)},
    )
    e_old = store.append_message(
        AgentMessage.assistant(text="被放弃分支回答"), parent_id=e_u1_link.id
    )
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_old.id, "message_id": str(a1_old.id)},
    )
    # 切回 e_u1_link 开新分支并写入 branch_summary + 新助手消息 + db_message_link
    store.branch(e_u1_link.id)
    e_sum = store.append(
        "branch_summary",
        {"summary": "旧分支摘要内容 \ud800"},
        parent_id=e_u1_link.id,
    )
    e_new = store.append_message(
        AgentMessage.assistant(text="活跃分支回答 \ud800"), parent_id=e_sum.id
    )
    store.append(
        "custom",
        {"type": "db_message_link", "entry_id": e_new.id, "message_id": str(a1_new.id)},
    )

    from app.services.chat.extras import _build_export_nodes, _render_nav_tree

    nodes = _build_export_nodes(store)
    by_id = {n["id"]: n for n in nodes}
    # 压缩内部 db_message_link 后，e_sum 父链指向 e_u1，而非断裂成根节点
    assert by_id[e_sum.id]["parent_id"] == e_u1.id
    assert by_id[e_new.id]["parent_id"] == e_sum.id
    # leaf_id 停在 db_message_link 时回溯到 e_new 命中 cursor
    assert by_id[e_new.id]["cursor"] is True

    content, _ = await export_conversation(db_session, workspace.id, conversation.id, fmt="html")
    main_body = content.split("<main", 1)[1]
    assert "活跃分支回答" in main_body
    assert "旧分支摘要内容" in main_body
    assert "被放弃分支回答" not in main_body
    md_content, _ = await export_conversation(db_session, workspace.id, conversation.id, fmt="md")
    assert "被放弃分支回答" not in md_content
    assert "旧分支摘要内容" in md_content
    assert f'id="nav-entry-{e_sum.id}"' in content
    assert f'<article class="message role-assistant" id="entry-{e_sum.id}">' in content
    assert "script-src 'sha256-" in content
    assert "script-src 'unsafe-inline'" not in content

    # HTTP 响应头包含 nosniff 与 no-store
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(
            f"/api/workspaces/{workspace.id}/conversations/{conversation.id}/export",
            params={"fmt": "html"},
        )
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("cache-control") == "no-store"

    # 深树（1600 层）非递归渲染不触发 RecursionError
    deep_nodes = [
        {
            "id": f"n-{i}",
            "parent_id": f"n-{i - 1}" if i > 0 else None,
            "kind": "message",
            "kind_label": "消息",
            "label": "",
            "preview": f"msg-{i}",
            "session_info": None,
            "active": True,
            "cursor": i == 1599,
            "anchor": f"entry-n-{i}",
        }
        for i in range(1600)
    ]
    deep_html = _render_nav_tree(deep_nodes)
    assert "msg-1599" in deep_html


async def test_label_session_info_conflict_while_running_and_forbid_branch_to_session_info(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """S4-P0-10 & S4-P2-3：运行中会话禁止写入 label/session-info (409)；禁止切分支到 session_info (400)。"""
    from app.agent.bridge import session_runner

    conversation = await _conversation(db_session, workspace.id, "互斥校验")
    store = _store(tmp_path, conversation.id)
    e1 = store.append_message(AgentMessage.user("hello"))
    info = store.append_session_info(title="里程碑节点", parent_id=e1.id)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        prefix = f"/api/workspaces/{workspace.id}/conversations/{conversation.id}"

        # session_info 节点在 /tree 中有预览，且禁止切换到该节点
        tree_resp = await client.get(f"{prefix}/tree")
        assert tree_resp.status_code == 200
        info_node = next(n for n in tree_resp.json()["nodes"] if n["id"] == info.id)
        assert info_node["preview"] == "里程碑节点"

        branch_resp = await client.post(f"{prefix}/branch", json={"entry_id": info.id})
        assert branch_resp.status_code == 400

        monkeypatch.setattr(
            session_runner,
            "conversation_in_flight",
            lambda cid: cid == str(conversation.id),
        )
        assert (
            await client.put(f"{prefix}/entries/{e1.id}/label", json={"label": "tag"})
        ).status_code == 409
        assert (await client.delete(f"{prefix}/entries/{e1.id}/label")).status_code == 409
        assert (
            await client.post(f"{prefix}/session-info", json={"title": "blocked"})
        ).status_code == 409

        # S4R2 P2：跨 workspace 访问运行中会话应先验归属返回 404 而非 409
        other_ws_id = uuid.uuid4()
        other_prefix = f"/api/workspaces/{other_ws_id}/conversations/{conversation.id}"
        assert (
            await client.put(f"{other_prefix}/entries/{e1.id}/label", json={"label": "probe"})
        ).status_code == 404
        assert (await client.delete(f"{other_prefix}/entries/{e1.id}/label")).status_code == 404
        assert (
            await client.post(f"{other_prefix}/session-info", json={"title": "probe"})
        ).status_code == 404

        # S4R2 P2：HTML 导出响应头与 <meta> CSP 完全一致
        exp_resp = await client.get(f"{prefix}/export", params={"fmt": "html"})
        assert exp_resp.status_code == 200
        from app.services.chat.extras import HTML_EXPORT_CSP

        assert exp_resp.headers.get("content-security-policy") == HTML_EXPORT_CSP
        assert f'content="{HTML_EXPORT_CSP}"' in exp_resp.text


async def test_html_export_truncation_keeps_recent_window_and_caps_nav_budget(
    db_session, workspace, tmp_path, monkeypatch
) -> None:
    """S4R2 P1：超限截断侧栏与正文对齐保留最近窗口、保留 cursor 并确保 nav+正文受总字节上限约束。"""
    from app.services.chat import extras as extras_mod

    conversation = await _conversation(db_session, workspace.id, "大树截断导出")
    store = _store(tmp_path, conversation.id)
    prev_id = None
    last_msg_id = None
    for idx in range(15):
        msg = await _message(db_session, conversation.id, "user", f"turn-msg-{idx}")
        ent = store.append_message(AgentMessage.user(f"turn-msg-{idx}"), parent_id=prev_id)
        link = store.append(
            "custom",
            {"type": "db_message_link", "entry_id": ent.id, "message_id": str(msg.id)},
            parent_id=ent.id,
        )
        prev_id = link.id
        last_msg_id = str(msg.id)

    monkeypatch.setattr(extras_mod, "_MAX_EXPORT_ITEMS", 5)
    html_text, _ = await export_conversation(db_session, workspace.id, conversation.id, fmt="html")
    # 侧栏与正文必须同时保留最近窗口（最后一条在，最旧一条已被截去）
    assert "turn-msg-14" in html_text
    assert f'data-target="msg-{last_msg_id}"' in html_text
    assert 'class="tree-item active cursor"' in html_text
    assert "turn-msg-0" not in html_text

    # 验证 nav_html 与 body_html 总字节预算受控（大幅缩紧预算模拟 5000 条大 session_info）
    info_store = _store(tmp_path, (await _conversation(db_session, workspace.id, "大侧栏预算")).id)
    parent = None
    for idx in range(12):
        ent = info_store.append_session_info(
            title=f"milestone-{idx}",
            description="D" * 400,
            parent_id=parent,
        )
        parent = ent.id
    monkeypatch.setattr(extras_mod, "_MAX_EXPORT_ITEMS", 5000)
    monkeypatch.setattr(extras_mod, "_MAX_HTML_NAV_BYTES", 1500)
    monkeypatch.setattr(extras_mod, "_MAX_HTML_EXPORT_BYTES", 2000)
    nodes = extras_mod._build_export_nodes(info_store)
    assert len(nodes[0]["session_info"]["description"]) == 400
    long_conv = await _conversation(db_session, workspace.id, "预算上限测试")
    for idx in range(10):
        await _message(db_session, long_conv.id, "assistant", f"body-line-{idx}-" + ("B" * 300))
    rendered = extras_mod._render_conversation_html(
        long_conv, await extras_mod._messages(db_session, long_conv.id), info_store
    )
    assert "milestone-11" in rendered
    assert "milestone-0" not in rendered

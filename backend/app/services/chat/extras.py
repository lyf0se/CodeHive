"""会话附加能力：上下文压缩、导出、长期目标、反馈。

对应输入框「+」菜单里的 压缩 / 下载日志 / 目标 / 反馈 四项。
压缩复用已有的 conversation.summary / summary_count 字段（不改表）；
导出把整段对话渲染成 Markdown 或 JSON；目标存在 conversation.goal；
反馈追加到工作区的 .codehive/feedback.jsonl。
"""

from __future__ import annotations

import base64
import hashlib
import html as html_lib
import json
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.compaction.compaction import SUMMARY_SYSTEM, summarize as summarize_conversation
from app.core.errors import AppError
from app.core.security import redact_secrets
from app.models.chat import Conversation, Message
from app.models.workspace import Workspace

# 保留旧常量名供外部引用；/compact 与 Agent 自动压缩共用同一套交接单提示词。
COMPACT_SYSTEM = SUMMARY_SYSTEM


async def _conversation(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise AppError(404, "conversation_not_found", "Conversation not found")
    return conversation


async def _messages(db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.scalars().all())


async def compact_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    keep_recent: int = 4,
    custom_instructions: str = "",
) -> dict[str, Any]:
    """把除最近若干条之外的对话压缩成统一工程交接摘要，写回 DB 并同步会话树。

    复用 ``compaction.summarize()``：传入已有摘要做增量合并，并通过
    ``custom_instructions`` 透传 ``/compact <instructions>`` 的额外关注点。
    """
    from app.agent.compaction.context_stats import approx_tokens
    from app.agent.session.store import JsonlSessionStore, default_session_file
    from app.ai.gateway import LLMGateway

    conversation = await _conversation(db, workspace_id, conversation_id)
    workspace = await db.get(Workspace, workspace_id)
    messages = await _messages(db, conversation_id)
    if len(messages) <= keep_recent:
        return {
            "compacted": 0,
            "summary_count": conversation.summary_count,
            "summary": conversation.summary,
            "reason": "too_short",
        }

    head = messages[: len(messages) - keep_recent]
    # 只增量压缩尚未覆盖的 head 片段，避免重复摘要既有内容。
    start_offset = min(int(conversation.summary_count or 0), len(head))
    delta_head = head[start_offset:]
    if not delta_head:
        return {
            "compacted": 0,
            "summary_count": conversation.summary_count,
            "summary": conversation.summary,
            "reason": "already_compacted",
        }

    result = await summarize_conversation(
        LLMGateway(),
        conversation.summary or "",
        delta_head,
        custom_instructions=custom_instructions,
    )
    summary = (result.text or "").strip()
    if not summary:
        raise AppError(502, "compact_failed", "The model returned an empty summary")

    conversation.summary = summary
    conversation.summary_count = len(head)
    await db.commit()

    if workspace is not None and workspace.root_path:
        try:
            sess_path = default_session_file(
                str(conversation_id), workspace_root=Path(workspace.root_path)
            )
            if sess_path.is_file():
                store = JsonlSessionStore(
                    sess_path,
                    session_id=str(conversation_id),
                    conversation_id=str(conversation_id),
                    workspace_id=str(workspace_id),
                )
                kept_messages = messages[len(messages) - keep_recent :]
                first_kept_id = ""
                branch = store.tree.get_branch()
                for kept_msg in kept_messages:
                    matched_entry = store.tree.find_entry_for_db_message(str(kept_msg.id))
                    if matched_entry is not None:
                        first_kept_id = matched_entry.id
                        break
                if not first_kept_id and branch:
                    msg_entries = [
                        e
                        for e in branch
                        if e.kind == "message"
                        and isinstance(e.payload.get("message"), dict)
                        and e.payload["message"].get("role") in {"user", "assistant"}
                    ]
                    if msg_entries:
                        anchor = msg_entries[max(0, len(msg_entries) - len(kept_messages))]
                        first_kept_id = anchor.id
                    else:
                        first_kept_id = branch[-1].id

                from app.agent.compaction.compaction import FileOps
                from app.agent.session.tree import deserialize_message

                # 手动 /compact 也必须延续文件台账：继承上一份带 file_ops 的压缩
                # 锚点，并合并本次被压缩区间消息的工具调用，避免下一次自动压缩
                # 因空锚点清零台账。仅在命中真正含 file_ops 的锚点时才锁定起算
                # 边界；跨越无 file_ops 的旧锚点不锁边界，否则会漏扫二者之间的
                # 文件操作（S1-R2）。
                file_ops = FileOps()
                previous_kept_id = ""
                previous_anchor_idx = -1
                for idx in range(len(branch) - 1, -1, -1):
                    entry = branch[idx]
                    if entry.kind != "compaction":
                        continue
                    payload_ops = entry.payload.get("file_ops")
                    if not payload_ops:
                        # 旧版/空台账锚点：不能作为起算边界，继续向前找。
                        continue
                    previous_anchor_idx = idx
                    previous_kept_id = str(entry.payload.get("first_kept_entry_id") or "")
                    file_ops.merge(FileOps.from_dict(payload_ops))
                    break
                start_idx = 0
                if previous_kept_id:
                    start_idx = next(
                        (i for i, e in enumerate(branch) if e.id == previous_kept_id),
                        previous_anchor_idx + 1,
                    )
                elif previous_anchor_idx >= 0:
                    start_idx = previous_anchor_idx + 1
                end_idx = next(
                    (i for i, e in enumerate(branch) if e.id == first_kept_id),
                    len(branch),
                )
                # 与 SessionTree.build_messages 对齐：context_edit 是 append-only 的，
                # 后一次覆盖前一次；必须扫描整条 branch —— 只扫 [start_idx, end_idx)
                # 会漏掉位于 end_idx 之后、针对区间内消息的 omission（R3-5）。
                context_edits: dict[str, Any] = {}
                for entry in branch:
                    if entry.kind != "context_edit":
                        continue
                    target_id = str(entry.payload.get("target_message_id") or "")
                    if target_id:
                        context_edits[target_id] = entry.payload.get("replacement")
                omitted_ids = {
                    target_id
                    for target_id, replacement in context_edits.items()
                    if replacement is None
                }
                compressed_messages = [
                    deserialize_message(entry.payload["message"])
                    for entry in branch[start_idx:end_idx]
                    if entry.kind == "message"
                    and isinstance(entry.payload.get("message"), dict)
                    and str(entry.payload["message"].get("id") or "") not in omitted_ids
                ]
                file_ops.record_messages(compressed_messages)

                store.append_compaction(
                    summary=summary,
                    first_kept_entry_id=first_kept_id,
                    tokens_before=sum(approx_tokens(m.content or "") for m in messages),
                    file_ops=file_ops.to_dict(),
                )
        except Exception:
            pass

    return {
        "compacted": len(delta_head),
        "summary_count": conversation.summary_count,
        "summary": summary,
        "reason": "",
    }


# ----------------------------------------------------------------------
# HTML 导出：自包含单文件 + 左侧会话树导航
# ----------------------------------------------------------------------

# 树导航中展示的节点类型；context_edit / model_change / custom 等内部节点不展示。
_HTML_TREE_KINDS = {"message", "compaction", "branch_summary", "session_info"}
_HTML_KIND_LABELS = {
    "message": "消息",
    "compaction": "压缩",
    "branch_summary": "分支摘要",
    "session_info": "里程碑",
}
_HTML_ROLE_LABELS = {
    "user": "你",
    "assistant": "CodeHive",
    "system": "系统",
    "tool_result": "工具",
}
_HTML_ROLE_CLASSES = {"user", "assistant", "system", "tool_result"}
_MAX_EXPORT_ITEMS = 5_000
_MAX_HTML_EXPORT_BYTES = 8 * 1024 * 1024
_MAX_HTML_NAV_BYTES = 2 * 1024 * 1024
_MAX_SESSION_INFO_DESC_CHARS = 500


def _sanitize_surrogates(text: str) -> str:
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _html_escape(value: Any) -> str:
    """导出 HTML 的唯一出口：先脱敏密钥与清洗代理字符，再做 HTML 转义（防 XSS）。"""
    safe = _sanitize_surrogates(redact_secrets(str(value if value is not None else "")))
    return html_lib.escape(safe, quote=True)


def _collapse_text(value: Any, limit: int = 120) -> str:
    """把节点正文压成单行预览（仅用于导航，不影响消息正文）。"""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _export_entry_preview(entry: Any) -> str:
    """为树节点生成一段可读预览：消息正文/压缩摘要/命名节点标题。"""
    if entry.kind == "session_info":
        return str(entry.payload.get("title") or "")
    if entry.kind in {"compaction", "branch_summary"}:
        return _collapse_text(entry.payload.get("summary"))
    if entry.kind == "message":
        from app.agent.session.tree import deserialize_message

        raw_message = entry.payload.get("message")
        if not isinstance(raw_message, dict):
            return ""
        try:
            message = deserialize_message(raw_message)
        except Exception:  # pragma: no cover - 防御损坏节点
            return ""
        text = message.text_content().strip()
        if not text:
            calls = message.tool_calls()
            text = "、".join(call.name for call in calls if call.name)
        if not text:
            text = message.thinking_content().strip()
        return _collapse_text(text)
    return ""


def _entry_db_message_id(entry: Any) -> str:
    """从消息节点 metadata 读取关联的 DB 消息 ID。"""
    if entry.kind != "message":
        return ""
    raw_message = entry.payload.get("message")
    metadata = raw_message.get("metadata") if isinstance(raw_message, dict) else None
    if not isinstance(metadata, dict):
        return ""
    return str(metadata.get("message_id") or "")


def _db_message_links(store: Any) -> dict[str, str]:
    """构建 ``entry_id -> message_id`` 反查表（来自 db_message_link 记录）。"""
    links: dict[str, str] = {}
    for entry in store.tree.entries:
        if entry.kind != "custom" or entry.payload.get("type") != "db_message_link":
            continue
        entry_id = str(entry.payload.get("entry_id") or "")
        message_id = str(entry.payload.get("message_id") or "")
        if entry_id and message_id:
            links[entry_id] = message_id
    return links


def _load_export_store(conversation_id: uuid.UUID, workspace: Workspace | None) -> Any | None:
    """只读加载导出用的会话树；文件不存在或损坏时返回 ``None``。"""
    if workspace is None or not workspace.root_path:
        return None
    from app.agent.session.store import JsonlSessionStore, default_session_file

    try:
        path = default_session_file(
            str(conversation_id), workspace_root=Path(workspace.root_path).resolve()
        )
        if not path.is_file() or path.stat().st_size <= 0:
            return None
        return JsonlSessionStore(
            path,
            session_id=str(conversation_id),
            conversation_id=str(conversation_id),
            workspace_id=str(workspace.id),
        )
    except Exception:  # pragma: no cover - 导出不能因树文件异常而失败
        return None


def _build_export_nodes(store: Any) -> list[dict[str, Any]]:
    """把会话树投影成导出导航节点（压缩 db_message_link 等内部父链，准确高亮游标）。"""
    if store is None:
        return []
    entries = list(store.tree.entries)
    by_id = {entry.id: entry for entry in entries}

    def nearest_visible_id(start_id: str | None) -> str | None:
        cursor = start_id
        visited: set[str] = set()
        while cursor:
            if cursor in visited:
                return None
            visited.add(cursor)
            candidate = by_id.get(cursor)
            if candidate is None:
                return None
            if candidate.kind in _HTML_TREE_KINDS:
                return candidate.id
            cursor = candidate.parent_id
        return None

    active_ids = {entry.id for entry in store.tree.get_branch() if entry.kind in _HTML_TREE_KINDS}
    links = _db_message_links(store)
    effective_leaf_id = nearest_visible_id(store.tree.leaf_id)
    visible_entries = [entry for entry in entries if entry.kind in _HTML_TREE_KINDS]
    if len(visible_entries) > _MAX_EXPORT_ITEMS:
        visible_entries = visible_entries[-_MAX_EXPORT_ITEMS:]
    kept_ids = {entry.id for entry in visible_entries}

    def nearest_kept_visible_id(start_id: str | None) -> str | None:
        cursor = start_id
        visited: set[str] = set()
        while cursor:
            if cursor in visited:
                return None
            visited.add(cursor)
            candidate = by_id.get(cursor)
            if candidate is None:
                return None
            if candidate.id in kept_ids:
                return candidate.id
            cursor = candidate.parent_id
        return None

    nodes: list[dict[str, Any]] = []
    for entry in visible_entries:
        label = store.tree.label_for(entry)
        message_id = _entry_db_message_id(entry) or links.get(entry.id, "")
        session_info: dict[str, str] | None = None
        if entry.kind == "session_info":
            raw_desc = str(entry.payload.get("description") or "")
            if len(raw_desc) > _MAX_SESSION_INFO_DESC_CHARS:
                raw_desc = raw_desc[:_MAX_SESSION_INFO_DESC_CHARS].rstrip() + "..."
            session_info = {
                "title": str(entry.payload.get("title") or ""),
                "description": raw_desc,
            }
        nodes.append(
            {
                "id": entry.id,
                "parent_id": nearest_kept_visible_id(entry.parent_id),
                "kind": entry.kind,
                "kind_label": _HTML_KIND_LABELS.get(entry.kind, entry.kind),
                "label": label,
                "preview": _export_entry_preview(entry),
                "session_info": session_info,
                "active": entry.id in active_ids,
                "cursor": entry.id == effective_leaf_id,
                # 有对应 DB 消息时锚到正文；否则锚到正文摘要或侧栏占位。
                "anchor": f"msg-{message_id}" if message_id else f"entry-{entry.id}",
            }
        )
    return nodes


def _render_nav_item(node: dict[str, Any]) -> str:
    """渲染单个导航节点（所有用户内容均经过转义，侧栏 ID 使用 nav-entry-* 避免与正文冲突）。"""
    node_id = _html_escape(node["id"])
    anchor = _html_escape(node["anchor"])
    classes = ["tree-item"]
    if node["active"]:
        classes.append("active")
    if node["cursor"]:
        classes.append("cursor")
    session_info = node["session_info"]
    title = (
        node["label"]
        or (str(session_info.get("title") or "") if session_info else "")
        or node["preview"]
        or node["kind_label"]
    )
    parts = [
        f'<li class="{" ".join(classes)}">',
        f'<a href="#{anchor}" data-target="{anchor}" id="nav-entry-{node_id}">',
        f'<span class="kind">{_html_escape(node["kind_label"])}</span>',
        f'<span class="title">{_html_escape(title)}</span>',
        "</a>",
    ]
    # label 与正文预览同时存在时补一行小字，避免书签遮住上下文。
    if node["label"] and node["preview"] and node["label"] != node["preview"]:
        parts.append(f'<div class="preview">{_html_escape(node["preview"])}</div>')
    if session_info is not None:
        parts.append('<div class="session-info">')
        parts.append(f'<div class="si-title">{_html_escape(session_info["title"])}</div>')
        if session_info.get("description"):
            parts.append(f'<div class="si-desc">{_html_escape(session_info["description"])}</div>')
        parts.append("</div>")
    return "".join(parts)


def _render_nav_tree(nodes: list[dict[str, Any]]) -> str:
    """用显式栈迭代渲染树状导航（避免深会话递归栈溢出）；缺失父节点的节点提升为根节点。"""
    if not nodes:
        return '<p class="empty">该会话暂无结构化树数据。</p>'
    included = {node["id"] for node in nodes}
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    roots: list[dict[str, Any]] = []
    for node in nodes:
        parent = node["parent_id"]
        if parent and parent in included:
            children[parent].append(node)
        else:
            roots.append(node)

    out: list[str] = ['<ul class="tree-root">']
    stack: list[tuple[str, Any]] = [("open", node) for node in reversed(roots)]
    seen: set[str] = set()
    while stack:
        op, payload = stack.pop()
        if op == "close_ul_li":
            out.append("</ul></li>")
            continue
        if op == "close_li":
            out.append("</li>")
            continue
        node = payload
        node_id = node["id"]
        if node_id in seen:
            # 损坏文件可能形成环：跳过已访问节点，保证导出不会死循环。
            continue
        seen.add(node_id)
        out.append(_render_nav_item(node))
        child_items = children.get(node_id, [])
        if child_items:
            out.append('<ul class="tree-children">')
            stack.append(("close_ul_li", None))
            for child in reversed(child_items):
                stack.append(("open", child))
        else:
            stack.append(("close_li", None))
    out.append("</ul>")
    return "".join(out)


def _render_message_article(item: Any) -> str:
    """渲染右侧单条消息或 branch_summary；正文先脱敏再严格转义。"""
    if isinstance(item, dict) and item.get("kind") == "summary":
        entry_id = _html_escape(item["entry_id"])
        created_at = _html_escape(item.get("created_at") or "")
        summary_text = _html_escape(item.get("content") or "")
        return (
            f'<article class="message role-assistant" id="entry-{entry_id}">'
            "<header>"
            '<span class="role">分支摘要</span>'
            f"<time>{created_at}</time>"
            "</header>"
            f'<pre class="body">{summary_text}</pre>'
            "</article>"
        )
    role = str(item.role or "assistant")
    role_class = role if role in _HTML_ROLE_CLASSES else "other"
    role_label = _HTML_ROLE_LABELS.get(role, role)
    created_at = item.created_at.isoformat() if item.created_at is not None else ""
    return (
        f'<article class="message role-{role_class}" id="msg-{_html_escape(item.id)}">'
        "<header>"
        f'<span class="role">{_html_escape(role_label)}</span>'
        f"<time>{_html_escape(created_at)}</time>"
        "</header>"
        f'<pre class="body">{_html_escape(item.content or "")}</pre>'
        "</article>"
    )


_HTML_STYLE = """
:root{color-scheme:light dark;--bg:#f7f7f5;--panel:#ffffff;--text:#1f2328;--muted:#6b7280;
--line:#e5e7eb;--accent:#2563eb;--accent-soft:#dbeafe;--code:#f3f4f6;}
@media (prefers-color-scheme:dark){:root{--bg:#111318;--panel:#171a21;--text:#e6e6e6;
--muted:#9ca3af;--line:#2a2f3a;--accent:#60a5fa;--accent-soft:#1e3a5f;--code:#0d1117;}}
*{box-sizing:border-box}html,body{margin:0;height:100%}
body{background:var(--bg);color:var(--text);font:14px/1.6 -apple-system,BlinkMacSystemFont,
"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.layout{display:flex;min-height:100vh}
.sidebar{width:320px;flex:0 0 320px;border-right:1px solid var(--line);background:var(--panel);
padding:20px 16px;overflow:auto;position:sticky;top:0;height:100vh}
.sidebar h1{font-size:16px;line-height:1.4;margin:0 0 6px}
.meta{color:var(--muted);font-size:12px;margin-bottom:18px}
.tree-root,.tree-children{list-style:none;margin:0;padding:0}
.tree-children{margin-left:14px;border-left:1px dashed var(--line);padding-left:10px}
.tree-item{margin:2px 0}
.tree-item>a{display:flex;gap:8px;align-items:baseline;text-decoration:none;color:inherit;
padding:5px 7px;border-radius:7px}
.tree-item>a:hover{background:var(--accent-soft)}
.tree-item.active>a{background:var(--accent-soft)}
.tree-item.cursor>a{box-shadow:inset 3px 0 0 var(--accent)}
.kind{flex:none;font-size:10px;color:var(--muted);border:1px solid var(--line);
border-radius:999px;padding:1px 6px}
.title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.preview{color:var(--muted);font-size:12px;padding:0 8px 4px 8px;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}
.session-info{margin:3px 8px 6px;padding:6px 8px;border-left:3px solid var(--accent);
background:var(--accent-soft);border-radius:4px}
.si-title{font-weight:600}
.si-desc{color:var(--muted);font-size:12px;white-space:pre-wrap}
.content{flex:1;min-width:0;padding:28px clamp(16px,4vw,56px) 64px}
.content>h1{font-size:22px;margin:0 0 6px}
.goal{color:var(--muted);margin:0 0 24px;white-space:pre-wrap}
.message{background:var(--panel);border:1px solid var(--line);border-radius:12px;
padding:14px 16px;margin:0 0 14px;scroll-margin-top:20px}
.message.flash{animation:flash 1.2s ease}
@keyframes flash{0%{box-shadow:0 0 0 3px var(--accent)}100%{box-shadow:0 0 0 0 transparent}}
.message header{display:flex;justify-content:space-between;gap:12px;margin-bottom:8px}
.role{font-weight:600}
.role-user{box-shadow:inset 3px 0 0 #16a34a}
.role-assistant{box-shadow:inset 3px 0 0 var(--accent)}
.role-system,.role-tool_result{box-shadow:inset 3px 0 0 #d97706}
.message time{color:var(--muted);font-size:12px}
.body{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;font-family:inherit}
.empty{color:var(--muted)}
@media (max-width:800px){.layout{display:block}.sidebar{width:auto;height:auto;position:static;
border-right:0;border-bottom:1px solid var(--line)}}
"""

_HTML_SCRIPT = """
(function(){
  document.querySelectorAll('a[data-target]').forEach(function(link){
    link.addEventListener('click', function(event){
      var target = document.getElementById(link.getAttribute('data-target'));
      if (!target) { return; }
      event.preventDefault();
      target.scrollIntoView({behavior:'smooth', block:'start'});
      target.classList.add('flash');
      setTimeout(function(){ target.classList.remove('flash'); }, 1200);
    });
  });
})();
"""


_HTML_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_HTML_SCRIPT.encode("utf-8")).digest()).decode(
    "ascii"
)
HTML_EXPORT_CSP = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    f"script-src 'sha256-{_HTML_SCRIPT_HASH}'; "
    "img-src data:; base-uri 'none'; form-action 'none'"
)


def _render_conversation_html(
    conversation: Conversation,
    items: list[Any],
    store: Any,
) -> str:
    """把会话渲染成自包含 HTML：左侧树导航，右侧活跃分支正文。

    - 所有消息正文、标题、label、session_info 均经 :func:`_html_escape` 转义；
    - 脚本策略采用固定 SHA-256 哈希，不使用 unsafe-inline；
    - 会话树（含 label 与活跃分支/游标）来自现有 JSONL，缺失时给出占位提示。
    """
    nav_nodes = _build_export_nodes(store)
    parent_map = {node["id"]: node["parent_id"] for node in nav_nodes}
    nav_html = _render_nav_tree(nav_nodes)
    while len(nav_html.encode("utf-8")) > _MAX_HTML_NAV_BYTES and len(nav_nodes) > 1:
        keep = max(1, (len(nav_nodes) * 3) // 4)
        nav_nodes = nav_nodes[-keep:]
        kept_nav_ids = {node["id"] for node in nav_nodes}
        for node in nav_nodes:
            cursor_pid = node["parent_id"]
            seen_pids: set[str] = set()
            while cursor_pid and cursor_pid not in kept_nav_ids and cursor_pid not in seen_pids:
                seen_pids.add(cursor_pid)
                cursor_pid = parent_map.get(cursor_pid)
            node["parent_id"] = cursor_pid if cursor_pid in kept_nav_ids else None
        nav_html = _render_nav_tree(nav_nodes)
    nav_bytes = len(nav_html.encode("utf-8"))
    truncated_notice = ""
    if len(items) > _MAX_EXPORT_ITEMS:
        items = items[-_MAX_EXPORT_ITEMS:]
        truncated_notice = '<p class="empty">消息过多，仅导出最近部分活跃分支记录。</p>'
    body_parts: list[str] = []
    total_bytes = nav_bytes
    for item in items:
        rendered = _render_message_article(item)
        total_bytes += len(rendered.encode("utf-8"))
        if total_bytes > _MAX_HTML_EXPORT_BYTES:
            truncated_notice = '<p class="empty">导出体积达到上限，后续消息已截断。</p>'
            break
        body_parts.append(rendered)
    body_html = "".join(body_parts)
    if not body_html:
        body_html = '<p class="empty">该会话暂无消息。</p>'
    if truncated_notice:
        body_html = truncated_notice + body_html
    exported_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    goal_html = (
        f'<p class="goal">{_html_escape(conversation.goal)}</p>' if conversation.goal else ""
    )
    active_count = sum(1 for node in nav_nodes if node["active"])
    csp = HTML_EXPORT_CSP
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="referrer" content="no-referrer">
<title>{_html_escape(conversation.title)}</title>
<style>{_HTML_STYLE}</style>
</head>
<body>
<div class="layout">
<aside class="sidebar">
<h1>{_html_escape(conversation.title)}</h1>
<div class="meta">{len(body_parts)} 条消息 · {len(nav_nodes)} 个树节点 · 活跃分支 {active_count} 个 · 导出于 {_html_escape(exported_at)}</div>
<nav class="tree">{nav_html}</nav>
</aside>
<main class="content">
<h1>{_html_escape(conversation.title)}</h1>
{goal_html}
{body_html}
</main>
</div>
<script>{_HTML_SCRIPT}</script>
</body>
</html>
"""


async def _projected_export_items(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    store: Any,
) -> list[Any]:
    """按当前活跃分支投影导出条目（含历史前缀与 branch_summary）；无树文件时回退全表。"""
    db_messages = await _messages(db, conversation_id)
    if store is None:
        return db_messages
    from app.services.chat.persist import _branch_display_items, _prepend_legacy_prefix

    raw_items = _branch_display_items(store, conversation_id)
    raw_items = await _prepend_legacy_prefix(db, conversation_id, raw_items)
    if not raw_items:
        return db_messages
    by_id = {msg.id: msg for msg in db_messages}
    projected: list[Any] = []
    for kind, value in raw_items:
        if kind == "db":
            msg = by_id.get(value)
            if msg is not None:
                projected.append(msg)
        elif kind == "summary":
            projected.append(
                {
                    "kind": "summary",
                    "entry_id": value.id,
                    "role": "assistant",
                    "content": str(value.payload.get("summary") or "").strip(),
                    "created_at": datetime.fromtimestamp(
                        value.created_at, tz=timezone.utc
                    ).isoformat(),
                }
            )
    return projected


async def export_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    fmt: str = "md",
) -> tuple[str, str]:
    """导出当前活跃分支对话（含 branch_summary），返回 (内容, 媒体类型)。"""
    conversation = await _conversation(db, workspace_id, conversation_id)
    workspace = await db.get(Workspace, workspace_id)
    store = _load_export_store(conversation.id, workspace)
    items = await _projected_export_items(db, conversation_id, store)

    if fmt == "html":
        return _render_conversation_html(conversation, items, store), "text/html"

    if fmt == "json":
        payload = {
            "id": str(conversation.id),
            "title": conversation.title,
            "goal": conversation.goal,
            "summary": conversation.summary,
            "summary_count": conversation.summary_count,
            "created_at": conversation.created_at.isoformat(),
            "messages": [
                (
                    {
                        "role": item["role"],
                        "content": item["content"],
                        "created_at": item["created_at"],
                        "citations": None,
                    }
                    if isinstance(item, dict)
                    else {
                        "role": item.role,
                        "content": item.content,
                        "created_at": item.created_at.isoformat(),
                        "citations": item.citations,
                    }
                )
                for item in items
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json"

    lines = [f"# {conversation.title}", ""]
    if conversation.goal:
        lines += [f"> 目标：{conversation.goal}", ""]
    for item in items:
        if isinstance(item, dict):
            lines += ["## 分支摘要", "", item["content"], ""]
        else:
            who = {"user": "你", "assistant": "CodeHive", "system": "系统"}.get(
                item.role, item.role
            )
            lines += [f"## {who}", "", item.content, ""]
    return "\n".join(lines), "text/markdown"


async def set_conversation_goal(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    goal: str,
) -> Conversation:
    conversation = await _conversation(db, workspace_id, conversation_id)
    conversation.goal = goal.strip()[:2000]
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def record_feedback(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    *,
    message: str,
    rating: str = "",
) -> Path:
    """把反馈追加到工作区的 .codehive/feedback.jsonl（无需建表）。"""
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise AppError(404, "workspace_not_found", "Workspace not found")

    directory = Path(workspace.root_path) / ".codehive"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "feedback.jsonl"
    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "conversation_id": str(conversation_id) if conversation_id else None,
        "rating": rating,
        "message": message.strip()[:4000],
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path

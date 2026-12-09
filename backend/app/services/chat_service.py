"""向后兼容门面：聊天服务导出接口。"""

from __future__ import annotations

from app.ai.gateway import LLMGateway

from .chat.answer import answer_question
from .chat.extras import (
    compact_conversation,
    export_conversation,
    record_feedback,
    set_conversation_goal,
)
from .chat.fork import fork_conversation
from .chat.persist import (
    _conversation_for,
    _conversation_for_workspace,
    _conversation_out,
    _run_changed_files,
    _safe_run_path,
    _save_assistant,
    conversation_context,
    delete_conversation,
    follow_up,
    interject,
    list_conversations,
    list_messages,
    purge_archived_conversations,
    rename_conversation,
    set_conversation_archived,
    trim_history,
    update_conversation_model,
)
from .chat.prepare import (
    COMPACT_BATCH,
    COMPACT_TRIGGER,
    SKILL_BODY_CHARS,
    SYSTEM_PROMPT,
    _collect_changed_files,
    _edited_user_message,
    _fallback_answer,
    _last_user_message,
    _load_history,
    _merge_citations,
    _remove_messages_after,
    _snapshot_worktree,
    prepare_chat,
)
from .chat.stream import stream_answer
from .chat.trace import conversation_trace
from .chat.tree import conversation_tree, switch_conversation_branch
from .chat.tools import (
    CORE_TOOL_NAMES,
    _approval_required,
    _chat_tool_set,
    _needs_command_approval,
    _tool_is_read_only,
    default_chat_registry,
)
from .chat.types import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    PreparedChat,
    _changed_file_paths,
    _changed_files_out,
)

__all__ = [
    "COMPACT_BATCH",
    "COMPACT_TRIGGER",
    "CORE_TOOL_NAMES",
    "HISTORY_ITEM_CHARS",
    "HISTORY_MESSAGES",
    "HISTORY_TOTAL_CHARS",
    "LLMGateway",
    "PreparedChat",
    "SKILL_BODY_CHARS",
    "SYSTEM_PROMPT",
    "_approval_required",
    "_changed_file_paths",
    "_changed_files_out",
    "_chat_tool_set",
    "_collect_changed_files",
    "_conversation_for",
    "_conversation_for_workspace",
    "_conversation_out",
    "_edited_user_message",
    "_fallback_answer",
    "_last_user_message",
    "_load_history",
    "_merge_citations",
    "_needs_command_approval",
    "_remove_messages_after",
    "_run_changed_files",
    "_safe_run_path",
    "_save_assistant",
    "_snapshot_worktree",
    "_tool_is_read_only",
    "answer_question",
    "compact_conversation",
    "conversation_context",
    "conversation_trace",
    "conversation_tree",
    "default_chat_registry",
    "delete_conversation",
    "export_conversation",
    "follow_up",
    "fork_conversation",
    "interject",
    "list_conversations",
    "list_messages",
    "prepare_chat",
    "purge_archived_conversations",
    "record_feedback",
    "rename_conversation",
    "set_conversation_archived",
    "set_conversation_goal",
    "stream_answer",
    "switch_conversation_branch",
    "trim_history",
    "update_conversation_model",
]

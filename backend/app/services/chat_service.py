"""向后兼容门面：聊天服务实现已拆分到 ``app.services.chat`` 包。

本文件原为 1888 行的单体服务，按职责纯移动拆分为
types / prepare / stream / tools / persist / answer 六个子模块
（评审意见 CR-01/F3）。这里 re-export 原模块的全部公开与内部名字，
保持既有导入路径 ``from app.services.chat_service import ...`` 与
``app.services.chat_service.X`` 的行为不变；测试打桩请指向函数
真正所在的子模块（如 ``app.services.chat.stream.LLMGateway``）。
"""

from __future__ import annotations

from app.agents.gateway import LLMGateway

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
    interject,
    list_conversations,
    list_messages,
    purge_archived_conversations,
    rename_conversation,
    set_conversation_archived,
    trim_history,
)
from .chat.prepare import (
    COMPACT_BATCH,
    COMPACT_TRIGGER,
    SYSTEM_PROMPT,
    SKILL_BODY_CHARS,
    _attach_hook_notes,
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
from .chat.stream import (
    SKILL_COMMAND_OUTPUT_CHARS,
    _command_block,
    _expand_commands_offline,
    _expand_commands_stream,
    _fill_skill_command,
    _needs_command_approval,
    _persist_partial_answer,
    _stream_answer,
    stream_answer,
)
from .chat.tools import (
    ALWAYS_AVAILABLE_TOOLS,
    TOOL_ALIASES,
    _READ_ONLY_TOOL_PREFIXES,
    _allowed_tool_names,
    _approval_required,
    _apply_interjections,
    _chat_tool_set,
    _execute_tool,
    _interjection_step,
    _run_fork_skill,
    _run_subagent,
    _run_tool_loop,
    _tool_is_read_only,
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
    "ALWAYS_AVAILABLE_TOOLS",
    "COMPACT_BATCH",
    "COMPACT_TRIGGER",
    "HISTORY_ITEM_CHARS",
    "HISTORY_MESSAGES",
    "HISTORY_TOTAL_CHARS",
    "LLMGateway",
    "PreparedChat",
    "SKILL_BODY_CHARS",
    "SKILL_COMMAND_OUTPUT_CHARS",
    "SYSTEM_PROMPT",
    "TOOL_ALIASES",
    "_READ_ONLY_TOOL_PREFIXES",
    "_allowed_tool_names",
    "_approval_required",
    "_apply_interjections",
    "_attach_hook_notes",
    "_chat_tool_set",
    "_changed_file_paths",
    "_changed_files_out",
    "_collect_changed_files",
    "_command_block",
    "_conversation_for",
    "_conversation_for_workspace",
    "_conversation_out",
    "_edited_user_message",
    "_execute_tool",
    "_expand_commands_offline",
    "_expand_commands_stream",
    "_fallback_answer",
    "_fill_skill_command",
    "_interjection_step",
    "_last_user_message",
    "_load_history",
    "_merge_citations",
    "_needs_command_approval",
    "_persist_partial_answer",
    "_remove_messages_after",
    "_run_changed_files",
    "_run_fork_skill",
    "_run_subagent",
    "_run_tool_loop",
    "_safe_run_path",
    "_save_assistant",
    "_snapshot_worktree",
    "_stream_answer",
    "_tool_is_read_only",
    "answer_question",
    "conversation_context",
    "delete_conversation",
    "interject",
    "list_conversations",
    "list_messages",
    "prepare_chat",
    "purge_archived_conversations",
    "rename_conversation",
    "set_conversation_archived",
    "fork_conversation",
    "compact_conversation",
    "export_conversation",
    "set_conversation_goal",
    "record_feedback",
    "stream_answer",
    "trim_history",
]

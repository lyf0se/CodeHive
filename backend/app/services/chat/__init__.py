"""Chat 领域服务包（由 chat_service.py 拆分，纯移动重构，CR-01/F3）。"""

from .answer import answer_question
from .persist import (
    conversation_context,
    delete_conversation,
    interject,
    list_conversations,
    list_messages,
    purge_archived_conversations,
    rename_conversation,
    set_conversation_archived,
    trim_history,
    update_conversation_model,
)
from .prepare import prepare_chat
from .stream import stream_answer
from .trace import conversation_trace
from .tree import conversation_tree, switch_conversation_branch
from .types import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    PreparedChat,
)

__all__ = [
    "HISTORY_ITEM_CHARS",
    "HISTORY_MESSAGES",
    "HISTORY_TOTAL_CHARS",
    "PreparedChat",
    "answer_question",
    "conversation_context",
    "conversation_trace",
    "conversation_tree",
    "delete_conversation",
    "interject",
    "list_conversations",
    "list_messages",
    "prepare_chat",
    "purge_archived_conversations",
    "rename_conversation",
    "set_conversation_archived",
    "stream_answer",
    "switch_conversation_branch",
    "trim_history",
    "update_conversation_model",
]

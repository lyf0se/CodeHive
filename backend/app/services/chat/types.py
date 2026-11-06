"""PreparedChat 数据类与跨子模块共享的类型级辅助。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：本模块不依赖包内其他子模块。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.harness.contracts import EvidencePack
from app.kb.retrieval import RetrievedChunk
from app.schemas.chat import ChangedFileOut, Citation
from app.services import git_service
from app.skills.registry import Skill

# 多轮上下文：只带最近几轮，避免把整个会话塞进 prompt。


HISTORY_MESSAGES = 6


# 多轮上下文：只带最近几轮，避免把整个会话塞进 prompt。


HISTORY_TOTAL_CHARS = 4000


HISTORY_ITEM_CHARS = 1200


@dataclass(slots=True)
class PreparedChat:
    """Everything retrieval needs to produce before an answer can start."""

    conversation_id: uuid.UUID
    index_job_id: uuid.UUID
    citations: list[Citation]
    hits: list[RetrievedChunk]
    messages: list[dict[str, Any]]
    injection_warnings: list[str]
    skill: str | None = None
    root: str = ""
    workspace_id: uuid.UUID | None = None
    user_message_id: uuid.UUID | None = None
    memory_ids: list[uuid.UUID] = field(default_factory=list)
    # 技能展开：命令按标记占位，流式时逐条执行（危险命令要用户确认）。
    skill_body: str = ""
    skill_commands: list[str] = field(default_factory=list)
    skill_message_index: int | None = None
    allowed_tools: list[str] = field(default_factory=list)
    fork_skill: Skill | None = None
    question: str = ""
    compacted: bool = False
    # `/memory` 这类命令直接返回结果，不经过 LLM。
    direct_answer: str = ""
    # 工具循环里模型已经写好的最终回答；有值时不再重复请求一次流式接口。
    tool_answer: str = ""
    # 本次请求的上下文用量估算（按类别），随回答落库。
    context_stats: dict[str, int] = field(default_factory=dict)
    # 提问时刻的工作区快照；回答结束后据此计算本轮 changed_files。
    changes_before: git_service.WorktreeSnapshot | None = None
    # 本次请求的访问权限，决定 MCP 工具与危险技能命令是否弹窗。
    approval_mode: str = "ask"
    plan_mode: bool = False
    changed_files: list[dict[str, str]] = field(default_factory=list)
    # 第 2 刀：EvidencePack 接入检索链路；默认 None，旧调用点零改动。
    evidence_pack: EvidencePack | None = None


def _changed_file_paths(files: list[dict[str, str]]) -> list[str]:
    return [item["path"] for item in files if item.get("path")]


def _changed_files_out(values: Any) -> list[ChangedFileOut]:
    result: list[ChangedFileOut] = []
    for item in values or []:
        if isinstance(item, str) and item.strip():
            result.append(ChangedFileOut(path=item.strip()))
        elif isinstance(item, dict) and str(item.get("path") or "").strip():
            result.append(
                ChangedFileOut(
                    path=str(item["path"]).strip(),
                    status=str(item.get("status") or "M"),
                    old_path=str(item.get("old_path") or ""),
                )
            )
    return result

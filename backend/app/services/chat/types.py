"""PreparedChat 数据类与跨子模块共享的类型级辅助。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：本模块不依赖包内其他子模块。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from app.kb.retrieval import RetrievedChunk
from app.schemas.chat import ChangedFileOut, Citation
from app.services import git_service
from app.skills.registry import Skill

# 多轮上下文：扩大历史窗口容量以支撑 Coding Agent 多步连续上下文。
HISTORY_MESSAGES = 12
HISTORY_TOTAL_CHARS = 16000
HISTORY_ITEM_CHARS = 3000


@dataclass(slots=True)
class PreparedChat:
    """Everything retrieval needs to produce before an answer can start."""

    conversation_id: uuid.UUID
    index_job_id: uuid.UUID | None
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
    changed_files: list[dict[str, Any]] = field(default_factory=list)
    # 第 2 刀：EvidencePack 接入检索链路；默认 None，旧调用点零改动。
    evidence_pack: Any | None = None
    # Phase 3：本轮增量写前检查点 ID（首写工具放行时懒创建，整轮可回滚）。
    turn_checkpoint_id: str = ""
    # Phase 3：Plan 转执行模式时预先提炼的 Todo 列表，在进入工具循环前发出。
    initial_todos: list[dict[str, str]] = field(default_factory=list)
    # Phase 4：保存主工作区原始根目录，用于在 Worktree 运行时核验 .codehive/TRUSTED 信任标记。
    workspace_root: str = ""
    # Phase 4：是否对本次对话强制要求 Docker 强隔离执行命令。
    require_isolation: bool = False
    # 终端命令工具（pwsh）默认使用的终端 Shell。
    terminal_shell: str = "powershell"
    # 思考强度覆盖：off | minimal | low | medium | high | xhigh | max（None 表示沿用激活模型档案默认）。
    thinking_level: str | None = None
    # 会话级模型绑定：允许单个会话独立选择套餐/供应商/模型。
    model_profile_id: str = ""
    model_provider: str = ""
    model_id: str = ""
    # 会话树状态标识：编辑或重新生成时用于触发 Append-Only 无损分支。
    is_edit_or_regenerate: bool = False
    has_session_tree_history: bool = False
    # 新建会话首轮由 LLM 异步提炼简洁标题，并用 initial_title 做 CAS 防覆盖校验
    is_new_conversation: bool = False
    initial_title: str = ""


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
                    additions=int(item.get("additions") or 0),
                    deletions=int(item.get("deletions") or 0),
                )
            )
    return result

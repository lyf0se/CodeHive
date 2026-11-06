"""非流式回答路径（CR-02：复用工具循环）。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：types / prepare / stream / tools / persist。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import memory_extract
from app.agents import memory as memory_store
from app.agents import memory_store as archival_memory
from app.agents.gateway import LLMGateway
from app.agents.text_utils import sanitize_model_text
from app.core.config import settings
from app.harness.knowledge import verify_answer_refs
from app.kb.citations import normalize_citations, verify_references
from app.models.workspace import Workspace
from app.schemas.chat import ChatRequest, ChatResponse

from .ledger_hook import record_turn_safely
from .persist import _save_assistant
from .prepare import (
    _collect_changed_files,
    _fallback_answer,
    _merge_citations,
    prepare_chat,
)
from .stream import _expand_commands_offline
from .tools import _chat_tool_set, _run_tool_loop
from .types import _changed_file_paths, _changed_files_out

logger = logging.getLogger(__name__)

async def answer_question(
    db: AsyncSession, workspace: Workspace, payload: ChatRequest
) -> ChatResponse:
    prepared = await prepare_chat(db, workspace, payload)
    await _expand_commands_offline(prepared)

    gateway = LLMGateway()
    content = prepared.direct_answer
    # CR-02：非流式路径复用工具循环——同一个问题不再因接口不同而质量不同。
    # 仅在 approval_mode="full" 时启用：非流式没有交互审批通道，ask/auto
    # 模式走工具循环会在 interactions.wait 上永久挂起。
    steps: list[dict[str, Any]] = []
    extra_citations: list[dict[str, Any]] = []
    if not content and gateway.configured and prepared.messages:
        tools, mapping = await _chat_tool_set(
            Path(prepared.root),
            prepared.allowed_tools,
            plan_mode=prepared.plan_mode,
        )
        if tools and prepared.approval_mode == "full":
            async for _event, step_payload in _run_tool_loop(
                gateway,
                prepared.messages,
                tools,
                mapping,
                prepared,
                extra_citations,
            ):
                if _event == "step":
                    steps.append(step_payload)
            content = prepared.tool_answer
        if not content:
            try:
                result = await gateway.complete(prepared.messages, role="chat")
                content = result.content
                # CR-09：非流式路径也把 usage 记进 context_stats。
                stats = prepared.context_stats
                stats["tokens_in"] = stats.get("tokens_in", 0) + result.tokens_in
                stats["tokens_out"] = stats.get("tokens_out", 0) + result.tokens_out
            except Exception:
                content = ""
    if not content:
        content = _fallback_answer(prepared.hits)
    content = sanitize_model_text(content)
    content, _rewritten = await normalize_citations(
        db, prepared.index_job_id, content, Path(prepared.root)
    )

    check = await verify_references(
        db, prepared.index_job_id, content, Path(prepared.root)
    )
    # 第 2 刀（R2）：verify_references 之后追加并存旁路计算 verify_answer_refs。
    # 结果只记 debug 日志，不写回 ChatResponse；unverified_refs 的值与语义、
    # 以及 citations / content 等既有字段全部保持原样（不改 wire 形状）。
    if prepared.evidence_pack is not None:
        # debug-only 旁路校验：任何异常都不得影响 /chat 主链路。
        try:
            verified_refs, unverified_refs = verify_answer_refs(
                content, prepared.evidence_pack
            )
            logger.debug(
                "evidence pack refs: verified=%d unverified=%d",
                len(verified_refs),
                len(unverified_refs),
            )
        except Exception:  # noqa: BLE001 - debug-only side check must never break /chat
            logger.debug("evidence pack ref check failed", exc_info=True)
    changed_files = await _collect_changed_files(prepared)
    assistant_message = await _save_assistant(
        db,
        prepared.conversation_id,
        content,
        _merge_citations(prepared.citations, extra_citations),
        prepared.context_stats,
        steps=steps,
        changed_files=changed_files,
    )
    # H2：把本轮问答写成 2 条 session 事件并刷新 chat 投影。
    # 返回值只用于调试；任何失败都在 record_turn_safely 内部消化，不影响 /chat。
    recorded = await record_turn_safely(
        db,
        conversation_id=prepared.conversation_id,
        workspace_id=prepared.workspace_id,
        question=prepared.question,
        answer=content,
        answer_message_id=assistant_message.id,
        snapshot_id=str(prepared.index_job_id) if prepared.index_job_id else None,
    )
    logger.debug("chat ledger turn recorded=%s", recorded)
    memory_store.schedule_consolidation(Path(prepared.root))
    if prepared.memory_ids:
        try:
            await archival_memory.mark_used(db, prepared.memory_ids)
            await db.commit()
        except Exception:
            logger.warning("could not mark memories used", exc_info=True)
    if (
        settings.memory_v2_enabled
        and not prepared.direct_answer
        and prepared.workspace_id is not None
        and prepared.user_message_id is not None
        and memory_extract.should_extract(
            user_message=prepared.question,
            assistant_message=content,
            steps=[],
            changed_files=_changed_file_paths(changed_files),
        )
    ):
        try:
            await memory_extract.schedule_turn_extraction(
                workspace_id=prepared.workspace_id,
                conversation_id=prepared.conversation_id,
                user_message_id=prepared.user_message_id,
                assistant_message_id=assistant_message.id,
                root=prepared.root,
            )
        except Exception:
            logger.warning("could not schedule memory extraction", exc_info=True)

    return ChatResponse(
        conversation_id=prepared.conversation_id,
        message_id=assistant_message.id,
        content=content,
        citations=prepared.citations,
        unverified_refs=check.unverified,
        injection_warnings=prepared.injection_warnings,
        skill=prepared.skill,
        changed_files=_changed_files_out(changed_files),
    )

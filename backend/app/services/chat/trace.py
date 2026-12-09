"""会话运行轨迹投影服务：从 JSONL 会话树与数据库消息组装 DSH 风格轨迹。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.session.tree import SessionEntry, deserialize_message
from app.models.chat import Message
from app.models.workspace import Workspace
from app.schemas.chat import (
    ConversationTraceOut,
    TraceAttachmentOut,
    TraceEntryOut,
    TraceToolSchemaOut,
    TraceUsageOut,
)
from app.services.chat.attachments import extract_attachments_from_steps
from app.services.chat.persist import (
    _conversation_for_workspace,
    clip_preview,
    _db_message_links,
    _entry_db_message_id,
    _load_session_store,
)
from app.services.chat.tools import _DEFAULT_REGISTRY

# 单条轨迹输出文本最大保留字节（防止大日志文件把单次接口响应撑爆）
_MAX_OUTPUT_CHARS = 65_536
_PREVIEW_MAX_CHARS = 240


def _clip_line(text: Any, limit: int = _PREVIEW_MAX_CHARS) -> str:
    """将任意文本压缩成单行预览，超长附带省略号。"""
    return clip_preview(text, limit)


def _clip_detail(text: str | None, limit: int = _MAX_OUTPUT_CHARS) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n…（输出过长，已截断显示前 {limit} 字符）"


def _compact_json_preview(value: Any, limit: int = _PREVIEW_MAX_CHARS) -> str:
    if value is None or value == "" or value == {}:
        return ""
    if isinstance(value, str):
        return _clip_line(value, limit)
    try:
        serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        serialized = str(value)
    return _clip_line(serialized, limit)


def _format_tool_output_preview(raw_output: Any, summary: str = "") -> str:
    """提取工具输出的单行预览文本。"""
    text = str(raw_output or "").strip()
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                for key in ("error", "blocked_reason", "summary", "content", "stdout", "message"):
                    val = parsed.get(key)
                    if isinstance(val, str) and val.strip():
                        return _clip_line(val)
                if "returncode" in parsed:
                    rc = parsed.get("returncode")
                    return f"exit={rc}" if not summary else _clip_line(summary)
        except Exception:
            pass
    if text:
        return _clip_line(text)
    if summary:
        return _clip_line(summary)
    return ""


def _parse_int_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0, int(round(value)))
    return None


def _usage_from_dict(raw: Any, *, cost_usd: float = 0.0) -> TraceUsageOut | None:
    if not isinstance(raw, dict):
        return None
    inp = int(raw.get("input_tokens") or 0)
    out = int(raw.get("output_tokens") or 0)
    cache_read = int(raw.get("cache_read_tokens") or 0)
    cache_write = int(raw.get("cache_write_tokens") or 0)
    reasoning = int(raw.get("reasoning_tokens") or 0)
    if not any((inp, out, cache_read, cache_write, reasoning, cost_usd)):
        return None
    return TraceUsageOut(
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning,
        cost_usd=round(float(cost_usd or 0.0), 6),
    )


def _collect_db_lookups(
    db_rows: list[Message],
) -> tuple[dict[uuid.UUID, Message], dict[str, dict[str, Any]]]:
    """构建 DB 消息与 tool_call_id -> step 字典索引，用于回填历史耗时/用量/附件。"""
    db_msg_by_id: dict[uuid.UUID, Message] = {}
    db_step_by_call_id: dict[str, dict[str, Any]] = {}
    for row in db_rows:
        db_msg_by_id[row.id] = row
        _, clean_steps = extract_attachments_from_steps(row.steps)
        for step in clean_steps:
            if not isinstance(step, dict):
                continue
            call_id = str(step.get("id") or "").strip()
            if call_id:
                db_step_by_call_id[call_id] = step
    return db_msg_by_id, db_step_by_call_id


def _attachments_for_user(
    blocks: list[Any],
    linked_db_msg: Message | None,
) -> list[TraceAttachmentOut]:
    """合并 JSONL ImageBlock 与 DB Message 附件信息，保留图片尺寸与名称。"""
    out: list[TraceAttachmentOut] = []
    seen_ids: set[str] = set()
    if linked_db_msg is not None:
        att_list, _ = extract_attachments_from_steps(linked_db_msg.steps)
        for item in att_list:
            att_id = str(item.get("id") or "").strip()
            if not att_id or att_id in seen_ids:
                continue
            seen_ids.add(att_id)
            size_val = item.get("size_bytes")
            out.append(
                TraceAttachmentOut(
                    id=att_id,
                    name=str(item.get("name") or ""),
                    mime_type=str(item.get("mime_type") or ""),
                    size_bytes=int(size_val) if isinstance(size_val, (int, float)) else None,
                )
            )
    for block in blocks:
        if getattr(block, "kind", None) != "image":
            continue
        att_id = str(getattr(block, "attachment_id", "") or "").strip()
        key = att_id or str(getattr(block, "name", "") or "")
        if key and key in seen_ids:
            continue
        if key:
            seen_ids.add(key)
        out.append(
            TraceAttachmentOut(
                id=att_id,
                name=str(getattr(block, "name", "") or ""),
                mime_type=str(getattr(block, "mime_type", "") or ""),
            )
        )
    return out


def _build_subtool_entries(
    *,
    parent_tool_id: str,
    turn: int | None,
    step: int,
    details: dict[str, Any],
    seen_tool_names: set[str],
    entries: list[TraceEntryOut],
) -> None:
    """展开子代理工具返回的 nested steps 为 subtool 轨迹行。"""
    sub_steps = details.get("steps")
    if not isinstance(sub_steps, list):
        return
    for idx, raw_sub in enumerate(sub_steps, start=1):
        if not isinstance(raw_sub, dict):
            continue
        sub_name = str(raw_sub.get("tool") or raw_sub.get("name") or "").strip()
        if not sub_name or sub_name in {"thinking", "text"}:
            continue
        seen_tool_names.add(sub_name)
        sub_status_raw = str(raw_sub.get("status") or "done").lower()
        sub_is_error = sub_status_raw == "error" or bool(raw_sub.get("is_error"))
        sub_status = (
            "error" if sub_is_error else ("running" if sub_status_raw == "running" else "completed")
        )
        sub_args = raw_sub.get("args")
        sub_output = raw_sub.get("output") or raw_sub.get("summary")
        sub_dur_s = raw_sub.get("duration_s")
        sub_dur_ms = (
            max(0, int(round(float(sub_dur_s) * 1000)))
            if isinstance(sub_dur_s, (int, float))
            else None
        )
        entries.append(
            TraceEntryOut(
                id=f"{parent_tool_id}-sub-{idx}",
                index=0,
                turn=turn,
                step=step,
                kind="subtool",
                status=sub_status,  # type: ignore[arg-type]
                label=sub_name,
                args_preview=_compact_json_preview(sub_args),
                output_preview=_format_tool_output_preview(
                    sub_output, str(raw_sub.get("summary") or "")
                ),
                input_detail=sub_args,
                output_detail=_clip_detail(str(sub_output)) if sub_output is not None else None,
                tool_name=sub_name,
                tool_call_id=str(raw_sub.get("id") or "") or None,
                parent_id=parent_tool_id,
                is_error=sub_is_error,
                duration_ms=sub_dur_ms,
            )
        )


def _project_branch_entries(
    branch: list[SessionEntry],
    *,
    links: dict[str, uuid.UUID],
    db_msg_by_id: dict[uuid.UUID, Message],
    db_step_by_call_id: dict[str, dict[str, Any]],
) -> tuple[list[TraceEntryOut], set[str], str | None, str | None]:
    """将 JSONL 活跃分支投影为按轮次/步骤组织的结构化轨迹行列表。"""
    # 预扫描工具执行结果（tool_call_id -> (ToolResultBlock, SessionEntry)）
    tool_results_by_id: dict[str, tuple[Any, SessionEntry]] = {}
    for entry in branch:
        if entry.kind != "message":
            continue
        raw_msg = entry.payload.get("message")
        if not isinstance(raw_msg, dict):
            continue
        msg = deserialize_message(raw_msg)
        if msg.role != "tool_result":
            continue
        for block in msg.tool_results():
            if block.tool_call_id:
                tool_results_by_id[block.tool_call_id] = (block, entry)

    entries: list[TraceEntryOut] = []
    seen_tool_names: set[str] = set()
    turn = 0
    step = 0
    request_index = 0
    latest_model: str | None = None
    latest_provider: str | None = None

    for entry in branch:
        if entry.kind == "compaction":
            summary = str(entry.payload.get("summary") or "").strip()
            entries.append(
                TraceEntryOut(
                    id=f"compact-{entry.id}",
                    index=0,
                    turn=turn if turn > 0 else None,
                    step=step,
                    kind="compacted",
                    status="completed",
                    label=_clip_line(summary or "上下文已压缩"),
                    output_detail=_clip_detail(summary),
                    started_at_ms=int(entry.created_at * 1000),
                )
            )
            continue

        if entry.kind == "branch_summary":
            summary = str(entry.payload.get("summary") or "").strip()
            entries.append(
                TraceEntryOut(
                    id=f"branch-summary-{entry.id}",
                    index=0,
                    turn=turn if turn > 0 else None,
                    step=step,
                    kind="compacted",
                    status="completed",
                    label=_clip_line(summary or "分支背景摘要"),
                    output_detail=_clip_detail(summary),
                    started_at_ms=int(entry.created_at * 1000),
                )
            )
            continue

        if entry.kind != "message":
            continue

        raw_msg = entry.payload.get("message")
        if not isinstance(raw_msg, dict):
            continue
        msg = deserialize_message(raw_msg)
        entry_ms = int((msg.timestamp or entry.created_at) * 1000)

        if msg.role == "user":
            text = msg.text_content().strip()
            is_context = (
                bool(msg.metadata.get("is_reminder"))
                or msg.custom_type in {"reminder", "context", "system_reminder"}
                or text.startswith("<system-reminder>")
            )
            if is_context:
                entries.append(
                    TraceEntryOut(
                        id=f"ctx-{entry.id}",
                        index=0,
                        turn=turn if turn > 0 else None,
                        step=step,
                        kind="context",
                        status="completed",
                        label=_clip_line(text or msg.custom_type or "系统上下文"),
                        output_detail=_clip_detail(text),
                        started_at_ms=entry_ms,
                    )
                )
                continue

            turn += 1
            step = 0
            linked_id = _entry_db_message_id(entry) or links.get(entry.id)
            linked_db_msg = db_msg_by_id.get(linked_id) if linked_id is not None else None
            attachments = _attachments_for_user(msg.blocks, linked_db_msg)
            first_line = _clip_line(text)
            if attachments:
                prefix = f"图片 ×{len(attachments)}"
                label = f"{prefix} · {first_line}" if first_line else prefix
            else:
                label = first_line or "（空消息）"
            entries.append(
                TraceEntryOut(
                    id=f"user-{entry.id}",
                    index=0,
                    turn=turn,
                    step=0,
                    kind="user",
                    status="completed",
                    label=label,
                    output_detail=_clip_detail(text) if text else None,
                    started_at_ms=entry_ms,
                    attachments=attachments,
                )
            )
            continue

        if msg.role == "custom":
            text = msg.text_content().strip()
            if text:
                entries.append(
                    TraceEntryOut(
                        id=f"custom-{entry.id}",
                        index=0,
                        turn=turn if turn > 0 else None,
                        step=step,
                        kind="context",
                        status="completed",
                        label=_clip_line(text),
                        output_detail=_clip_detail(text),
                        started_at_ms=entry_ms,
                    )
                )
            continue

        if msg.role != "assistant":
            continue

        turn = max(turn, 1)
        step += 1
        request_index += 1
        meta = msg.metadata or {}
        model = str(meta.get("model") or "").strip() or None
        provider = str(meta.get("provider") or "").strip() or None
        if model:
            latest_model = model
        if provider:
            latest_provider = provider

        stop_reason = str(meta.get("stop_reason") or "").strip().lower()
        asst_is_error = stop_reason == "error" or bool(meta.get("error"))
        asst_status = "error" if asst_is_error else "completed"

        started_ms = _parse_int_ms(meta.get("started_at_ms")) or entry_ms
        duration_ms = _parse_int_ms(meta.get("duration_ms"))
        ttft_ms = _parse_int_ms(meta.get("ttft_ms"))
        decoding_ms = _parse_int_ms(meta.get("decoding_ms"))

        linked_id = _entry_db_message_id(entry) or links.get(entry.id)
        linked_db_msg = db_msg_by_id.get(linked_id) if linked_id is not None else None
        usage = _usage_from_dict(
            meta.get("usage"),
            cost_usd=float(linked_db_msg.cost_usd or 0.0) if linked_db_msg is not None else 0.0,
        )
        if (
            usage is None
            and linked_db_msg is not None
            and (linked_db_msg.tokens_in or linked_db_msg.tokens_out)
        ):
            usage = TraceUsageOut(
                input_tokens=int(linked_db_msg.tokens_in or 0),
                output_tokens=int(linked_db_msg.tokens_out or 0),
                cache_read_tokens=int(linked_db_msg.cache_read_tokens or 0),
                cache_write_tokens=int(linked_db_msg.cache_write_tokens or 0),
                cost_usd=round(float(linked_db_msg.cost_usd or 0.0), 6),
            )

        thinking = msg.thinking_content().strip() or None
        text = msg.text_content().strip()
        tool_calls = msg.tool_calls()
        error_text = str(meta.get("error") or "").strip()
        if text:
            label = _clip_line(text)
        elif thinking:
            label = _clip_line(thinking)
        elif error_text:
            label = _clip_line(error_text)
        elif tool_calls:
            label = "（仅工具调用）"
        else:
            label = "（无内容）"

        asst_id = f"asst-{entry.id}"
        entries.append(
            TraceEntryOut(
                id=asst_id,
                index=0,
                turn=turn,
                step=step,
                kind="message",
                status=asst_status,  # type: ignore[arg-type]
                label=label,
                output_detail=_clip_detail(text or error_text) if (text or error_text) else None,
                thinking=thinking,
                is_error=asst_is_error,
                started_at_ms=started_ms,
                duration_ms=duration_ms,
                ttft_ms=ttft_ms,
                decoding_ms=decoding_ms,
                usage=usage,
                model=model,
                provider=provider,
                request_index=request_index,
            )
        )

        for call in tool_calls:
            if call.name:
                seen_tool_names.add(call.name)
            matched = tool_results_by_id.get(call.id)
            db_step = db_step_by_call_id.get(call.id) or {}
            input_payload: Any = call.arguments if call.arguments else (call.raw_arguments or {})
            args_preview = _compact_json_preview(input_payload)
            tool_id = f"tool-{call.id or entry.id}-{len(entries)}"

            if matched is not None:
                res_block, res_entry = matched
                details = res_block.details if isinstance(res_block.details, dict) else {}
                raw_dur_s = details.get("duration_s", db_step.get("duration_s"))
                tool_dur_ms: int | None = None
                if isinstance(raw_dur_s, (int, float)):
                    tool_dur_ms = max(0, int(round(float(raw_dur_s) * 1000)))
                elif res_entry.created_at >= entry.created_at:
                    tool_dur_ms = max(
                        0, int(round((res_entry.created_at - entry.created_at) * 1000))
                    )

                res_started_ms = _parse_int_ms(details.get("started_at_ms"))
                if res_started_ms is None:
                    res_end_ms = _parse_int_ms(details.get("completed_at_ms")) or int(
                        res_entry.created_at * 1000
                    )
                    res_started_ms = max(0, res_end_ms - (tool_dur_ms or 0))

                is_err = bool(res_block.is_error)
                raw_out = res_block.content or ""
                entries.append(
                    TraceEntryOut(
                        id=tool_id,
                        index=0,
                        turn=turn,
                        step=step,
                        kind="tool",
                        status="error" if is_err else "completed",
                        label=call.name,
                        args_preview=args_preview,
                        output_preview=_format_tool_output_preview(
                            raw_out, str(db_step.get("summary") or "")
                        ),
                        input_detail=input_payload,
                        output_detail=_clip_detail(raw_out),
                        tool_name=call.name,
                        tool_call_id=call.id,
                        parent_id=asst_id,
                        is_error=is_err,
                        started_at_ms=res_started_ms,
                        duration_ms=tool_dur_ms,
                    )
                )
                _build_subtool_entries(
                    parent_tool_id=tool_id,
                    turn=turn,
                    step=step,
                    details=details,
                    seen_tool_names=seen_tool_names,
                    entries=entries,
                )
            else:
                db_status_raw = str(db_step.get("status") or "").lower()
                is_err = db_status_raw == "error"
                is_running = db_status_raw == "running"
                db_out = db_step.get("output") or db_step.get("summary")
                db_dur = db_step.get("duration_s")
                tool_dur_ms = (
                    max(0, int(round(float(db_dur) * 1000)))
                    if isinstance(db_dur, (int, float))
                    else None
                )
                entries.append(
                    TraceEntryOut(
                        id=tool_id,
                        index=0,
                        turn=turn,
                        step=step,
                        kind="tool",
                        status="error" if is_err else ("running" if is_running else "completed"),
                        label=call.name,
                        args_preview=args_preview,
                        output_preview=_format_tool_output_preview(
                            db_out, str(db_step.get("summary") or "")
                        ),
                        input_detail=input_payload,
                        output_detail=_clip_detail(str(db_out)) if db_out is not None else None,
                        tool_name=call.name,
                        tool_call_id=call.id,
                        parent_id=asst_id,
                        is_error=is_err,
                        started_at_ms=started_ms,
                        duration_ms=tool_dur_ms,
                    )
                )

    return entries, seen_tool_names, latest_model, latest_provider


def _project_db_fallback_entries(
    db_rows: list[Message],
) -> tuple[list[TraceEntryOut], set[str]]:
    """无 JSONL 会话树文件时，从数据库 Message + steps 构造轨迹回退视图。"""
    entries: list[TraceEntryOut] = []
    seen_tool_names: set[str] = set()
    turn = 0
    request_index = 0

    for row in db_rows:
        created_ms = int(row.created_at.timestamp() * 1000) if row.created_at else None
        if row.role == "user":
            turn += 1
            att_list, _ = extract_attachments_from_steps(row.steps)
            attachments = [
                TraceAttachmentOut(
                    id=str(item.get("id") or ""),
                    name=str(item.get("name") or ""),
                    mime_type=str(item.get("mime_type") or ""),
                    size_bytes=int(item["size_bytes"])
                    if isinstance(item.get("size_bytes"), (int, float))
                    else None,
                )
                for item in att_list
            ]
            first_line = _clip_line(row.content)
            if attachments:
                prefix = f"图片 ×{len(attachments)}"
                label = f"{prefix} · {first_line}" if first_line else prefix
            else:
                label = first_line or "（空消息）"
            entries.append(
                TraceEntryOut(
                    id=f"user-{row.id}",
                    index=0,
                    turn=turn,
                    step=0,
                    kind="user",
                    status="completed",
                    label=label,
                    output_detail=_clip_detail(row.content) if row.content else None,
                    started_at_ms=created_ms,
                    attachments=attachments,
                )
            )
            continue

        turn = max(turn, 1)
        request_index += 1
        _, clean_steps = extract_attachments_from_steps(row.steps)
        thinking_parts = [
            str(s.get("text") or (s.get("args") or {}).get("text") or "")
            for s in clean_steps
            if isinstance(s, dict) and (s.get("kind") == "reasoning" or s.get("tool") == "thinking")
        ]
        thinking = "\n\n".join(part.strip() for part in thinking_parts if part.strip()) or None
        tool_steps = [
            s
            for s in clean_steps
            if isinstance(s, dict)
            and s.get("kind") not in {"reasoning", "text"}
            and s.get("tool") not in {"thinking", "text"}
        ]
        usage = (
            TraceUsageOut(
                input_tokens=int(row.tokens_in or 0),
                output_tokens=int(row.tokens_out or 0),
                cache_read_tokens=int(row.cache_read_tokens or 0),
                cache_write_tokens=int(row.cache_write_tokens or 0),
                cost_usd=round(float(row.cost_usd or 0.0), 6),
            )
            if (row.tokens_in or row.tokens_out or row.cache_read_tokens or row.cache_write_tokens)
            else None
        )
        asst_id = f"asst-{row.id}"
        entries.append(
            TraceEntryOut(
                id=asst_id,
                index=0,
                turn=turn,
                step=1,
                kind="message",
                status="completed",
                label=_clip_line(row.content or thinking or "（仅工具调用）"),
                output_detail=_clip_detail(row.content) if row.content else None,
                thinking=thinking,
                started_at_ms=created_ms,
                usage=usage,
                request_index=request_index,
            )
        )
        for s_idx, step in enumerate(tool_steps, start=1):
            tname = str(step.get("tool") or "").strip() or "tool"
            seen_tool_names.add(tname)
            st_raw = str(step.get("status") or "done").lower()
            is_err = st_raw == "error"
            is_running = st_raw == "running"
            raw_args = step.get("args")
            parsed_args: Any = raw_args
            if isinstance(raw_args, str):
                try:
                    parsed_args = json.loads(raw_args)
                except Exception:
                    parsed_args = raw_args
            raw_out = step.get("output") or step.get("summary")
            dur_val = step.get("duration_s")
            dur_ms = (
                max(0, int(round(float(dur_val) * 1000)))
                if isinstance(dur_val, (int, float))
                else None
            )
            entries.append(
                TraceEntryOut(
                    id=f"tool-{step.get('id') or row.id}-{s_idx}",
                    index=0,
                    turn=turn,
                    step=1,
                    kind="tool",
                    status="error" if is_err else ("running" if is_running else "completed"),
                    label=tname,
                    args_preview=_compact_json_preview(parsed_args),
                    output_preview=_format_tool_output_preview(
                        raw_out, str(step.get("summary") or "")
                    ),
                    input_detail=parsed_args,
                    output_detail=_clip_detail(str(raw_out)) if raw_out is not None else None,
                    tool_name=tname,
                    tool_call_id=str(step.get("id") or "") or None,
                    parent_id=asst_id,
                    is_error=is_err,
                    started_at_ms=created_ms,
                    duration_ms=dur_ms,
                )
            )
    return entries, seen_tool_names


def _collect_tool_schemas(tool_names: set[str]) -> dict[str, TraceToolSchemaOut]:
    """从运行期工具注册表导出轨迹中用到工具的 Schema 描述。"""
    schemas: dict[str, TraceToolSchemaOut] = {}
    for name in sorted(tool_names):
        tool_def = _DEFAULT_REGISTRY.get(name)
        if tool_def is None:
            continue
        schemas[name] = TraceToolSchemaOut(
            name=tool_def.name,
            description=tool_def.description,
            parameters=tool_def.parameters,
        )
    return schemas


async def conversation_trace(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
) -> ConversationTraceOut:
    """读取会话完整运行轨迹（JSONL 活跃分支优先，缺失时退回 DB 消息）。"""
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    workspace = await db.get(Workspace, workspace_id)
    ws_root = workspace.root_path if workspace is not None else None

    db_rows = list(
        (
            await db.execute(
                select(Message)
                .where(Message.conversation_id == conversation.id)
                .order_by(Message.created_at.asc(), Message.id.asc())
            )
        )
        .scalars()
        .all()
    )
    db_msg_by_id, db_step_by_call_id = _collect_db_lookups(db_rows)

    raw_stats = dict(getattr(conversation, "context_stats", None) or {})
    session_model = (
        raw_stats.get("session_model") if isinstance(raw_stats.get("session_model"), dict) else {}
    )
    conv_model = str(session_model.get("model") or "").strip() or None
    conv_provider = str(session_model.get("provider") or "").strip() or None

    store = _load_session_store(conversation.id, ws_root)
    if store is not None and store.tree.get_branch():
        entries, seen_tools, branch_model, branch_provider = _project_branch_entries(
            store.tree.get_branch(),
            links=_db_message_links(store),
            db_msg_by_id=db_msg_by_id,
            db_step_by_call_id=db_step_by_call_id,
        )
        conv_model = branch_model or conv_model
        conv_provider = branch_provider or conv_provider
    else:
        entries, seen_tools = _project_db_fallback_entries(db_rows)

    indexed_entries = [
        entry.model_copy(update={"index": idx}) for idx, entry in enumerate(entries, start=1)
    ]

    return ConversationTraceOut(
        conversation_id=conversation.id,
        model=conv_model,
        provider=conv_provider,
        entries=indexed_entries,
        tool_schemas=_collect_tool_schemas(seen_tools),
    )

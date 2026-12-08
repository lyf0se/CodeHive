"""多级指令链、不可信内容扫描与两级上下文压缩扩展（CompactionExtension）。

设计要点（紧扣 Prompt Cache 与会话树不变式）：
1. ``before_agent_start``：读取 ``AGENT.md`` 多级指令链（受仓库信任门约束），
   追加至静态系统提示末尾而非插入前缀之前，保护 KV 缓存；
2. ``tool_result``：对输出执行密钥脱敏、超长溢出落盘补底与提示词注入扫描；
3. ``context``：仅操作传入的临时副本序列，绝不直接改写会话树原记录，也绝不在
   消息中间插入 ``system`` 角色；仅在 75% 高水位触发压缩（55% 低水位不再每轮
   滑动折叠前缀，保护中段 KV 缓存）。75% 压缩优先按 ``keep_recent_tokens``
   反向扫描切点，超大单 Turn 允许在 assistant / tool_result 边界分裂为
   「前缀摘要 + 保留后缀」，并把结构化 ``file_ops`` 持久化到压缩锚点，
   供后续压缩累积合并。
"""

from __future__ import annotations

import inspect
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.agent.compaction.compaction import (
    DEFAULT_KEEP_RECENT_TOKENS,
    MAX_SUMMARY_CHARS,
    FileOps,
    find_token_cut_index,
    message_tokens,
)
from app.agent.compaction.context_stats import approx_tokens, summarize
from app.agent.compaction.prompt_guard import scan_untrusted
from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolResultPatch,
)
from app.agent.extensions.instructions import render_instructions
from app.agent.tools.base import spill_or_truncate_output
from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.core.security import redact_secrets

_PATH_PREFIX_RE = re.compile(r"^([^\s:\n]+):\d+-\d+")


def _extract_read_path(tool_name: str, args: dict[str, Any], content: str) -> str:
    if tool_name == "read_file" and args.get("path"):
        return str(args["path"])
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict) and parsed.get("path"):
            return str(parsed["path"])
    except json.JSONDecodeError:
        pass
    match = _PATH_PREFIX_RE.match(content or "")
    if match:
        return match.group(1)
    return ""


def _fold_payload(tool_name: str, orig_len: int) -> str:
    return json.dumps(
        {
            "_masked": True,
            "summary": f"Earlier tool output folded ({tool_name or 'tool'}, {orig_len} chars)",
        },
        ensure_ascii=False,
    )


def _mask_dict_messages(
    messages: list[dict[str, Any]],
    *,
    keep_recent_rounds: int,
    min_chars: int,
) -> list[dict[str, Any]]:
    """兼容旧版 ``list[dict]`` 消息格式的原地滑动窗口折叠。"""
    assistant_tool_indices = [
        idx
        for idx, msg in enumerate(messages)
        if msg.get("role") == "assistant" and msg.get("tool_calls")
    ]
    if len(assistant_tool_indices) <= keep_recent_rounds:
        return messages

    cutoff_idx = assistant_tool_indices[-keep_recent_rounds]
    call_names: dict[str, str] = {}
    for msg in messages:
        for tc in msg.get("tool_calls") or []:
            if isinstance(tc, dict) and tc.get("id"):
                call_names[str(tc["id"])] = str(tc.get("name") or "")

    for idx in range(cutoff_idx):
        msg = messages[idx]
        if msg.get("role") != "tool":
            continue
        raw = str(msg.get("content") or "")
        if len(raw) < min_chars:
            continue
        if raw.startswith("{") and '"_masked": true' in raw:
            continue
        tname = call_names.get(str(msg.get("tool_call_id") or ""), "tool")
        msg["content"] = _fold_payload(tname, len(raw))
    return messages


def _mask_agent_messages(
    messages: list[AgentMessage],
    *,
    keep_recent_rounds: int,
    min_chars: int,
) -> list[AgentMessage]:
    """对 ``list[AgentMessage]`` 执行不可变语义微裁剪（绝不修改原对象）。"""
    assistant_tool_indices = [
        idx
        for idx, msg in enumerate(messages)
        if msg.model_visible and msg.role == "assistant" and msg.tool_calls()
    ]
    if len(assistant_tool_indices) <= keep_recent_rounds:
        return list(messages)

    cutoff_idx = assistant_tool_indices[-keep_recent_rounds]

    call_args: dict[str, dict[str, Any]] = {}
    latest_read_idx: dict[str, int] = {}
    latest_error_idx = -1

    for idx, msg in enumerate(messages):
        if msg.role == "assistant":
            for tc in msg.tool_calls():
                call_args[tc.id] = dict(tc.arguments)
        elif msg.role == "tool_result":
            for tr in msg.tool_results():
                if tr.is_error:
                    latest_error_idx = idx
                if tr.tool_name == "read_file":
                    path = _extract_read_path(
                        tr.tool_name, call_args.get(tr.tool_call_id, {}), tr.content
                    )
                    if path:
                        latest_read_idx[path] = idx

    latest_read_pairs = sorted(latest_read_idx.items(), key=lambda kv: kv[1], reverse=True)
    active_read_indices = {idx for _, idx in latest_read_pairs[:2]}

    out: list[AgentMessage] = []
    for idx, msg in enumerate(messages):
        if idx >= cutoff_idx or msg.role != "tool_result":
            out.append(msg)
            continue

        patched_blocks = []
        changed = False
        for block in msg.blocks:
            if not isinstance(block, ToolResultBlock):
                patched_blocks.append(block)
                continue
            raw = block.content or ""
            if len(raw) < min_chars or '"_masked": true' in raw:
                patched_blocks.append(block)
                continue
            # 保留最近一次未解决错误
            if block.is_error and idx == latest_error_idx:
                patched_blocks.append(block)
                continue
            # 仅保留最近活跃的最多 2 个不同文件的最新一次读取，其余更早的读取均折叠
            if block.tool_name == "read_file" and idx in active_read_indices:
                patched_blocks.append(block)
                continue

            changed = True
            patched_blocks.append(
                ToolResultBlock(
                    tool_call_id=block.tool_call_id,
                    tool_name=block.tool_name,
                    content=_fold_payload(block.tool_name, len(raw)),
                    is_error=block.is_error,
                    details=dict(block.details),
                    images=block.images,
                )
            )
        if not changed:
            out.append(msg)
        else:
            out.append(
                AgentMessage(
                    id=msg.id,
                    role=msg.role,
                    blocks=patched_blocks,
                    timestamp=msg.timestamp,
                    custom_type=msg.custom_type,
                    metadata=dict(msg.metadata),
                    model_visible=msg.model_visible,
                )
            )
    return out


def mask_stale_tool_observations(
    messages: list[Any],
    *,
    keep_recent_rounds: int = 2,
    min_chars: int = 800,
) -> list[Any]:
    """高水位语义微裁剪：折叠早于最近 ``keep_recent_rounds`` 轮的陈旧大输出。"""
    if not messages:
        return messages
    if isinstance(messages[0], dict):
        return _mask_dict_messages(
            messages, keep_recent_rounds=keep_recent_rounds, min_chars=min_chars
        )
    return _mask_agent_messages(
        messages, keep_recent_rounds=keep_recent_rounds, min_chars=min_chars
    )


_HANDOFF_PREFIX = "【早期对话工程交接单】"
_REBUILT_HANDOFF_PREFIX = "此前对话历史已被压缩为以下工程交接摘要，请在此基础上继续工作："
_SPLIT_TURN_NOTICE = (
    "（本轮在 assistant / tool_result 边界分裂：以下摘要覆盖较早部分，最近后缀保持原样）\n"
)
_PREV_HANDOFF_CHARS = 2000
_MAX_MERGED_ERRORS = 5
_MAX_SUMMARY_PATH_CHARS = 80
# 前序交接单的第 4 段可能位于 1600 字符之后，必须单独抽取，避免被背景段截断丢弃。
# 同时兼容 "4. 【…】"、"## 4. 【…】"、"4、【…】" 等常见模型输出格式。
_HANDOFF_SECTION4_RE = re.compile(
    r"(?:^|\n)\s*(?:#{1,6}\s*)?4\s*(?:[.、．)）])\s*【[^】]*】(?:：)?\s*(.*?)"
    r"(?=\n\s*(?:#{1,6}\s*)?\d+\s*(?:[.、．)）])\s*【|$)",
    re.DOTALL,
)


def _is_compaction_message(msg: AgentMessage) -> bool:
    """是否为压缩交接单消息（兼容新版 ``compaction`` 与旧版 ``source`` 标记）。"""
    meta = msg.metadata or {}
    return msg.role == "user" and bool(meta.get("compaction") or meta.get("source") == "compaction")


def _is_compressible_message(msg: AgentMessage) -> bool:
    """该消息被摘要压缩后是否能真实缩减模型上下文中的对话内容。

    交接单、运行时提醒（``reminder``/``is_reminder``）与 ``custom`` 内部消息
    不贡献可压缩的对话内容：仅由它们构成的前缀不触发压缩，避免插入内容空洞的
    空转锚点。
    """
    if not msg.model_visible or msg.role == "custom" or _is_compaction_message(msg):
        return False
    meta = msg.metadata or {}
    return not (meta.get("reminder") or meta.get("is_reminder"))


def _has_compressible_messages(messages: Sequence[AgentMessage]) -> bool:
    """待压缩前缀是否包含可真实压缩的可见消息（用于拦截空转压缩）。"""
    return any(_is_compressible_message(msg) for msg in messages)


def _extract_handoff_text(text: str) -> str:
    """剥离压缩交接消息的外层包装，只保留摘要正文。"""
    value = (text or "").strip()
    if value.startswith("<system-reminder>") and value.endswith("</system-reminder>"):
        value = value[len("<system-reminder>") : -len("</system-reminder>")].strip()
    for prefix in (_HANDOFF_PREFIX, _REBUILT_HANDOFF_PREFIX):
        if value.startswith(prefix):
            value = value[len(prefix) :].strip()
    return value


def _extract_handoff_errors(text: str) -> list[str]:
    """从上一份交接单的第 4 段提取排障台账/报错条目。"""
    match = _HANDOFF_SECTION4_RE.search(text or "")
    if match is None:
        return []
    errors: list[str] = []
    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("（"):
            continue
        if line.startswith(("- ", "* ")):
            line = line[2:].strip()
        if line:
            errors.append(line[:200])
    return errors


def _dedupe_errors(errors: Sequence[str]) -> list[str]:
    """按出现顺序去重，保留前序报错优先的稳定顺序。"""
    seen: set[str] = set()
    merged: list[str] = []
    for item in errors:
        text = " ".join(str(item or "").split())
        if not text or text in seen:
            continue
        seen.add(text)
        merged.append(text)
    return merged


def build_deterministic_handoff(
    messages: Sequence[AgentMessage],
    *,
    file_ops: FileOps | None = None,
    split_turn: bool = False,
    previous_summary: str = "",
) -> str:
    """无外网依赖地确定性抽取四段式工程交接单，保证 75% 压缩永远可用。

    ``file_ops`` 传入跨压缩累积后的文件台账；未传时从当前消息现场提取。
    ``split_turn`` 为真时追加分裂说明，提示模型前缀摘要与保留后缀的边界。
    ``previous_summary`` 是会话树上一压缩锚点的摘要；当待压缩消息中没有交接单
    消息时用它兜底，确保连续压缩不会丢失前序目标与报错。
    """
    prev_handoffs: list[str] = []
    prev_errors: list[str] = []
    goals: list[str] = []
    errors: list[str] = []

    for msg in messages:
        if not msg.model_visible:
            # 已被 context_edit 省略的失败尝试不进入交接摘要。
            continue
        if _is_compaction_message(msg):
            # 连续压缩时保留上一份交接单的核心目标、失败方案与报错。
            handoff_text = _extract_handoff_text(msg.text_content())
            if handoff_text:
                # 先从未截断的全文提取第 4 段报错，再做背景截断。
                prev_errors.extend(_extract_handoff_errors(handoff_text))
                prev_handoffs.append(handoff_text[:_PREV_HANDOFF_CHARS])
            continue
        if msg.role == "user" and not (
            msg.metadata.get("reminder") or msg.metadata.get("is_reminder")
        ):
            txt = msg.text_content().strip()
            if txt:
                goals.append(txt[:240])
        elif msg.role == "tool_result":
            for tr in msg.tool_results():
                if tr.is_error:
                    snippet = tr.content.strip().splitlines()[0][:200] if tr.content else "error"
                    errors.append(f"{tr.tool_name}: {snippet}")

    fallback_prev = (previous_summary or "").strip()
    # 会话树锚点保存的是完整摘要，始终补抽一次第 4 段，避免消息内交接单本身已截断。
    if fallback_prev:
        prev_errors.extend(_extract_handoff_errors(fallback_prev))
    if not prev_handoffs and fallback_prev:
        prev_handoffs.append(fallback_prev[:_PREV_HANDOFF_CHARS])

    ops = file_ops if file_ops is not None else FileOps.from_messages(messages)
    read_files, modified_files, deleted_files = ops.final_lists()
    change_lines = [f"- {p[:_MAX_SUMMARY_PATH_CHARS]}" for p in modified_files[:6]]
    if deleted_files:
        change_lines.extend(f"- 已删除 {p[:_MAX_SUMMARY_PATH_CHARS]}" for p in deleted_files[:4])

    # 优先级：本次最近 3 条错误优先，固定保留前序最近 2 条报错，避免旧报错
    # 挤掉本次排障信息；剩余名额再回填更早的前序报错。
    current_errors = _dedupe_errors(errors)
    previous_errors = _dedupe_errors(prev_errors)
    selected_previous = previous_errors[-2:]
    current_slots = max(0, _MAX_MERGED_ERRORS - len(selected_previous))
    merged_errors = _dedupe_errors(
        [
            *(current_errors[-current_slots:] if current_slots else []),
            *selected_previous,
        ]
    )
    if len(merged_errors) < _MAX_MERGED_ERRORS:
        merged_errors = _dedupe_errors([*merged_errors, *previous_errors[:-2]])[:_MAX_MERGED_ERRORS]
    sections: list[str] = []
    if prev_handoffs:
        sections.append("0. 【前序交接背景】：\n" + prev_handoffs[-1])
    sections.extend(
        [
            "1. 【核心目标与约束】：\n"
            + ("\n".join(f"- {g}" for g in goals[:3]) if goals else "- 延续当前会话工程任务"),
            "2. 【已完成变更文件】：\n"
            + ("\n".join(change_lines) if change_lines else "- （暂无落盘修改）"),
            "3. 【已查阅关键文件】：\n"
            + (
                "\n".join(f"- {p[:_MAX_SUMMARY_PATH_CHARS]}" for p in read_files[:8])
                if read_files
                else "- （无）"
            ),
            "4. 【排障台账与最近报错】：\n"
            + (
                "\n".join(f"- {e}" for e in merged_errors)
                if merged_errors
                else "- （暂无未解决错误）"
            ),
        ]
    )
    # split_turn 说明会在拼装后前插，必须提前从预算中扣除，否则末尾第 4 段
    # 排障台账会被最后的硬截断砍掉。
    split_notice = _SPLIT_TURN_NOTICE if split_turn else ""
    available = MAX_SUMMARY_CHARS - len(split_notice)
    text = "\n\n".join(sections)
    if (
        len(text) > available
        and len(sections) > 1
        and sections[0].startswith("0. 【前序交接背景】")
    ):
        # 总长超限时只裁剪第 0 段背景，保证末尾第 4 段排障台账不被截掉。
        overflow = len(text) - available
        prev_body = prev_handoffs[-1]
        keep = max(400, len(prev_body) - overflow)
        sections[0] = "0. 【前序交接背景】：\n" + prev_body[:keep]
        text = "\n\n".join(sections)
    text = split_notice + text
    return text[:MAX_SUMMARY_CHARS]


def _estimate_messages_tokens(system_prompt: str, messages: Sequence[AgentMessage]) -> int:
    return approx_tokens(system_prompt) + sum(message_tokens(msg) for msg in messages)


def _previous_file_ops(ctx: ExtensionContext) -> FileOps:
    """读取上一次压缩累积的文件台账（会话树优先，兼容仅内存 state 的场景）。"""
    ops = FileOps()
    session = ctx.session
    found_in_tree = False
    if session is not None:
        try:
            branch = session.get_branch()
        except Exception:
            branch = []
        for entry in reversed(branch):
            if entry.kind != "compaction":
                continue
            payload_ops = entry.payload.get("file_ops")
            if payload_ops:
                ops.merge(FileOps.from_dict(payload_ops))
                found_in_tree = True
                break
            # 旧版锚点没有 file_ops 字段：继续向前寻找最近一份可继承台账，
            # 避免手动 /compact 写入无台账锚点后历史记录被整体清零。
    if not found_in_tree:
        # 会话树没有可继承台账时才退回内存 state，避免旧 state 覆盖树上的新台账。
        ops.merge(FileOps.from_dict(ctx.state.get("compaction_file_ops")))
    return ops


def _previous_compaction_summary(ctx: ExtensionContext) -> str:
    """读取会话树上一压缩锚点的摘要，用于连续压缩时保留前序交接背景。"""
    session = ctx.session
    if session is None:
        return ""
    try:
        branch = session.get_branch()
    except Exception:
        return ""
    for entry in reversed(branch):
        if entry.kind == "compaction":
            return str(entry.payload.get("summary") or "").strip()
    return ""


def _safe_recent_split_index(messages: Sequence[AgentMessage], keep_recent_rounds: int) -> int:
    """找到保留最近 ``keep_recent_rounds`` 轮的安全切分下标（绝不撕裂 tool_calls/tool_result）。"""
    turn_starts = [
        idx
        for idx, msg in enumerate(messages)
        if msg.role in {"user", "assistant"}
        and not (
            msg.role == "assistant"
            and not msg.tool_calls()
            and idx > 0
            and messages[idx - 1].role == "tool_result"
        )
    ]
    # 统计 assistant(tool_calls) 与 user 作为轮次边界起点
    round_anchors = [
        idx
        for idx, msg in enumerate(messages)
        if msg.model_visible
        and (msg.role == "user" or (msg.role == "assistant" and msg.tool_calls()))
    ]
    if len(round_anchors) <= keep_recent_rounds:
        return 0
    candidate = round_anchors[-keep_recent_rounds]
    # 向后避开孤立的 tool_result，保证切分点之后的第一条消息合法
    while candidate < len(messages) and messages[candidate].role == "tool_result":
        candidate += 1
    if not turn_starts:
        return 0
    return candidate


def _find_safe_compaction_kept_id(branch: Sequence[Any], recent: Sequence[AgentMessage]) -> str:
    """在会话树分支上安全定位压缩保留起点，避免回退到孤立 tool_result。"""
    if not branch:
        return ""
    msg_id_to_entry_id: dict[str, str] = {}
    last_safe_entry_id = ""
    for entry in branch:
        if getattr(entry, "kind", "") != "message":
            continue
        raw_msg = entry.payload.get("message")
        if not isinstance(raw_msg, dict):
            continue
        mid = str(raw_msg.get("id") or "")
        if mid:
            msg_id_to_entry_id[mid] = entry.id
        if raw_msg.get("role") in {"user", "assistant"}:
            last_safe_entry_id = entry.id
    for item in recent:
        if item.role in {"user", "assistant"} and item.id in msg_id_to_entry_id:
            return msg_id_to_entry_id[item.id]
    for item in recent:
        if item.role != "tool_result" and item.id in msg_id_to_entry_id:
            return msg_id_to_entry_id[item.id]
    return last_safe_entry_id or branch[-1].id


def _choose_compaction_split(
    messages: Sequence[AgentMessage],
    *,
    system_prompt: str,
    budget: int,
    high_ratio: float,
    keep_recent_rounds: int,
) -> int:
    """当 token 切点不可用（保留后缀超过半窗等）时，逐步缩小保留轮数兜底。"""
    split_idx = _safe_recent_split_index(messages, keep_recent_rounds=keep_recent_rounds)
    threshold = int(budget * high_ratio)
    if split_idx > 0:
        recent_tokens = _estimate_messages_tokens(system_prompt, messages[split_idx:])
        if recent_tokens < int(threshold * 0.85):
            return split_idx
    for fallback_rounds in (2, 1):
        if keep_recent_rounds <= fallback_rounds and split_idx > 0:
            continue
        smaller_split = _safe_recent_split_index(messages, keep_recent_rounds=fallback_rounds)
        if smaller_split > 0 and (split_idx <= 0 or smaller_split > split_idx):
            split_idx = smaller_split
        if split_idx > 0:
            recent_tokens = _estimate_messages_tokens(system_prompt, messages[split_idx:])
            if recent_tokens < int(threshold * 0.85):
                break
    return split_idx


def _compute_split_index(
    trimmed: Sequence[AgentMessage],
    ctx: ExtensionContext,
    *,
    budget: int,
    high_ratio: float,
    keep_recent_rounds: int,
    keep_recent_tokens: int,
) -> int:
    """按 token 预算优先、轮数上限兜底计算压缩切点。"""
    # 保留预算不得超过窗口一半：既保证压缩后留出足够输出空间，也避免小窗口下
    # ``keep_recent_tokens`` 大于整段上下文而直接放弃压缩。
    effective_keep_tokens = min(max(1, int(keep_recent_tokens)), max(1, int(budget * 0.5)))
    token_cut = find_token_cut_index(trimmed, effective_keep_tokens)
    round_cut = _safe_recent_split_index(trimmed, keep_recent_rounds=keep_recent_rounds)
    split_idx = max(token_cut, round_cut)
    if split_idx <= 0:
        split_idx = _choose_compaction_split(
            trimmed,
            system_prompt=ctx.system_prompt,
            budget=budget,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
        )
    return split_idx


def _record_compaction_state(
    ctx: ExtensionContext,
    *,
    applied: bool,
    tokens_before: int = 0,
    tokens_after: int = 0,
    reason: str = "",
    split_turn: bool = False,
) -> None:
    """记录本次上下文压缩结果，供循环层生成 compaction 事件。"""
    ctx.state["last_compaction"] = {
        "applied": applied,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "reason": reason,
        "split_turn": split_turn,
    }


def compact_messages_if_needed(
    messages: list[AgentMessage],
    ctx: ExtensionContext,
    *,
    low_ratio: float = 0.55,
    high_ratio: float = 0.75,
    keep_recent_rounds: int = 4,
    keep_recent_tokens: int = DEFAULT_KEEP_RECENT_TOKENS,
    force: bool = False,
    llm_summary: str | None = None,
) -> list[AgentMessage]:
    """在 75% 高水位执行语义微裁剪或四段式交接单压缩。

    55% 低水位不再每轮滑动折叠前缀（保护中段 KV 缓存），``low_ratio`` 仅保留
    参数签名兼容。切点选择以 token 预算为主：从最新消息反向累加，保留约
    ``keep_recent_tokens`` 的最近后缀；``keep_recent_rounds`` 作为上限安全约束，
    避免预算过大时保留过多历史导致压缩不推进。若单个 Turn 本身超过预算，切点会
    落在该 Turn 的 assistant / tool_result 边界（前缀摘要 + 保留后缀），不再直接
    放弃压缩。

    ``force=True`` 用于上下文溢出 / length 截断恢复：跳过水位与冷却判断，直接生成
    交接摘要；若没有可用切点则保持原消息并记录 ``applied=False``。
    ``llm_summary`` 由异步路径传入已生成的 LLM 摘要，缺省时使用确定性交接单。
    """
    del low_ratio  # 保留参数签名兼容调用方；55% 低水位不再每轮滑动折叠前缀。
    budget = max(1000, int(ctx.context_window_tokens or 128_000))
    tokens_before = _estimate_messages_tokens(ctx.system_prompt, messages)
    if not force and tokens_before < int(budget * high_ratio):
        _record_compaction_state(
            ctx,
            applied=False,
            tokens_before=tokens_before,
            reason="below_high_watermark",
        )
        return list(messages)

    cooldown_len = int(ctx.state.get("compaction_cooldown_len") or 0)
    if not force and cooldown_len and len(messages) < cooldown_len + 3:
        # 冷却期内仍对本次发送副本做工具观察折叠，避免刚压缩完又立刻重触发。
        ctx.state["masked_observations"] = True
        _record_compaction_state(
            ctx,
            applied=False,
            tokens_before=tokens_before,
            reason="cooldown",
        )
        return mask_stale_tool_observations(list(messages), keep_recent_rounds=2)

    trimmed = mask_stale_tool_observations(list(messages), keep_recent_rounds=2)
    tokens_after_mask = _estimate_messages_tokens(ctx.system_prompt, trimmed)
    if not force and tokens_after_mask < int(budget * high_ratio):
        # 仅当次发给模型的副本做折叠（不置 compacted_this_round），保持主 messages 完整。
        ctx.state["masked_observations"] = True
        ctx.state.pop("compaction_cooldown_len", None)
        _record_compaction_state(
            ctx,
            applied=False,
            tokens_before=tokens_before,
            tokens_after=tokens_after_mask,
            reason="masked_only",
        )
        return trimmed  # type: ignore[return-value]

    split_idx = _compute_split_index(
        trimmed,
        ctx,
        budget=budget,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
        keep_recent_tokens=keep_recent_tokens,
    )
    if split_idx <= 0 or split_idx >= len(trimmed):
        ctx.state["compaction_cooldown_len"] = len(trimmed)
        _record_compaction_state(
            ctx,
            applied=False,
            tokens_before=tokens_before,
            tokens_after=tokens_after_mask,
            reason="no_cut_point",
        )
        return trimmed  # type: ignore[return-value]

    older = trimmed[:split_idx]
    recent = trimmed[split_idx:]
    if not older or not _has_compressible_messages(older):
        # 切点之前只有交接单（或没有可见消息）时压缩零收益：不插入新锚点，
        # 否则会形成 repeated compaction 的空转循环。
        ctx.state["compaction_cooldown_len"] = len(trimmed)
        _record_compaction_state(
            ctx,
            applied=False,
            tokens_before=tokens_before,
            tokens_after=tokens_after_mask,
            reason="no_cut_point",
        )
        return trimmed  # type: ignore[return-value]

    # 切在 assistant 消息上意味着本轮被分裂；其后的 tool_result 与后续步骤原样保留。
    split_turn = recent[0].role == "assistant"
    file_ops = _previous_file_ops(ctx).copy().record_messages(older)
    file_ops_payload = file_ops.to_dict()
    raw_summary = (llm_summary or "").strip()
    if raw_summary:
        # 异步 LLM 摘要同样补充分裂边界说明，与确定性交接单保持一致。
        summary = f"{_SPLIT_TURN_NOTICE}{raw_summary}" if split_turn else raw_summary
    else:
        summary = build_deterministic_handoff(
            older,
            file_ops=file_ops,
            split_turn=split_turn,
            previous_summary=_previous_compaction_summary(ctx),
        )

    branch: Sequence[Any] = []
    if ctx.session is not None:
        try:
            branch = ctx.session.get_branch()
        except Exception:
            branch = []
    first_kept_id = _find_safe_compaction_kept_id(branch, recent)

    persist_compaction = ctx.append_compaction
    if callable(persist_compaction):
        persist_compaction(
            summary=summary,
            first_kept_entry_id=first_kept_id,
            tokens_before=tokens_before,
            file_ops=file_ops_payload,
        )
    elif ctx.session_store is not None:
        ctx.session_store.append_compaction(
            summary=summary,
            first_kept_entry_id=first_kept_id,
            tokens_before=tokens_before,
            file_ops=file_ops_payload,
        )
    elif ctx.session is not None:
        ctx.session.append_compaction(
            summary=summary,
            first_kept_entry_id=first_kept_id,
            tokens_before=tokens_before,
            file_ops=file_ops_payload,
        )

    # 无 session 的场景（如单测直接调用）仍需跨多次压缩合并文件台账。
    ctx.state["compaction_file_ops"] = file_ops_payload
    ctx.state["compacted"] = True
    ctx.state["compacted_this_round"] = True
    handoff_msg = AgentMessage.user(
        f"【早期对话工程交接单】\n{summary}",
        metadata={
            "compaction": True,
            "reminder": True,
            "is_reminder": True,
            "split_turn": split_turn,
        },
    )
    compacted_messages = [handoff_msg, *recent]
    tokens_after = _estimate_messages_tokens(ctx.system_prompt, compacted_messages)
    if tokens_after >= int(budget * high_ratio):
        ctx.state["compaction_cooldown_len"] = len(compacted_messages)
    else:
        ctx.state.pop("compaction_cooldown_len", None)
    _record_compaction_state(
        ctx,
        applied=True,
        tokens_before=tokens_before,
        tokens_after=tokens_after,
        split_turn=split_turn,
    )
    return compacted_messages


async def async_compact_messages_if_needed(
    messages: list[AgentMessage],
    ctx: ExtensionContext,
    *,
    high_ratio: float = 0.75,
    keep_recent_rounds: int = 4,
    keep_recent_tokens: int = DEFAULT_KEEP_RECENT_TOKENS,
    force: bool = False,
) -> list[AgentMessage]:
    """在需要切分历史时优先调用统一 LLM 摘要器，失败或离线测试时自动回退确定性交接单。"""
    budget = max(1000, int(ctx.context_window_tokens or 128_000))
    tokens_before = _estimate_messages_tokens(ctx.system_prompt, messages)
    if not force and tokens_before < int(budget * high_ratio):
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
            keep_recent_tokens=keep_recent_tokens,
        )

    cooldown_len = int(ctx.state.get("compaction_cooldown_len") or 0)
    if not force and cooldown_len and len(messages) < cooldown_len + 3:
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
            keep_recent_tokens=keep_recent_tokens,
        )

    trimmed = mask_stale_tool_observations(list(messages), keep_recent_rounds=2)
    if not force and _estimate_messages_tokens(ctx.system_prompt, trimmed) < int(
        budget * high_ratio
    ):
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
            keep_recent_tokens=keep_recent_tokens,
        )

    split_idx = _compute_split_index(
        trimmed,
        ctx,
        budget=budget,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
        keep_recent_tokens=keep_recent_tokens,
    )
    if split_idx <= 0 or split_idx >= len(trimmed):
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
            keep_recent_tokens=keep_recent_tokens,
            force=force,
        )

    llm_summary: str | None = None
    older = list(messages[:split_idx])
    if not _has_compressible_messages(older):
        # 切点前只有交接单（或无可见消息）：回退同步路径记录 applied=False，
        # 不向 JSONL 追加重复的压缩锚点。
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
            keep_recent_tokens=keep_recent_tokens,
            force=force,
        )
    if len(older) == 1 and _is_compaction_message(older[0]):
        raw_prev = _extract_handoff_text(older[0].text_content())
        if raw_prev:
            llm_summary = raw_prev
    else:
        provider = ctx.state.get("provider")
        # 穿透 CacheWarmingProvider 等缓存包装层，保证正常聊天链路也能调用 LLM 压缩摘要。
        for _ in range(4):
            inner = getattr(provider, "_inner", None)
            if inner is None or inner is provider:
                break
            provider = inner
        try:
            from app.ai.gateway import LLMGateway
            from app.ai.stream import HttpModelProvider

            if isinstance(provider, HttpModelProvider):
                gw = LLMGateway(config=getattr(provider, "config", None))
                if gw.configured:
                    from app.agent.compaction import compaction as compaction_mod

                    # 使用未 mask 的原始消息进行摘要，确保工具输出与报错完整保留。
                    prev_summary = ""
                    if older and _is_compaction_message(older[0]):
                        prev_summary = _extract_handoff_text(older[0].text_content())
                        older = older[1:]
                    if not prev_summary:
                        # 消息内没有交接单时继承会话树上一压缩锚点的摘要，避免丢失前序目标。
                        prev_summary = _previous_compaction_summary(ctx)
                    summarize_kwargs: dict[str, Any] = {}
                    try:
                        params = inspect.signature(compaction_mod.summarize).parameters
                        accepts_kwargs = any(
                            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                        )
                        if "session_id" in params or accepts_kwargs:
                            summarize_kwargs["session_id"] = str(
                                getattr(ctx, "conversation_id", "")
                                or getattr(getattr(ctx, "session", None), "session_id", "")
                                or ""
                            )
                    except (TypeError, ValueError):
                        pass
                    res = await compaction_mod.summarize(
                        gw, prev_summary, older, **summarize_kwargs
                    )
                    if res.text:
                        llm_summary = res.text
        except Exception:
            llm_summary = None

    return compact_messages_if_needed(
        messages,
        ctx,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
        keep_recent_tokens=keep_recent_tokens,
        force=force,
        llm_summary=llm_summary,
    )


class CompactionExtension(Extension):
    """指令链注入、工具输出净化与两级上下文压缩扩展。"""

    name = "compaction"

    def setup(self, api: ExtensionAPI) -> None:
        async def _on_before_agent_start(
            messages: list[AgentMessage], ctx: ExtensionContext
        ) -> list[AgentMessage]:
            if not ctx.state.get("instructions_injected"):
                focus = ctx.state.get("focus_path")
                # Worktree 会话按主仓 trust_root 判定信任，分层指令才会生效。
                extra = render_instructions(
                    ctx.workspace_root, focus=focus, trust_root=ctx.trust_root
                )
                if extra:
                    if ctx.system_prompt:
                        ctx.system_prompt = f"{ctx.system_prompt}\n\n{extra}"
                    else:
                        ctx.system_prompt = extra
                ctx.state["instructions_injected"] = True
            return messages

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> ToolResultPatch | None:
            cleaned = redact_secrets(result.content)
            spill_dir = (
                Path(ctx.workspace_root) / ".codehive" / "cache" / "tool_outputs"
                if ctx.workspace_root is not None
                else None
            )
            final_text, extra = spill_or_truncate_output(
                cleaned, max_chars=32_000, spill_dir=spill_dir
            )
            warnings = scan_untrusted(final_text)
            if warnings:
                bucket = ctx.state.setdefault("injection_warnings", [])
                for item in warnings:
                    if item not in bucket:
                        bucket.append(item)
            if final_text != result.content or extra:
                return ToolResultPatch(content=final_text, details=extra or None)
            return None

        async def _on_context(
            messages: list[AgentMessage], ctx: ExtensionContext
        ) -> list[AgentMessage]:
            # 溢出 / length 恢复会在循环层设置强制压缩标记，只消费一次。
            force = bool(ctx.state.pop("force_compaction", False))
            compacted = await async_compact_messages_if_needed(messages, ctx, force=force)
            history_text = "\n".join(
                m.text_content()
                for m in compacted
                if m.model_visible and m.role in {"user", "assistant"}
            )
            tool_text = "\n".join(
                tr.content
                for m in compacted
                if m.model_visible and m.role == "tool_result"
                for tr in m.tool_results()
            )
            ctx.state["context_stats"] = summarize(
                {
                    "system_prompt": ctx.system_prompt,
                    "history": history_text,
                    "tool_results": tool_text,
                }
            )
            return compacted

        api.on("before_agent_start", _on_before_agent_start, name="instructions_chain")
        api.on("tool_result", _on_tool_result, name="sanitize_and_spill_output")
        api.on("context", _on_context, name="two_stage_compaction")

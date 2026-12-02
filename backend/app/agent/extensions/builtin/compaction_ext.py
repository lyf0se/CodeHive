"""多级指令链、不可信内容扫描与两级上下文压缩扩展（CompactionExtension）。

设计要点（紧扣 Prompt Cache 与会话树不变式）：
1. ``before_agent_start``：读取 ``AGENT.md`` 多级指令链（受仓库信任门约束），
   追加至静态系统提示末尾而非插入前缀之前，保护 KV 缓存；
2. ``tool_result``：对输出执行密钥脱敏、超长溢出落盘补底与提示词注入扫描；
3. ``context``：仅操作传入的临时副本序列，绝不直接改写会话树原记录，也绝不在
   消息中间插入 ``system`` 角色；按 55%（语义微裁剪）与 75%（四段式交接单 +
   写入 ``SessionTree.append_compaction`` 锚点）两级水位自动压缩。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.agent.compaction.compaction import MAX_SUMMARY_CHARS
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
        idx for idx, msg in enumerate(messages) if msg.role == "assistant" and msg.tool_calls()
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
    """55% 低水位语义微裁剪：折叠早于最近 ``keep_recent_rounds`` 轮的陈旧大输出。"""
    if not messages:
        return messages
    if isinstance(messages[0], dict):
        return _mask_dict_messages(
            messages, keep_recent_rounds=keep_recent_rounds, min_chars=min_chars
        )
    return _mask_agent_messages(
        messages, keep_recent_rounds=keep_recent_rounds, min_chars=min_chars
    )


def build_deterministic_handoff(messages: Sequence[AgentMessage]) -> str:
    """无外网依赖地确定性抽取四段式工程交接单，保证 75% 压缩永远可用。"""
    prev_handoffs: list[str] = []
    goals: list[str] = []
    edited_files: list[str] = []
    read_files: list[str] = []
    errors: list[str] = []

    for msg in messages:
        if msg.role == "user" and msg.metadata.get("compaction"):
            raw_prev = msg.text_content().strip()
            prefix = "【早期对话工程交接单】"
            if raw_prev.startswith(prefix):
                raw_prev = raw_prev[len(prefix) :].strip()
            if raw_prev:
                prev_handoffs.append(raw_prev[:600])
            continue
        if msg.role == "user" and not (
            msg.metadata.get("reminder") or msg.metadata.get("is_reminder")
        ):
            txt = msg.text_content().strip()
            if txt:
                goals.append(txt[:240])
        elif msg.role == "assistant":
            for tc in msg.tool_calls():
                path = str(tc.arguments.get("path") or "").strip()
                if tc.name in {"write_file", "edit_file", "apply_patch"} and path:
                    if path not in edited_files:
                        edited_files.append(path)
                elif tc.name == "read_file" and path:
                    if path not in read_files:
                        read_files.append(path)
        elif msg.role == "tool_result":
            for tr in msg.tool_results():
                if tr.is_error:
                    snippet = tr.content.strip().splitlines()[0][:200] if tr.content else "error"
                    errors.append(f"{tr.tool_name}: {snippet}")

    sections: list[str] = []
    if prev_handoffs:
        sections.append("0. 【前序交接背景】：\n" + prev_handoffs[-1])
    sections.extend(
        [
            "1. 【核心目标与约束】：\n"
            + ("\n".join(f"- {g}" for g in goals[:3]) if goals else "- 延续当前会话工程任务"),
            "2. 【已完成变更文件】：\n"
            + (
                "\n".join(f"- {p}" for p in edited_files[:15])
                if edited_files
                else "- （暂无落盘修改）"
            ),
            "3. 【已查阅关键文件】：\n"
            + ("\n".join(f"- {p}" for p in read_files[:20]) if read_files else "- （无）"),
            "4. 【排障台账与最近报错】：\n"
            + ("\n".join(f"- {e}" for e in errors[-5:]) if errors else "- （暂无未解决错误）"),
        ]
    )
    return "\n\n".join(sections)[:MAX_SUMMARY_CHARS]


def _estimate_messages_tokens(system_prompt: str, messages: Sequence[AgentMessage]) -> int:
    total = approx_tokens(system_prompt)
    for msg in messages:
        if not msg.model_visible:
            continue
        total += approx_tokens(msg.text_content())
        for tc in msg.tool_calls():
            total += approx_tokens(tc.name) + approx_tokens(
                json.dumps(tc.arguments, ensure_ascii=False)
            )
        for tr in msg.tool_results():
            total += approx_tokens(tr.content)
    return total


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
        if msg.role == "user" or (msg.role == "assistant" and msg.tool_calls())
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
    """当保留最近 N 轮自身仍超 75% 水位（或总轮数 <= N 导致 split=0）时，逐步缩小保留轮数，防止反复死循环重触发。"""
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


def compact_messages_if_needed(
    messages: list[AgentMessage],
    ctx: ExtensionContext,
    *,
    low_ratio: float = 0.55,
    high_ratio: float = 0.75,
    keep_recent_rounds: int = 4,
    llm_summary: str | None = None,
) -> list[AgentMessage]:
    """仅在高水位触发一次性清理或交接单压缩，避免中段轮次滑动改写破坏 KV 缓存。"""
    del low_ratio  # 保留参数签名兼容调用方；55% 低水位不再每轮滑动折叠前缀。
    budget = max(1000, int(ctx.context_window_tokens or 128_000))
    tokens_before = _estimate_messages_tokens(ctx.system_prompt, messages)
    if tokens_before < int(budget * high_ratio):
        return list(messages)

    cooldown_len = int(ctx.state.get("compaction_cooldown_len") or 0)
    if cooldown_len and len(messages) < cooldown_len + 3:
        ctx.state["masked_observations"] = True
        return mask_stale_tool_observations(list(messages), keep_recent_rounds=2)  # type: ignore[return-value]

    trimmed = mask_stale_tool_observations(list(messages), keep_recent_rounds=2)
    tokens_after_mask = _estimate_messages_tokens(ctx.system_prompt, trimmed)
    if tokens_after_mask < int(budget * high_ratio):
        # 仅当次发给模型的副本做折叠（不置 compacted_this_round），保持主 messages 完整以供后续真正摘要。
        ctx.state["masked_observations"] = True
        ctx.state.pop("compaction_cooldown_len", None)
        return trimmed  # type: ignore[return-value]

    split_idx = _choose_compaction_split(
        trimmed,
        system_prompt=ctx.system_prompt,
        budget=budget,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
    )
    if split_idx <= 0:
        ctx.state["compaction_cooldown_len"] = len(trimmed)
        return trimmed  # type: ignore[return-value]

    older_raw = messages[:split_idx]
    recent = trimmed[split_idx:]
    if llm_summary is None and len(older_raw) == 1 and older_raw[0].metadata.get("compaction"):
        raw_prev = older_raw[0].text_content().strip()
        if raw_prev.startswith("【早期对话工程交接单】"):
            raw_prev = raw_prev[len("【早期对话工程交接单】") :].lstrip("\n").strip()
        summary = raw_prev or build_deterministic_handoff(older_raw)
    else:
        summary = (llm_summary or "").strip() or build_deterministic_handoff(older_raw)

    if ctx.session is not None:
        branch = ctx.session.get_branch()
        first_kept_id = _find_safe_compaction_kept_id(branch, recent)
        if ctx.session_store is not None:
            ctx.session_store.append_compaction(
                summary=summary,
                first_kept_entry_id=first_kept_id,
                tokens_before=tokens_before,
            )
        else:
            ctx.session.append_compaction(
                summary=summary,
                first_kept_entry_id=first_kept_id,
                tokens_before=tokens_before,
            )

    ctx.state["compacted"] = True
    ctx.state["compacted_this_round"] = True
    handoff_msg = AgentMessage.user(
        f"【早期对话工程交接单】\n{summary}",
        metadata={"compaction": True, "reminder": True, "is_reminder": True},
    )
    compacted_list = [handoff_msg, *recent]
    if _estimate_messages_tokens(ctx.system_prompt, compacted_list) >= int(budget * high_ratio):
        ctx.state["compaction_cooldown_len"] = len(compacted_list)
    else:
        ctx.state.pop("compaction_cooldown_len", None)
    return compacted_list


async def async_compact_messages_if_needed(
    messages: list[AgentMessage],
    ctx: ExtensionContext,
    *,
    high_ratio: float = 0.75,
    keep_recent_rounds: int = 4,
) -> list[AgentMessage]:
    """在需要切分历史时优先调用统一 LLM 摘要器，失败或离线测试时自动回退确定性交接单。"""
    budget = max(1000, int(ctx.context_window_tokens or 128_000))
    tokens_before = _estimate_messages_tokens(ctx.system_prompt, messages)
    if tokens_before < int(budget * high_ratio):
        return list(messages)

    cooldown_len = int(ctx.state.get("compaction_cooldown_len") or 0)
    if cooldown_len and len(messages) < cooldown_len + 3:
        ctx.state["masked_observations"] = True
        return mask_stale_tool_observations(list(messages), keep_recent_rounds=2)  # type: ignore[return-value]

    trimmed = mask_stale_tool_observations(list(messages), keep_recent_rounds=2)
    if _estimate_messages_tokens(ctx.system_prompt, trimmed) < int(budget * high_ratio):
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
        )

    split_idx = _choose_compaction_split(
        trimmed,
        system_prompt=ctx.system_prompt,
        budget=budget,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
    )
    if split_idx <= 0:
        return compact_messages_if_needed(
            messages,
            ctx,
            high_ratio=high_ratio,
            keep_recent_rounds=keep_recent_rounds,
        )

    llm_summary: str | None = None
    older = list(messages[:split_idx])
    if len(older) == 1 and older[0].metadata.get("compaction"):
        raw_prev = older[0].text_content().strip()
        if raw_prev.startswith("【早期对话工程交接单】"):
            raw_prev = raw_prev[len("【早期对话工程交接单】") :].lstrip("\n").strip()
        if raw_prev:
            llm_summary = raw_prev
    else:
        provider = ctx.state.get("provider")
        try:
            from app.ai.gateway import LLMGateway
            from app.ai.stream import HttpModelProvider

            if isinstance(provider, HttpModelProvider):
                gw = LLMGateway(config=getattr(provider, "config", None))
                if gw.configured:
                    from app.agent.compaction import compaction as compaction_mod

                    # 使用未 mask 的原始消息进行摘要，确保工具输出与报错完整保留。
                    prev_summary = ""
                    if older and older[0].metadata.get("compaction"):
                        prev_summary = older[0].text_content()
                        if prev_summary.startswith("【早期对话工程交接单】"):
                            prev_summary = prev_summary[len("【早期对话工程交接单】") :].lstrip(
                                "\n"
                            )
                        older = older[1:]
                    res = await compaction_mod.summarize(gw, prev_summary, older)
                    if res.text:
                        llm_summary = res.text
        except Exception:
            llm_summary = None

    return compact_messages_if_needed(
        messages,
        ctx,
        high_ratio=high_ratio,
        keep_recent_rounds=keep_recent_rounds,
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
                extra = render_instructions(ctx.workspace_root, focus=focus)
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
            compacted = await async_compact_messages_if_needed(messages, ctx)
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

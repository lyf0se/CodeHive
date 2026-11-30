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
from app.agent.tools.base import DEFAULT_MAX_OUTPUT_CHARS, spill_or_truncate_output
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
        if msg.role == "assistant" and msg.tool_calls()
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

    latest_read_pairs = sorted(
        latest_read_idx.items(), key=lambda kv: kv[1], reverse=True
    )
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
    goals: list[str] = []
    edited_files: list[str] = []
    read_files: list[str] = []
    errors: list[str] = []

    for msg in messages:
        if msg.role == "user" and not msg.metadata.get("reminder"):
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

    sections = [
        "1. 【核心目标与约束】：\n"
        + ("\n".join(f"- {g}" for g in goals[:3]) if goals else "- 延续当前会话工程任务"),
        "2. 【已完成变更文件】：\n"
        + ("\n".join(f"- {p}" for p in edited_files[:15]) if edited_files else "- （暂无落盘修改）"),
        "3. 【已查阅关键文件】：\n"
        + ("\n".join(f"- {p}" for p in read_files[:20]) if read_files else "- （无）"),
        "4. 【排障台账与最近报错】：\n"
        + ("\n".join(f"- {e}" for e in errors[-5:]) if errors else "- （暂无未解决错误）"),
    ]
    return "\n\n".join(sections)[:MAX_SUMMARY_CHARS]


def _estimate_messages_tokens(
    system_prompt: str, messages: Sequence[AgentMessage]
) -> int:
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


def _safe_recent_split_index(
    messages: Sequence[AgentMessage], keep_recent_rounds: int
) -> int:
    """找到保留最近 ``keep_recent_rounds`` 轮的安全切分下标（绝不撕裂 tool_calls/tool_result）。"""
    turn_starts = [
        idx
        for idx, msg in enumerate(messages)
        if msg.role in {"user", "assistant"} and not (msg.role == "assistant" and not msg.tool_calls() and idx > 0 and messages[idx - 1].role == "tool_result")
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


def compact_messages_if_needed(
    messages: list[AgentMessage],
    ctx: ExtensionContext,
    *,
    low_ratio: float = 0.55,
    high_ratio: float = 0.75,
    keep_recent_rounds: int = 4,
) -> list[AgentMessage]:
    """按 55% 微裁剪 / 75% 交接单压缩两级水位处理上下文。"""
    budget = max(1000, int(ctx.context_window_tokens or 128_000))
    tokens_before = _estimate_messages_tokens(ctx.system_prompt, messages)
    if tokens_before < int(budget * low_ratio):
        return list(messages)

    trimmed = mask_stale_tool_observations(list(messages), keep_recent_rounds=2)
    tokens_after_mask = _estimate_messages_tokens(ctx.system_prompt, trimmed)
    if tokens_after_mask < int(budget * high_ratio):
        ctx.state["masked_observations"] = True
        return trimmed  # type: ignore[return-value]

    split_idx = _safe_recent_split_index(trimmed, keep_recent_rounds=keep_recent_rounds)
    if split_idx <= 0:
        return trimmed  # type: ignore[return-value]

    older = trimmed[:split_idx]
    recent = trimmed[split_idx:]
    summary = build_deterministic_handoff(older)

    if ctx.session is not None:
        first_kept_id = ""
        branch = ctx.session.get_branch()
        kept_msg_id = recent[0].id if recent else ""
        for entry in branch:
            if entry.kind == "message":
                raw_msg = entry.payload.get("message")
                if isinstance(raw_msg, dict) and raw_msg.get("id") == kept_msg_id:
                    first_kept_id = entry.id
                    break
        if not first_kept_id and branch:
            first_kept_id = branch[-1].id
        ctx.session.append_compaction(
            summary=summary,
            first_kept_entry_id=first_kept_id,
            tokens_before=tokens_before,
        )

    ctx.state["compacted"] = True
    handoff_msg = AgentMessage.user(
        f"【早期对话工程交接单】\n{summary}",
        metadata={"compaction": True, "reminder": True},
    )
    return [handoff_msg, *recent]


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
                cleaned, max_chars=DEFAULT_MAX_OUTPUT_CHARS, spill_dir=spill_dir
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
            compacted = compact_messages_if_needed(messages, ctx)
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

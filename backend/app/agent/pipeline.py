"""消息隔离与转换管道：``AgentMessage[] -> transform_context -> convert_to_llm -> LLMMessage[]``。

关键不变式：
1. 扩展只能通过 ``transform_context`` 修改内部消息序列，绝不直接修改会话树原始记录；
2. ``convert_to_llm`` 过滤非模型可见的 ``custom`` 消息；
3. 强制保证 ``assistant(ToolCallBlock)`` 与 ``tool_result`` 严格一一配对，防止中断或裁剪导致协议报错；
4. 绝不向中间位置插入 ``system`` 消息，保护顶层系统提示与工具定义的前缀缓存。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from app.ai.types import AgentMessage, LLMMessage, ToolCallBlock

_SAFE_CALL_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


def normalize_tool_call_id(raw_id: str, *, protocol: str = "openai") -> str:
    """跨 Provider/协议归一化工具调用 ID。

    部分网关或 Responses API 会产生包含 ``|``、特殊字符或超长的复合 ID；
    严格格式的 OpenAI/Anthropic 端点会直接拒收（400）。这里稳定映射为短合法 ID，
    已合规的短 ID 保持原样以兼容既有回放。
    """
    raw = str(raw_id or "").strip()
    if not raw:
        return "call_empty"
    if len(raw) <= 40 and not _SAFE_CALL_ID_RE.search(raw):
        return raw
    base = raw.split("|", 1)[0]
    cleaned = _SAFE_CALL_ID_RE.sub("_", base).strip("_")
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
    max_len = 64 if protocol == "responses" else 40
    prefix_budget = max(8, max_len - len(digest) - 1)
    prefix = (cleaned or "call")[:prefix_budget]
    return f"{prefix}_{digest}"

if TYPE_CHECKING:
    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.runner import ExtensionRunner


async def transform_context(
    messages: Sequence[AgentMessage],
    extensions: ExtensionRunner | None,
    ctx: ExtensionContext | None,
) -> list[AgentMessage]:
    """执行已注册扩展的 ``context`` 变换钩子（微裁剪、交接单压缩、动态状态重注等）。"""
    cloned = list(messages)
    if extensions is None or ctx is None:
        return cloned
    return await extensions.emit_context(cloned, ctx)


def convert_to_llm(
    messages: Sequence[AgentMessage],
    *,
    target_provider: str = "",
    target_model: str = "",
    target_protocol: str = "openai",
) -> list[LLMMessage]:
    """把内部富消息序列转换为结构严格合规的纯净 ``LLMMessage`` 列表。"""
    visible = [
        m
        for m in messages
        if m.model_visible and m.role in {"user", "assistant", "tool_result"}
    ]

    id_map: dict[str, str] = {}

    def _map_id(raw_id: str) -> str:
        if raw_id not in id_map:
            id_map[raw_id] = normalize_tool_call_id(raw_id, protocol=target_protocol)
        return id_map[raw_id]

    out: list[LLMMessage] = []
    idx = 0
    total = len(visible)
    norm_target_provider = (target_provider or "").strip().lower()
    norm_target_model = (target_model or "").strip().lower()

    while idx < total:
        msg = visible[idx]
        if msg.role == "user":
            text = msg.text_content()
            if text:
                out.append(LLMMessage(role="user", content=text))
            idx += 1
            continue

        if msg.role == "tool_result":
            # 孤立的 tool_result（缺少紧邻的 assistant tool_calls）直接忽略以保持协议合法。
            idx += 1
            continue

        # msg.role == "assistant"
        calls = msg.tool_calls()
        text = msg.text_content()
        msg_provider = str(msg.metadata.get("provider") or "").strip().lower()
        msg_model = str(msg.metadata.get("model") or "").strip().lower()
        is_cross_model = Boolean_same = bool(
            (norm_target_provider and msg_provider and msg_provider != norm_target_provider)
            or (norm_target_model and msg_model and msg_model != norm_target_model)
        )
        del Boolean_same
        # 跨模型/跨供应商切换时，剥离可能带有原厂商推理签名的思考文本，只保留干净可见正文
        if is_cross_model and not text:
            thinking = msg.thinking_content().strip()
            if thinking and not calls:
                text = thinking

        if not calls:
            if text:
                out.append(LLMMessage(role="assistant", content=text))
            idx += 1
            continue

        normalized_calls = tuple(
            ToolCallBlock(
                id=_map_id(call.id),
                name=call.name,
                arguments=call.arguments,
                raw_arguments=call.raw_arguments,
            )
            for call in calls
        )
        out.append(
            LLMMessage(
                role="assistant",
                content=text,
                tool_calls=normalized_calls,
            )
        )

        # 收集紧随其后的连续 tool_result，并按归一化后的调用 ID 对齐或补齐缺失结果。
        results_by_id = {}
        scan = idx + 1
        while scan < total and visible[scan].role == "tool_result":
            for tr in visible[scan].tool_results():
                if tr.tool_call_id:
                    results_by_id[_map_id(tr.tool_call_id)] = tr
            scan += 1

        for orig_call, norm_call in zip(calls, normalized_calls, strict=True):
            tr = results_by_id.get(norm_call.id) or results_by_id.get(orig_call.id)
            if tr is not None:
                out.append(
                    LLMMessage(
                        role="tool",
                        content=tr.content,
                        tool_call_id=norm_call.id,
                        tool_name=tr.tool_name or norm_call.name,
                        is_error=tr.is_error,
                    )
                )
            else:
                out.append(
                    LLMMessage(
                        role="tool",
                        content='{"ok": false, "error": "tool execution interrupted or missing result"}',
                        tool_call_id=norm_call.id,
                        tool_name=norm_call.name,
                        is_error=True,
                    )
                )
        idx = scan

    # 在最后一条历史消息之前（若有至少 2 条）或最后一条打上增量缓存断点，提升多轮缓存命中。
    if len(out) >= 2:
        anchor = len(out) - 2
        prev = out[anchor]
        out[anchor] = LLMMessage(
            role=prev.role,
            content=prev.content,
            tool_calls=prev.tool_calls,
            tool_call_id=prev.tool_call_id,
            tool_name=prev.tool_name,
            is_error=prev.is_error,
            cache_breakpoint=True,
        )
    return out

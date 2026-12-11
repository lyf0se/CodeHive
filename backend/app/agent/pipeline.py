"""消息隔离与转换管道：``AgentMessage[] -> transform_context -> convert_to_llm -> LLMMessage[]``。

关键不变式：
1. 扩展只能通过 ``transform_context`` 修改内部消息序列，绝不直接修改会话树原始记录；
2. ``convert_to_llm`` 过滤非模型可见的 ``custom`` 消息；
3. 强制保证 ``assistant(ToolCallBlock)`` 与 ``tool_result`` 严格一一配对，防止中断或裁剪导致协议报错；
4. 绝不向中间位置插入 ``system`` 消息，保护顶层系统提示与工具定义的前缀缓存。
"""

from __future__ import annotations

import hashlib
import inspect
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from app.agent.tools.base import (
    MAX_PROMPT_GUIDELINE_CHARS,
    MAX_PROMPT_GUIDELINES_COUNT,
    MAX_PROMPT_SNIPPET_CHARS,
    ToolDefinition,
    ToolRegistry,
    sanitize_tool_prompt_text,
)
from app.ai.native_protocols import resolve_native_protocol_alias
from app.ai.types import AgentMessage, ImageBlock, LLMMessage, ThinkingBlock, ToolCallBlock

_SAFE_CALL_ID_RE = re.compile(r"[^A-Za-z0-9_-]")

# 统一 wire 协议别名；未知或缺失时不能假定推理载荷可在目标协议回放。
_PROTOCOL_ALIASES = {
    "openai": "openai",
    "responses": "responses",
    "openai_responses": "responses",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "vertex": "vertex",
    "bedrock": "bedrock",
    "azure": "azure",
}


def _wire_protocol(raw: str | None) -> str:
    """把协议别名归一化为标准协议；未知/缺失返回空串。"""
    cleaned = resolve_native_protocol_alias(raw)
    return _PROTOCOL_ALIASES.get(cleaned, "")


def _filter_thinking_block(blk: ThinkingBlock, target_protocol: str) -> ThinkingBlock | None:
    """按目标协议剔除不可回放的推理载荷；块内再无可用字段时返回 None。

    - ``redacted_thinking`` 与 ``signature`` 只有 Anthropic 能理解；
    - ``encrypted_content`` / ``reasoning_id`` 只有 OpenAI Responses 能理解；
    - OpenAI Chat 只保留可读思考文本（由 ``reasoning_content`` 承载）。

    注意：``reasoning_id`` 只是推理项的定位标识，单独存在时没有可回放载荷
    （Responses 必须依赖 ``encrypted_content``），因此仅含 ``reasoning_id``
    的块会被当作空块丢弃，避免发出无法被上游识别的 reasoning 项。
    """
    signature = blk.signature
    redacted = bool(blk.redacted and blk.redacted_data)
    encrypted_content = blk.encrypted_content
    reasoning_id = blk.reasoning_id
    if target_protocol == "anthropic":
        encrypted_content = ""
        reasoning_id = ""
    elif target_protocol == "responses":
        signature = ""
        redacted = False
    else:
        signature = ""
        redacted = False
        encrypted_content = ""
        reasoning_id = ""
    if not (blk.thinking or signature or redacted or encrypted_content):
        return None
    if (
        signature == blk.signature
        and redacted == blk.redacted
        and encrypted_content == blk.encrypted_content
        and reasoning_id == blk.reasoning_id
    ):
        return blk
    return replace(
        blk,
        signature=signature,
        redacted=redacted,
        redacted_data=blk.redacted_data if redacted else "",
        encrypted_content=encrypted_content,
        reasoning_id=reasoning_id,
    )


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
    norm_proto = _wire_protocol(protocol) or str(protocol or "").strip().lower()
    max_len = 64 if norm_proto == "responses" else 40
    prefix_budget = max(8, max_len - len(digest) - 1)
    prefix = (cleaned or "call")[:prefix_budget]
    return f"{prefix}_{digest}"


@dataclass(frozen=True, slots=True)
class ToolDeclaration:
    """工具自描述的轻量声明：只含提示所需字段，不携带完整参数 Schema。

    ``guidelines`` 只参与系统提示渲染；事件载荷仅取 ``name`` / ``snippet``，
    避免每轮把完整工具 Schema 重复塞进系统提示或 SSE。
    """

    name: str
    snippet: str = ""
    guidelines: tuple[str, ...] = ()
    source: str = ""
    is_builtin: bool = True

    def event_payload(self) -> dict[str, str]:
        """增量事件中的单条工具声明（字段名固定为 name/snippet）。"""
        return {"name": self.name, "snippet": self.snippet}


@dataclass(frozen=True, slots=True)
class ToolDeclarationDelta:
    """同一 run 内相邻两次工具声明的增量（按名称升序，空增量表示无变化）。"""

    added: tuple[ToolDeclaration, ...] = ()
    removed: tuple[ToolDeclaration, ...] = ()
    reason: str = ""
    initialized: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed)


def _declaration_snippet(tool: ToolDefinition) -> str:
    """取工具自描述摘要；缺失时退回首行 description 并统一清洗控制字符与长度。"""
    snippet = sanitize_tool_prompt_text(tool.prompt_snippet, max_chars=MAX_PROMPT_SNIPPET_CHARS)
    if snippet:
        return snippet
    first_line = str(tool.description or "").strip().splitlines()
    return (
        sanitize_tool_prompt_text(first_line[0], max_chars=MAX_PROMPT_SNIPPET_CHARS)
        if first_line
        else ""
    )


def collect_tool_declarations(
    registry: ToolRegistry,
    allowed_tools: Sequence[str] | None = None,
) -> tuple[ToolDeclaration, ...]:
    """按当前生效工具集收集声明，并按工具名升序固定顺序（缓存友好）。"""
    declarations: list[ToolDeclaration] = []
    for name in registry.effective_names(allowed_tools):
        tool = registry.get(name)
        if tool is None:
            continue
        guidelines = tuple(
            text
            for item in tool.prompt_guidelines
            if (text := sanitize_tool_prompt_text(item, max_chars=MAX_PROMPT_GUIDELINE_CHARS))
        )[:MAX_PROMPT_GUIDELINES_COUNT]
        declarations.append(
            ToolDeclaration(
                name=tool.name,
                snippet=_declaration_snippet(tool),
                guidelines=guidelines,
                source=str(getattr(tool, "source", "") or ""),
                is_builtin=bool(getattr(tool, "is_builtin", True)),
            )
        )
    return tuple(declarations)


def resolve_provider_route(
    provider: Any,
    *,
    role: str = "chat",
    reason: str = "user",
    session_id: str = "",
    round_index: int = 0,
    fallback_model: str = "",
) -> tuple[str, dict[str, Any]]:
    """预解析本轮动态路由目标模型与元数据，兼容旧签名 ``model_for`` 测试替身。"""
    route_fn = getattr(provider, "route_for", None)
    if callable(route_fn):
        try:
            params = inspect.signature(route_fn).parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kwargs: dict[str, Any] = {}
            for name, value in (
                ("role", role),
                ("reason", reason),
                ("session_id", session_id),
                ("round_index", round_index),
            ):
                if name in params or accepts_kwargs:
                    kwargs[name] = value
            res = route_fn(**kwargs) if kwargs else route_fn()
            if isinstance(res, tuple) and len(res) >= 2:
                routed = str(res[0] or "").strip()
                meta = dict(res[1]) if isinstance(res[1], dict) else {}
                if routed:
                    return routed, meta
            elif isinstance(res, str) and res.strip():
                return res.strip(), {}
        except Exception:
            pass

    model_for_fn = getattr(provider, "model_for", None)
    if callable(model_for_fn):
        try:
            params = inspect.signature(model_for_fn).parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kwargs = {}
            for name, value in (
                ("reason", reason),
                ("session_id", session_id),
                ("round_index", round_index),
            ):
                if name in params or accepts_kwargs:
                    kwargs[name] = value
            has_positional = any(
                p.kind
                in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for p in params.values()
            )
            if "role" in params or accepts_kwargs or has_positional:
                try:
                    routed = str(model_for_fn(role, **kwargs) or "").strip()
                except TypeError:
                    routed = str(model_for_fn(**kwargs) or "").strip()
            else:
                routed = str(model_for_fn(**kwargs) or "").strip()
            if routed:
                return routed, {}
        except Exception:
            pass
    return str(fallback_model or "").strip(), {}


def has_custom_capabilities_for(provider: Any, *, max_depth: int = 4) -> bool:
    """沿包装链穿透 _inner（最多 4 层），判断链上是否存在自定义覆写的 capabilities_for。"""
    from app.agent.cache.provider import CacheWarmingProvider
    from app.ai.stream import ModelProvider

    cur = provider
    seen_ids: set[int] = set()
    base_impl = getattr(ModelProvider, "capabilities_for", None)
    cache_impl = getattr(CacheWarmingProvider, "capabilities_for", None)
    for _ in range(max_depth + 1):
        if cur is None or id(cur) in seen_ids:
            break
        seen_ids.add(id(cur))
        inst_dict = getattr(cur, "__dict__", None)
        if isinstance(inst_dict, dict) and callable(inst_dict.get("capabilities_for")):
            return True
        impl = getattr(type(cur), "capabilities_for", None)
        # CacheWarmingProvider.capabilities_for 是原样透传包装，不应视为自定义覆盖。
        if callable(impl) and impl is not base_impl and impl is not cache_impl:
            return True
        inner = getattr(cur, "_inner", None)
        if inner is None or inner is cur:
            break
        cur = inner
    return False


def resolve_provider_capabilities(
    provider: Any,
    *,
    role: str = "chat",
    model: str = "",
) -> Any | None:
    """读取指定模型或默认角色的能力画像，兼容无 ``model`` 参数的旧测试替身与包装层穿透。"""
    if not has_custom_capabilities_for(provider):
        return None
    caps_fn = getattr(provider, "capabilities_for", None)
    if not callable(caps_fn):
        return None
    try:
        sig = inspect.signature(caps_fn)
        params = sig.parameters
        sig_known = True
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        sig_known = False
        accepts_kwargs = False

    has_positional_role = any(
        p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        and p.name != "model"
        for p in params.values()
    )
    if model and ("model" in params or accepts_kwargs):
        try:
            if has_positional_role:
                return caps_fn(role, model=model)
            if "role" in params or accepts_kwargs:
                return caps_fn(role=role, model=model)
            return caps_fn(model=model)
        except TypeError:
            if sig_known:
                raise
    try:
        if has_positional_role or accepts_kwargs:
            return caps_fn(role)
        if "role" in params:
            return caps_fn(role=role)
        return caps_fn()
    except TypeError:
        if sig_known:
            raise
        try:
            return caps_fn()
        except Exception:
            return None
    except Exception:
        return None


class ToolDeclarationTracker:
    """记录上一轮工具声明，检测同一 run 内的工具集变化并生成稳定增量。"""

    def __init__(self) -> None:
        self._declarations: tuple[ToolDeclaration, ...] = ()
        self._initialized = False
        self._version = 0

    @property
    def version(self) -> int:
        """工具声明版本号：首次快照为 1，之后每次集合变化递增。"""
        return self._version

    @property
    def initialized(self) -> bool:
        return self._initialized

    def snapshot(self) -> tuple[ToolDeclaration, ...]:
        return self._declarations

    def update(
        self,
        declarations: Sequence[ToolDeclaration],
        *,
        reason: str = "",
    ) -> ToolDeclarationDelta:
        """提交本轮声明；首次调用只建立基线，不产生增量事件。"""
        current = tuple(sorted(declarations, key=lambda item: item.name))
        previous = self._declarations
        self._declarations = current
        if not self._initialized:
            self._initialized = True
            self._version = 1
            return ToolDeclarationDelta(reason=reason, initialized=True)
        prev_by_name = {item.name: item for item in previous}
        curr_by_name = {item.name: item for item in current}
        added_names = sorted(curr_by_name.keys() - prev_by_name.keys())
        removed_names = sorted(prev_by_name.keys() - curr_by_name.keys())
        delta = ToolDeclarationDelta(
            added=tuple(curr_by_name[name] for name in added_names),
            removed=tuple(prev_by_name[name] for name in removed_names),
            reason=reason,
        )
        if delta.changed:
            self._version += 1
        return delta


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
    supports_vision: bool = True,
    max_tool_images: int = 3,
) -> list[LLMMessage]:
    """把内部富消息序列转换为结构严格合规的纯净 ``LLMMessage`` 列表。"""
    visible = [
        m for m in messages if m.model_visible and m.role in {"user", "assistant", "tool_result"}
    ]

    id_map: dict[str, str] = {}
    empty_seq = 0
    consumed_tr_indices: set[int] = set()

    def _map_id(raw_id: str) -> str:
        nonlocal empty_seq
        raw = str(raw_id or "").strip()
        if not raw:
            empty_seq += 1
            return f"call_empty_{empty_seq}"
        if raw not in id_map:
            id_map[raw] = normalize_tool_call_id(raw, protocol=target_protocol)
        return id_map[raw]

    out: list[LLMMessage] = []
    idx = 0
    total = len(visible)
    norm_target_provider = (target_provider or "").strip().lower()
    norm_target_model = (target_model or "").strip().lower()

    while idx < total:
        msg = visible[idx]
        if msg.role == "user":
            text = msg.text_content()
            imgs = tuple(msg.images())
            if imgs and not supports_vision:
                placeholders = " ".join(f"[历史图片: {img.name or 'image'}]" for img in imgs)
                text = f"{text}\n{placeholders}".strip() if text else placeholders
                imgs = ()
            if text or imgs:
                out.append(LLMMessage(role="user", content=text, images=imgs))
            idx += 1
            continue

        if msg.role == "tool_result":
            # 已被前方 assistant 配对消费或真正孤立的 tool_result 忽略，保持协议合法。
            idx += 1
            continue

        # 跳过因中断或错误残留的不完整 assistant 轮次，避免污染上游多轮协议。
        stop_reason = str(msg.metadata.get("stop_reason") or "").strip().lower()
        if stop_reason in {"error", "aborted"}:
            idx += 1
            continue

        # msg.role == "assistant"
        calls = msg.tool_calls()
        text = msg.text_content()
        msg_provider = str(msg.metadata.get("provider") or "").strip().lower()
        msg_model = str(msg.metadata.get("model") or "").strip().lower()
        msg_protocol = _wire_protocol(msg.metadata.get("protocol"))
        target_protocol_name = _wire_protocol(target_protocol)
        # 含 protocol 却缺失源 provider/model 时无法确认签名/密文归属，按跨模型
        # 保守剥离，避免把原厂推理载荷发给无法验证身份的目标（R4-P1-6）。
        missing_source_identity = bool(msg_protocol) and (not msg_provider or not msg_model)
        is_cross_model = bool(
            missing_source_identity
            or (norm_target_provider and msg_provider and msg_provider != norm_target_provider)
            or (norm_target_model and msg_model and msg_model != norm_target_model)
        )
        # 源或目标协议元数据任一缺失时，无法确认推理载荷能在目标协议原样回放，
        # 按跨模型保守剥离；协议不一致时同样禁止回放原厂签名/密文。
        same_protocol = bool(msg_protocol) and msg_protocol == target_protocol_name
        strip_reasoning = is_cross_model or not same_protocol
        # 跨模型/跨供应商/跨协议切换时，剥离可能带有原厂商推理签名的思考文本，只保留
        # 干净可见正文；同模型同协议多轮调用则保留思维链文本与签名以供严格网关回放。
        same_model_thinking = ""
        same_model_signature = ""
        same_model_thinking_blocks: tuple[ThinkingBlock, ...] = ()
        if strip_reasoning and not text:
            thinking = msg.thinking_content().strip()
            if thinking and not calls:
                text = thinking
        elif not strip_reasoning:
            collected_blocks: list[ThinkingBlock] = []
            for blk in msg.blocks:
                if not isinstance(blk, ThinkingBlock):
                    continue
                # 按目标协议剔除 redacted_thinking/signature/encrypted_content 等
                # 不兼容载荷，再判定该 assistant 消息是否还有可发送内容。
                filtered = _filter_thinking_block(blk, target_protocol_name)
                if filtered is not None:
                    collected_blocks.append(filtered)
                    if filtered.signature and not same_model_signature:
                        same_model_signature = filtered.signature
            same_model_thinking = "".join(blk.thinking for blk in collected_blocks)
            same_model_thinking_blocks = tuple(collected_blocks)

        if not calls:
            if text or same_model_thinking or same_model_thinking_blocks:
                out.append(
                    LLMMessage(
                        role="assistant",
                        content=text,
                        reasoning_content=same_model_thinking,
                        thinking_signature=same_model_signature,
                        thinking_blocks=same_model_thinking_blocks,
                    )
                )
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
                reasoning_content=same_model_thinking,
                thinking_signature=same_model_signature,
                thinking_blocks=same_model_thinking_blocks,
            )
        )

        # 收集后续归属于本轮调用的 tool_result（支持中间穿插 user/steering 后继续匹配），
        # 并按归一化后的调用 ID 对齐或补齐缺失结果。
        orig_id_set = {c.id for c in calls if c.id}
        norm_id_set = {c.id for c in normalized_calls}
        results_by_id = {}
        scan = idx + 1
        while scan < total:
            cand = visible[scan]
            if cand.role == "assistant":
                break
            if cand.role == "tool_result":
                matched_here = False
                for tr in cand.tool_results():
                    if tr.tool_call_id and (
                        tr.tool_call_id in orig_id_set or _map_id(tr.tool_call_id) in norm_id_set
                    ):
                        results_by_id[_map_id(tr.tool_call_id)] = tr
                        matched_here = True
                if matched_here:
                    consumed_tr_indices.add(scan)
            scan += 1
        idx += 1
        while idx < total and idx in consumed_tr_indices:
            idx += 1

        for orig_call, norm_call in zip(calls, normalized_calls, strict=True):
            tr = results_by_id.get(norm_call.id) or results_by_id.get(orig_call.id)
            if tr is not None:
                tool_content = tr.content
                tool_images: tuple[ImageBlock, ...] = tuple(img for img in tr.images if img.data)
                if tool_images and not supports_vision:
                    # 非视觉模型：明确提示图片被省略，避免静默丢失或多模态协议报错。
                    placeholders = " ".join(
                        f"[工具图片已省略: {img.name or img.mime_type}]" for img in tool_images
                    )
                    tool_content = (
                        f"{tool_content}\n{placeholders}".strip() if tool_content else placeholders
                    )
                    tool_images = ()
                out.append(
                    LLMMessage(
                        role="tool",
                        content=tool_content,
                        tool_call_id=norm_call.id,
                        tool_name=tr.tool_name or norm_call.name,
                        is_error=tr.is_error,
                        tool_images=tool_images,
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

    # 分批阶梯折叠历史工具截图：达到 2*batch 张时一次折叠最早的整批，其余轮次保留在 [batch, 2*batch-1] 之间，
    # 避免每新来 1 张截图都改写最早消息文本，从而稳定 KV Prompt Cache 前缀。
    if supports_vision and max_tool_images > 0:
        batch = int(max_tool_images)
        total_tool_images = sum(
            len(msg_out.tool_images)
            for msg_out in out
            if msg_out.role == "tool" and msg_out.tool_images
        )
        fold_count = (
            0
            if total_tool_images < 2 * batch
            else ((total_tool_images // batch) - 1) * batch
        )
        if fold_count > 0:
            fold_left = fold_count
            for pos, msg_out in enumerate(out):
                if fold_left <= 0:
                    break
                if msg_out.role != "tool" or not msg_out.tool_images:
                    continue
                imgs = msg_out.tool_images
                drop_n = min(len(imgs), fold_left)
                dropped = imgs[:drop_n]
                kept = imgs[drop_n:]
                placeholders = " ".join(
                    f"[历史工具截图已折叠: {img.name or img.mime_type}（按 {batch} 张分批折叠以稳定缓存）]"
                    for img in dropped
                )
                new_content = (
                    f"{msg_out.content}\n{placeholders}".strip()
                    if msg_out.content
                    else placeholders
                )
                out[pos] = replace(msg_out, content=new_content, tool_images=kept)
                fold_left -= drop_n

    # 优先将增量缓存断点放在最后一条 user / tool 消息末尾，保证工具链大结果与历史对话稳定命中；
    # 若对话末尾仅包含 assistant 消息，则回退到倒数第二条。
    anchor: int | None = None
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].role in {"user", "tool"}:
            anchor = idx
            break
    if anchor is None and len(out) >= 2:
        anchor = len(out) - 2
    if anchor is not None:
        prev = out[anchor]
        out[anchor] = replace(prev, cache_breakpoint=True)
    return out

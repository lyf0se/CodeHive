"""多协议模型传输适配器。

统一封装 OpenAI Chat Completions、Anthropic Messages 与 OpenAI Responses 三种 wire 协议：
1. 在构造阶段把 ``LLMMessage`` 与工具定义翻译为目标厂商载荷，支持 Anthropic 多断点 Prompt Cache；
2. 流式解析思维链（reasoning/thinking）、正文增量与增量工具调用，并统一采集缓存命中 Token；
3. 传输层只把限流/断流等错误标记为可重试，退避与中断统一由会话循环处理。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import uuid
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx

from app.ai.capabilities import (
    ModelCapabilities,
    clamp_thinking_level,
    normalize_thinking_level,
    resolve_capabilities,
)
from app.ai.catalog import get_llm_provider
from app.ai.credentials import resolve_credential_provider
from app.ai.native_protocols import (
    DEFAULT_AZURE_API_VERSION,
    build_azure_auth_headers,
    build_azure_url,
    build_bedrock_wire,
    build_gemini_wire,
    consume_native_stream,
    resolve_native_protocol_alias,
)
from app.ai.structured_output import OutputConstraint, build_constraint_payload
from app.ai.http import (
    ANTHROPIC_EXTENDED_CACHE_TTL_BETA,
    append_anthropic_beta,
    apply_auth_headers,
    ascii_safe_headers,
    get_http_client,
    is_official_anthropic_endpoint,
    iter_sse_lines,
    merge_headers,
    parse_retry_after_s,
    payload_uses_cache_ttl,
    redact_url_credentials,
    resolve_anthropic_cache_ttl,
    resolve_custom_headers,
    sanitize_outbound_text,
)
from app.ai.runtime import (
    AIConfig,
    current as current_ai_config,
    model_for_config,
    pin_route,
    record_route_outcome,
    route_for_config,
)
from app.core.errors import AppError

from .types import (
    AgentMessage,
    ContentBlock,
    ImageBlock,
    LLMMessage,
    StreamEnd,
    StreamError,
    StreamEvent,
    StreamStart,
    TextBlock,
    TextDelta,
    ThinkingBlock,
    ThinkingDelta,
    ToolCallBlock,
    ToolCallDelta,
    ToolCallEnd,
    ToolCallStart,
    Usage,
)

logger = logging.getLogger(__name__)

_ANTHROPIC_VERSION = "2023-06-01"
_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504, 520, 524, 525})

# 兼容弱网关输出的 XML 风格工具调用兜底正则。
_XML_TOOL_CALL_RE = re.compile(
    r"<(?:tool_call|invoke)\b[^>]*name=[\"']([^\"']+)[\"'][^>]*>(.*?)</(?:tool_call|invoke)>",
    re.DOTALL | re.IGNORECASE,
)
_XML_PARAM_RE = re.compile(
    r"<parameter\b[^>]*name=[\"']([^\"']+)[\"'][^>]*>(.*?)</parameter>",
    re.DOTALL | re.IGNORECASE,
)

# 各供应商“输入超出上下文窗口 / 请求体超限”的常见报错文案。
# 覆盖 Anthropic、OpenAI（Completions & Responses）、LiteLLM、Gemini、xAI、Groq、
# OpenRouter、Together、llama.cpp、LM Studio、Copilot、MiniMax、Kimi、Mistral、DS4、
# DashScope/Qwen 与通用兜底；HTTP 413 无论文案如何都视为请求体超限。
_CONTEXT_OVERFLOW_PATTERNS = (
    re.compile(r"prompt (?:is )?too long", re.IGNORECASE),
    re.compile(r"prompt exceeds max length", re.IGNORECASE),
    re.compile(r"(?<![a-z0-9_])request_too_large(?![a-z0-9_])", re.IGNORECASE),
    re.compile(r"decoded body exceeds \d+ bytes", re.IGNORECASE),
    re.compile(r"input is too long for requested model", re.IGNORECASE),
    re.compile(r"exceeds the context window", re.IGNORECASE),
    re.compile(
        r"exceeds (?:the )?(?:model'?s )?maximum context length(?: of [\d,]+ tokens?|\s*\([\d,]+\))",
        re.IGNORECASE,
    ),
    re.compile(r"context window exceeded", re.IGNORECASE),
    re.compile(r"input token count.*exceeds the maximum", re.IGNORECASE),
    re.compile(r"maximum prompt length is \d+", re.IGNORECASE),
    re.compile(r"reduce the length of the messages", re.IGNORECASE),
    re.compile(r"maximum context length is \d+ tokens", re.IGNORECASE),
    re.compile(r"exceeds (?:the )?maximum allowed input length of [\d,]+ tokens?", re.IGNORECASE),
    re.compile(
        r"input \(\d+ tokens\) is longer than the model'?s context length \(\d+ tokens\)",
        re.IGNORECASE,
    ),
    # 必须带 token/上下文语境，避免误伤“工具数量上限”等非上下文 400。
    re.compile(r"exceeds the limit of [\d,]+ (?:tokens?|input|context)", re.IGNORECASE),
    # 兜底：部分供应商只返回裸数字（如 "exceeds the limit of 131072"）而不带
    # tokens 语境词。限定为上下文量级（≥4 位数字）并排除工具/图片/文件等
    # 非上下文限额文案，避免重新放宽成误判。
    re.compile(
        r"exceeds the limit of [\d,]{4,}(?![\d,])"
        r"(?!\s*(?:tools?|images?|attachments?|files?|characters?|messages?|items?|functions?))",
        re.IGNORECASE,
    ),
    re.compile(r"exceeds the available context size", re.IGNORECASE),
    re.compile(r"greater than the context length", re.IGNORECASE),
    re.compile(r"context window exceeds limit", re.IGNORECASE),
    re.compile(r"exceeded model token limit", re.IGNORECASE),
    re.compile(r"too large for model with \d+ maximum context length", re.IGNORECASE),
    re.compile(
        r"prompt has [\d,]+ tokens?, but the configured context size is [\d,]+(?: tokens?)?",
        re.IGNORECASE,
    ),
    re.compile(r"model_context_window_exceeded", re.IGNORECASE),
    re.compile(r"prompt too long; exceeded (?:max )?context length", re.IGNORECASE),
    re.compile(r"range of input length should be", re.IGNORECASE),
    re.compile(r"context[_ ]length[_ ]exceeded", re.IGNORECASE),
    re.compile(r"too many tokens", re.IGNORECASE),
    re.compile(r"token limit exceeded", re.IGNORECASE),
)

# 限流 / 服务不可用等非溢出错误即便命中上面的宽松模式也不应触发压缩恢复。
_NON_OVERFLOW_PATTERNS = (
    re.compile(r"throttl", re.IGNORECASE),
    re.compile(r"^service unavailable", re.IGNORECASE),
    re.compile(r"rate limit", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
    re.compile(r"too many tokens per (?:minute|second|day)", re.IGNORECASE),
    # 只把 429 作为 HTTP 状态/限流语义排除；"prompt has 429 tokens"、
    # "429 input tokens" 这类 token 数量不能被误判成限流。
    re.compile(
        r"(?:http\s*)?429\b\s*[:\-]?\s*"
        r"(?:status|error|rate limit|too many requests|slow down|too many tokens)",
        re.IGNORECASE,
    ),
)

# Anthropic 的 max_tokens 与 OpenAI 的 length 都表示输出被截断。
_LENGTH_STOP_REASONS = frozenset({"length", "max_tokens"})

# 配额 / 账单耗尽属于确定性错误，重试只会继续失败，必须快速失败。
_NON_RETRYABLE_BILLING_PATTERNS = (
    re.compile(r"insufficient_quota", re.IGNORECASE),
    re.compile(r"quota exceeded", re.IGNORECASE),
    re.compile(r"out of budget", re.IGNORECASE),
    # 限定账单语境，避免单独的 "billing" 单词误杀普通 429（如账单地址类提示）。
    re.compile(
        r"billing[_\s-]*(?:hard[_\s-]*)?(?:limit|quota|exceeded|disabled|inactive|error)",
        re.IGNORECASE,
    ),
    # 仅“额度已用尽/超限”语义不可重试；普通 rate limit 仍必须重试。
    re.compile(r"usage limit (?:reached|exceeded)", re.IGNORECASE),
    re.compile(r"(?:free|go)usagelimiterror", re.IGNORECASE),
    re.compile(r"monthly usage limit reached", re.IGNORECASE),
    re.compile(r"insufficient (?:balance|credit)", re.IGNORECASE),
    re.compile(r"credit balance", re.IGNORECASE),
    re.compile(r"available balance", re.IGNORECASE),
    re.compile(r"subscription_sharing_.*usage_limit_exceeded", re.IGNORECASE),
    re.compile(r'"code"\s*:\s*"?1308(?![0-9])'),
)

# 限流、上游过载与网络/断流类瞬态错误；仅在没有 HTTP 状态码时按文案判断。
_RETRYABLE_PROVIDER_PATTERNS = (
    re.compile(r"overloaded", re.IGNORECASE),
    re.compile(r"server_busy", re.IGNORECASE),
    re.compile(r"high demand", re.IGNORECASE),
    re.compile(r"at capacity", re.IGNORECASE),
    re.compile(r"rate.?limit", re.IGNORECASE),
    re.compile(r"too many requests", re.IGNORECASE),
    re.compile(r"throttl", re.IGNORECASE),
    re.compile(r"rate increased too quickly", re.IGNORECASE),
    re.compile(r"service.?unavailable", re.IGNORECASE),
    re.compile(r"server.?error", re.IGNORECASE),
    re.compile(r"internal.?error", re.IGNORECASE),
    re.compile(r"internalServerException", re.IGNORECASE),
    re.compile(r"modelStreamErrorException", re.IGNORECASE),
    re.compile(r"resource_?exhausted", re.IGNORECASE),
    re.compile(r"provider.?returned.?(?:an.?)?error", re.IGNORECASE),
    # 兼容 JSON 原文与 _describe_stream_error 格式化后的裸 ``api_error`` 文案。
    re.compile(r'(?:"type"\s*:\s*"api_error"|(?<![a-z0-9_])api_error(?![a-z0-9_]))', re.IGNORECASE),
    re.compile(r"upstream", re.IGNORECASE),
    re.compile(r"stream (?:was )?interrupted", re.IGNORECASE),
    re.compile(r"stream ended before", re.IGNORECASE),
    re.compile(r"ended without", re.IGNORECASE),
    re.compile(r"ended the response before", re.IGNORECASE),
    re.compile(r"cut short", re.IGNORECASE),
    re.compile(r"connection.?error", re.IGNORECASE),
    re.compile(r"connection.?refused", re.IGNORECASE),
    re.compile(r"connection.?lost", re.IGNORECASE),
    re.compile(r"connection.?closed", re.IGNORECASE),
    re.compile(r"connection reset", re.IGNORECASE),
    re.compile(r"network.?error", re.IGNORECASE),
    re.compile(r"fetch failed", re.IGNORECASE),
    re.compile(r"socket hang up", re.IGNORECASE),
    re.compile(r"transport.?error", re.IGNORECASE),
    re.compile(r"remoteprotocolerror", re.IGNORECASE),
    re.compile(r"incomplete chunked read", re.IGNORECASE),
    re.compile(r"peer closed connection", re.IGNORECASE),
    re.compile(r"server disconnected", re.IGNORECASE),
    re.compile(r"stream closed", re.IGNORECASE),
    re.compile(r"(?:read|connect)error", re.IGNORECASE),
    re.compile(r"broken pipe", re.IGNORECASE),
    re.compile(r"unexpected eof", re.IGNORECASE),
    re.compile(r"timed? ?out", re.IGNORECASE),
    re.compile(r"terminated", re.IGNORECASE),
    re.compile(
        r"(?<![a-z0-9_])(?:ECONNRESET|ECONNABORTED|ECONNREFUSED|ETIMEDOUT|EPIPE)(?![a-z0-9_])"
    ),
    re.compile(r"(?<![a-z0-9])(?:429|500|502|503|504|520|524|525)(?![a-z0-9])"),
    re.compile(r"try your request again|please retry|repeat the request later", re.IGNORECASE),
)


def is_retryable_provider_error(error: str, status_code: int | None = None) -> bool:
    """区分可重试限流/断流与不可重试的配额、账单错误。

    配额/账单类文案优先判定为不可重试（即使状态码是 429）；有 HTTP 状态码时
    按状态码分类，否则按瞬态错误文案分类。
    """
    text = str(error or "").strip()
    if any(pattern.search(text) for pattern in _NON_RETRYABLE_BILLING_PATTERNS):
        return False
    if status_code is not None:
        return status_code in _RETRYABLE_STATUS
    if not text:
        return False
    return any(pattern.search(text) for pattern in _RETRYABLE_PROVIDER_PATTERNS)


def _describe_stream_error(err_obj: Any) -> str:
    """把 SSE 流内错误对象拼成含 ``type``/``code`` 的可读文案。

    仅取 ``message`` 会在通用文案下丢失 ``overloaded_error`` / ``server_error``
    等关键分类信息，导致重试分类与前端提示失真；``type`` 与 ``code`` 并存时
    两者都要拼入（去重），避免泛化 ``type="error"`` 遮蔽具体 ``code``。
    空对象或非字典回退空串，由调用方使用自身兜底文案。
    """
    if not isinstance(err_obj, dict):
        return ""
    details: list[str] = []
    for key in ("type", "code"):
        value = str(err_obj.get(key) or "").strip()
        if value and value not in details:
            details.append(value)
    detail = ": ".join(details)
    message = str(err_obj.get("message") or "").strip()
    if detail and message:
        return f"{detail}: {message}"
    return message or detail or str(err_obj)


def is_context_overflow_error(error: str, status_code: int | None = None) -> bool:
    """判断上游错误是否为上下文窗口 / 请求体超限。

    先排除限流与服务不可用文案，再按供应商报错模式匹配；HTTP 413 一律视为
    请求体超限（Pi 的 ``isContextOverflow`` 同等语义）。
    """
    text = str(error or "").strip()
    # 限流（429）与服务端故障（5xx）不属于超窗，即便文案里出现 token 字样。
    if status_code is not None and (status_code == 429 or 500 <= status_code < 600):
        return False
    if any(pattern.search(text) for pattern in _NON_OVERFLOW_PATTERNS):
        return False
    if status_code == 413:
        return True
    if not text:
        return False
    if any(pattern.search(text) for pattern in _CONTEXT_OVERFLOW_PATTERNS):
        return True
    # Cerebras 等供应商在 400/413 时可能返回空 body，仅保留状态码前缀。
    # 错误文本通常带 ``LLM HTTP <code>: `` 前缀，必须允许前缀才能命中。
    return bool(
        re.search(
            r"(?:^|LLM HTTP \d{3}:\s*)4(?:00|13)\s*(?:status code)?\s*\(no body\)",
            text,
            re.IGNORECASE,
        )
    )


def context_input_tokens(usage: Usage, protocol: str = "openai") -> int:
    """计算本次请求占用的上下文输入 Token（所有协议统一口径）。

    ``stream.py`` 归一化后的 ``Usage`` 在三种协议下语义一致：``input_tokens``
    只含未命中缓存的输入，缓存命中与写入分别计入 ``cache_read_tokens`` /
    ``cache_write_tokens``（OpenAI / Responses 解析时已从 ``prompt_tokens``
    中扣减 ``cached_tokens``）。因此总上下文输入恒为三者之和；``protocol``
    参数仅为兼容既有调用方保留。
    """
    return int(usage.input_tokens) + int(usage.cache_read_tokens) + int(usage.cache_write_tokens)


def is_silent_context_overflow(
    usage: Usage,
    context_window: int,
    protocol: str = "openai",
) -> bool:
    """识别供应商“静默超窗”：请求成功返回，但 usage 已超过上下文窗口。"""
    if context_window <= 0:
        return False
    return context_input_tokens(usage, protocol) > context_window


def is_length_stop(stop_reason: str) -> bool:
    """是否为输出被截断的停止原因（OpenAI ``length`` / Anthropic ``max_tokens``）。"""
    return str(stop_reason or "").strip().lower() in _LENGTH_STOP_REASONS


def is_recoverable_length(
    stop_reason: str,
    output_tokens: int,
    desired_max_output: int = 0,
) -> bool:
    """判断长度截断是否值得做一次有界压缩重试。

    ``desired_max_output`` 未知（<=0）时按可恢复处理；已知时仅在输出未达到
    期望上限（说明不是用户显式设置的硬截断）时恢复。
    """
    if not is_length_stop(stop_reason):
        return False
    if int(output_tokens) <= 0:
        # 零输出的 length 截断没有可压缩恢复的内容，重试只会空转。
        return False
    if desired_max_output <= 0:
        return True
    return int(output_tokens) < int(desired_max_output)


def _normalize_protocol(raw: str | None) -> str:
    value = resolve_native_protocol_alias((raw or "openai").strip().lower())
    if value in {"anthropic", "claude"}:
        return "anthropic"
    if value in {"responses", "openai_responses"}:
        return "responses"
    if value in {"gemini", "vertex", "bedrock", "azure"}:
        return value
    return "openai"


def _endpoint(base_url: str, path: str) -> str:
    base = (base_url or "").strip().rstrip("/")
    if base.endswith("/v1") and path.startswith("/v1/"):
        return f"{base}{path[3:]}"
    return f"{base}{path}"


def _finalize_wire(
    base_url: str,
    path: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """统一收口出站请求：清洗孤立代理对，避免上游按 UTF-8 解码时报 400。"""
    return (
        sanitize_outbound_text(_endpoint(base_url, path)),
        ascii_safe_headers(sanitize_outbound_text(headers)),
        sanitize_outbound_text(payload),
    )


def _merge_auth_headers(
    headers: dict[str, str],
    *,
    auth_headers: dict[str, str] | None,
    auth_type: str,
    static_auth: dict[str, str] | None,
) -> dict[str, str]:
    """按鉴权模式统一收口请求头（三种协议共用，底层复用 http.apply_auth_headers）。

    - ``auth_headers`` 非 ``None``（含空字典）时以凭证提供器为准：非空字典合并
      真实凭证，空字典表示显式无鉴权（如 ``NoAuthProvider``）并清除冲突头；
    - ``auth_headers is None`` 才允许回退：仅 ``auth_type="api_key"`` 且有静态
      密钥时发送静态鉴权头；
    - ``none`` / ``oauth`` / 无静态密钥的 ``api_key`` 一律视为显式无鉴权，
      绝不把空 ``api_key`` 作为空鉴权头发送，也不残留自定义鉴权头。
    """
    if auth_headers is not None:
        effective = auth_headers
    elif auth_type == "api_key" and static_auth:
        effective = static_auth
    else:
        effective = {}
    return apply_auth_headers(headers, effective)


_VALID_JSON_ESCAPES = frozenset({'"', "\\", "/", "b", "f", "n", "r", "t"})
_CONTROL_ESCAPES = {
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def repair_json_text(text: str) -> str:
    """修复流式 / 最终 JSON 中常见的非法字符串字面量。

    覆盖两类模型高频错误：字符串内未转义的控制字符（换行、制表符等）与非法
    反斜杠转义（如 ``\\q``）。合法 JSON 原样返回；不做括号补全，避免把截断的
    工具参数“猜”成可执行参数。
    """
    repaired: list[str] = []
    in_string = False
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if not in_string:
            repaired.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue
        if char == '"':
            repaired.append(char)
            in_string = False
            index += 1
            continue
        if char == "\\":
            next_char = text[index + 1] if index + 1 < length else None
            if next_char is None:
                repaired.append("\\\\")
                index += 1
                continue
            if next_char == "u":
                digits = text[index + 2 : index + 6]
                if re.fullmatch(r"[0-9a-fA-F]{4}", digits):
                    repaired.append(f"\\u{digits}")
                    index += 6
                    continue
            if next_char in _VALID_JSON_ESCAPES:
                repaired.append(f"\\{next_char}")
                index += 2
                continue
            # 非法转义：补一个反斜杠，让原字符按字面量保留。
            repaired.append("\\\\")
            index += 1
            continue
        if ord(char) <= 0x1F:
            repaired.append(_CONTROL_ESCAPES.get(char, f"\\u{ord(char):04x}"))
            index += 1
            continue
        repaired.append(char)
        index += 1
    return "".join(repaired)


def parse_tool_call_arguments(raw: str) -> tuple[dict[str, Any], str]:
    """最终解析工具参数，返回 ``(arguments, arguments_error)``。

    先按原样解析；失败时对字符串字面量做一次修复再试。仍失败或结果不是 JSON
    对象时返回空参数与包含原文的可读错误，由循环层拒绝执行并回传模型自纠。
    空字符串视为“无参数”，不产生错误。
    """
    cleaned = (raw or "").strip()
    if not cleaned:
        return {}, ""
    parsed: Any
    parse_error: json.JSONDecodeError | None = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        parse_error = exc
        repaired = repair_json_text(cleaned)
        if repaired != cleaned:
            try:
                parsed = json.loads(repaired)
                parse_error = None
            except json.JSONDecodeError as repaired_exc:
                parse_error = repaired_exc
    if parse_error is not None:
        detail = f"{parse_error.msg} (line {parse_error.lineno} column {parse_error.colno})"
        return {}, f"{detail}\n\nReceived arguments:\n{raw}"
    if not isinstance(parsed, dict):
        return {}, f"Tool arguments must be a JSON object\n\nReceived arguments:\n{raw}"
    return parsed, ""


def _extract_xml_tool_calls(text: str) -> tuple[str, list[ToolCallBlock]]:
    """当网关未按结构化字段返回而直接输出 XML 工具标签时做兜底提取。"""
    if "<tool_call" not in text and "<invoke" not in text:
        return text, []
    calls: list[ToolCallBlock] = []
    for match in _XML_TOOL_CALL_RE.finditer(text):
        name = match.group(1).strip()
        body = match.group(2)
        args: dict[str, Any] = {}
        for pmatch in _XML_PARAM_RE.finditer(body):
            pname = pmatch.group(1).strip()
            pval = pmatch.group(2).strip()
            try:
                args[pname] = json.loads(pval)
            except json.JSONDecodeError:
                args[pname] = pval
        args_error = ""
        if not args:
            args, args_error = parse_tool_call_arguments(body)
        if name:
            calls.append(
                ToolCallBlock(
                    id=f"call_{uuid.uuid4().hex[:12]}",
                    name=name,
                    arguments=args,
                    raw_arguments=json.dumps(args, ensure_ascii=False),
                    arguments_error=args_error,
                )
            )
    cleaned = _XML_TOOL_CALL_RE.sub("", text).strip()
    return cleaned, calls


_ANTHROPIC_IMAGE_B64_LIMIT = 5 * 1024 * 1024


def _anthropic_image_source(img: ImageBlock) -> dict[str, Any]:
    """构造 Anthropic 图片块（复用 5 MB 单图上限校验）。"""
    if not img.data:
        raise AppError(400, "image_too_large", "图片编码数据为空")
    if len(img.data) > _ANTHROPIC_IMAGE_B64_LIMIT:
        raise AppError(
            400,
            "image_too_large",
            f"图片 {img.name or ''} 编码体积超过 Anthropic 5 MB 限制，请压缩或裁剪后再发送",
        )
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": img.mime_type,
            "data": img.data,
        },
    }


def _strip_cache_controls(blocks: list[dict[str, Any]]) -> None:
    """移除同条 Anthropic 消息内旧块上的 cache_control，确保合并后断点唯一且不超上限。"""
    for blk in blocks:
        if isinstance(blk, dict):
            blk.pop("cache_control", None)


def _to_anthropic_messages(
    messages: Sequence[LLMMessage],
    *,
    use_cache: bool = True,
    cache_control: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """把纯净 ``LLMMessage`` 列表转为 Anthropic Messages 格式（支持图片与缓存断点）。"""
    out: list[dict[str, Any]] = []
    # 缓存断点统一由调用方决定是否携带 ttl（审计 #18：1h 保留档）。
    control = dict(cache_control) if cache_control else {"type": "ephemeral"}
    # 错误工具结果的图片不能放进 tool_result.content，也不能紧跟一条新的 user
    # 消息（会与承载 tool_result 的 user 相邻、并拆断连续 tool_result）。因此先
    # 暂存，等本批全部 tool 消息输出完毕后合并进同一条 user 消息。
    pending_tool_images: list[dict[str, Any]] = []

    def _flush_pending_tool_images() -> None:
        if not pending_tool_images:
            return
        tail = list(pending_tool_images)
        pending_tool_images.clear()
        if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
            out[-1]["content"].extend(tail)
        else:
            out.append({"role": "user", "content": tail})

    for msg in messages:
        if msg.role != "tool":
            _flush_pending_tool_images()
        if msg.role == "user":
            user_blocks: list[dict[str, Any]] = []
            for img in msg.images:
                if not img.data:
                    continue
                user_blocks.append(_anthropic_image_source(img))
            if msg.content or not user_blocks:
                user_blocks.append({"type": "text", "text": msg.content or " "})
            if use_cache and msg.cache_breakpoint and user_blocks:
                user_blocks[-1]["cache_control"] = dict(control)
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                if use_cache and msg.cache_breakpoint:
                    _strip_cache_controls(out[-1]["content"])
                out[-1]["content"].extend(user_blocks)
            else:
                out.append({"role": "user", "content": user_blocks})
            continue

        if msg.role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.thinking_blocks:
                # Anthropic 要求 thinking/redacted_thinking 必须是 assistant 内容的
                # 最前缀。签名缺失的思考块要降级为文本，若按原顺序边遍历边追加，会
                # 出现“文本 -> thinking”的非法顺序；因此先收集全部原生 thinking
                # 块，再追加降级文本块（仍排在正文与 tool_use 之前）。
                thinking_prefix: list[dict[str, Any]] = []
                degraded_thinking: list[dict[str, Any]] = []
                for tb in msg.thinking_blocks:
                    if tb.redacted and tb.redacted_data:
                        # Anthropic redacted_thinking：不可读，只能带原始 data 原样回放。
                        thinking_prefix.append(
                            {"type": "redacted_thinking", "data": tb.redacted_data}
                        )
                    elif tb.signature:
                        # 只要有签名就必须按原生 thinking 块回放：部分网关会把
                        # 空文本 + signature 作为独立块下发（thinking=""）。
                        # 若这里要求 tb.thinking 非空，回放时签名凭证会被丢弃，
                        # 只剩其它块时还可能拼出空 assistant 消息。
                        thinking_prefix.append(
                            {
                                "type": "thinking",
                                "thinking": tb.thinking,
                                "signature": tb.signature,
                            }
                        )
                    elif tb.thinking:
                        degraded_thinking.append(
                            {
                                "type": "text",
                                "text": f"<thinking>\n{tb.thinking}\n</thinking>",
                            }
                        )
                blocks.extend(thinking_prefix)
                blocks.extend(degraded_thinking)
            elif msg.reasoning_content and msg.thinking_signature:
                blocks.append(
                    {
                        "type": "thinking",
                        "thinking": msg.reasoning_content,
                        "signature": msg.thinking_signature,
                    }
                )
            elif msg.reasoning_content:
                # 缺少原厂商签名（或切换同系列模型无签名）时降级为纯文本思维块保留语义。
                blocks.append(
                    {
                        "type": "text",
                        "text": f"<thinking>\n{msg.reasoning_content}\n</thinking>",
                    }
                )
            if msg.content:
                blocks.append({"type": "text", "text": msg.content})
            for call in msg.tool_calls:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.id,
                        "name": call.name,
                        "input": dict(call.arguments),
                    }
                )
            if not blocks:
                blocks.append({"type": "text", "text": " "})
            if out and out[-1]["role"] == "assistant" and isinstance(out[-1]["content"], list):
                existing = out[-1]["content"]
                # Anthropic 要求 thinking/redacted_thinking 只能位于 assistant 内容最前面；
                # 若前一条已包含 text/tool_use 等非 thinking 块，则将后续 thinking 降级为文本保留语义。
                has_non_thinking = any(
                    blk.get("type") not in {"thinking", "redacted_thinking"} for blk in existing
                )
                if has_non_thinking:
                    safe_blocks: list[dict[str, Any]] = []
                    for blk in blocks:
                        btype = blk.get("type")
                        if btype == "thinking":
                            # 空思考块降级为文本只会产生无意义的 <thinking>\n\n</thinking>，
                            # 直接跳过；仅保留确有文本的思维链。
                            thinking_text = str(blk.get("thinking") or "")
                            if thinking_text.strip():
                                safe_blocks.append(
                                    {
                                        "type": "text",
                                        "text": f"<thinking>\n{thinking_text}\n</thinking>",
                                    }
                                )
                        elif btype == "redacted_thinking":
                            continue
                        else:
                            safe_blocks.append(blk)
                    blocks = safe_blocks or [{"type": "text", "text": " "}]
                existing.extend(blocks)
                target_blocks = existing
            else:
                out.append({"role": "assistant", "content": blocks})
                target_blocks = blocks
            if use_cache and msg.cache_breakpoint:
                _strip_cache_controls(target_blocks)
                # Anthropic 禁止将 cache_control 打在 thinking / redacted_thinking 块上，倒序寻找最后一个非 thinking 块。
                for blk in reversed(target_blocks):
                    if blk.get("type") not in {"thinking", "redacted_thinking"}:
                        blk["cache_control"] = dict(control)
                        break
            continue

        if msg.role == "tool":
            result_content: list[dict[str, Any]] = []
            if msg.content:
                result_content.append({"type": "text", "text": msg.content})
            # Anthropic 错误工具结果内不允许图片块：拆出后暂存，待本批 tool_result
            # 全部写入同一条 user 消息再统一追加，避免相邻 user 与拆断 tool_result；
            # 成功结果则直接内联在 tool_result.content 中。
            trailing_images: tuple[ImageBlock, ...] = ()
            for img in msg.tool_images:
                if not img.data:
                    continue
                if msg.is_error:
                    trailing_images += (img,)
                else:
                    result_content.append(_anthropic_image_source(img))
            if not result_content:
                result_content.append({"type": "text", "text": " "})
            result_block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": msg.tool_call_id,
                "content": result_content,
            }
            if msg.is_error:
                result_block["is_error"] = True
            if use_cache and msg.cache_breakpoint:
                result_block["cache_control"] = dict(control)
            # Anthropic 要求 tool_result 必须落在 role="user" 内，连续工具结果自动合并。
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                if use_cache and msg.cache_breakpoint:
                    _strip_cache_controls(out[-1]["content"])
                out[-1]["content"].append(result_block)
            else:
                out.append({"role": "user", "content": [result_block]})
            if trailing_images:
                caption = f"工具 {msg.tool_name or msg.tool_call_id} 错误结果中的图片："
                pending_tool_images.append({"type": "text", "text": caption})
                pending_tool_images.extend(_anthropic_image_source(img) for img in trailing_images)

    _flush_pending_tool_images()

    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "继续"}]})

    return out


def _tool_call_arguments_for_replay(call: ToolCallBlock) -> str:
    """回放历史工具调用参数：以解析后的 ``arguments`` 为语义来源。

    ``raw_arguments`` 合法且与 ``arguments`` 语义一致时原样回放，保留模型原始
    输出（兼容对字节格式敏感的严格网关）；一旦 raw 被截断/非法，或人审与扩展
    改写了 ``arguments`` 导致二者不一致，则回放规范化后的 ``arguments``，
    确保历史中声明的调用参数与实际执行的参数一致，同时满足 OpenAI Chat /
    Responses 对 ``function.arguments`` 的严格 JSON 校验。
    """
    if not call.arguments_error and call.raw_arguments:
        try:
            parsed = json.loads(call.raw_arguments)
        except (TypeError, ValueError):
            parsed = None
        else:
            if parsed == call.arguments:
                return call.raw_arguments
    return json.dumps(call.arguments, ensure_ascii=False)


def _to_openai_messages(
    messages: Sequence[LLMMessage],
    *,
    system_prompt: str,
    requires_reasoning_content: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_prompt.strip():
        out.append({"role": "system", "content": system_prompt})
    # 并行工具调用时，图片必须等本批全部 role="tool" 消息输出完毕后再统一追加
    # 单条 user 消息；否则 tool(c1) -> user(image) -> tool(c2) 会破坏 OpenAI
    # “tool 消息紧跟 assistant 且连续”的硬约束，直接触发 HTTP 400。
    pending_tool_images: list[ImageBlock] = []

    def _flush_pending_tool_images() -> None:
        if not pending_tool_images:
            return
        parts: list[dict[str, Any]] = [{"type": "text", "text": "工具结果附带的图片："}]
        for img in pending_tool_images:
            if img.data:
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{img.data}"},
                    }
                )
        pending_tool_images.clear()
        out.append({"role": "user", "content": parts})

    for msg in messages:
        if msg.role != "tool":
            _flush_pending_tool_images()
        if msg.role == "user":
            if msg.images:
                parts: list[dict[str, Any]] = []
                if msg.content:
                    parts.append({"type": "text", "text": msg.content})
                for img in msg.images:
                    if img.data:
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{img.mime_type};base64,{img.data}"},
                            }
                        )
                out.append({"role": "user", "content": parts})
            else:
                out.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            if not msg.content and not msg.tool_calls:
                # 纯推理载荷（如仅 redacted_thinking）没有可编码的正文或工具调用，
                # content=None 的空 assistant 会被 OpenAI Chat 判为非法请求（400）。
                continue
            item: dict[str, Any] = {"role": "assistant", "content": msg.content or None}
            if msg.reasoning_content or (requires_reasoning_content and msg.tool_calls):
                item["reasoning_content"] = msg.reasoning_content or ""
            if msg.tool_calls:
                item["tool_calls"] = [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {
                            "name": c.name,
                            "arguments": _tool_call_arguments_for_replay(c),
                        },
                    }
                    for c in msg.tool_calls
                ]
            out.append(item)
        elif msg.role == "tool":
            has_images = any(bool(img.data) for img in msg.tool_images)
            tool_text = msg.content or (
                "(see attached image)" if has_images else "(no tool output)"
            )
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id,
                    "content": tool_text,
                }
            )
            # OpenAI Chat Completions 的 role="tool" 不接受图片：先暂存，等本批全部
            # tool 消息输出后再统一追加单条 user 消息承载图片，保证视觉模型仍能
            # 看到工具产出的图像且不破坏并行工具调用顺序。
            pending_tool_images.extend(img for img in msg.tool_images if img.data)

    _flush_pending_tool_images()
    return out


def _to_responses_input(messages: Sequence[LLMMessage]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "user":
            if msg.images:
                parts: list[dict[str, Any]] = []
                if msg.content:
                    parts.append({"type": "input_text", "text": msg.content})
                for img in msg.images:
                    if img.data:
                        parts.append(
                            {
                                "type": "input_image",
                                "image_url": f"data:{img.mime_type};base64,{img.data}",
                            }
                        )
                items.append({"role": "user", "content": parts})
            else:
                items.append({"role": "user", "content": msg.content})
        elif msg.role == "assistant":
            # 回放 Responses 加密推理项：必须位于同一轮的正文/工具调用之前。
            for tb in msg.thinking_blocks:
                if not tb.encrypted_content:
                    continue
                reasoning_item: dict[str, Any] = {
                    "type": "reasoning",
                    "encrypted_content": tb.encrypted_content,
                }
                if tb.reasoning_id:
                    reasoning_item["id"] = tb.reasoning_id
                summary_text = (tb.thinking or "").strip()
                # Responses 要求 reasoning 项显式携带 summary 字段；摘要为空时也必须
                # 下发 []，缺省字段会被上游按 400 拒绝。
                reasoning_item["summary"] = (
                    [{"type": "summary_text", "text": summary_text}] if summary_text else []
                )
                items.append(reasoning_item)
            if msg.content:
                items.append({"role": "assistant", "content": msg.content})
            for call in msg.tool_calls:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.name,
                        "arguments": _tool_call_arguments_for_replay(call),
                    }
                )
        elif msg.role == "tool":
            tool_images = [img for img in msg.tool_images if img.data]
            if tool_images:
                # Responses 的 function_call_output.output 支持内容数组，图片可直接内联。
                output: list[dict[str, Any]] = []
                if msg.content:
                    output.append({"type": "input_text", "text": msg.content})
                for img in tool_images:
                    output.append(
                        {
                            "type": "input_image",
                            "detail": "auto",
                            "image_url": f"data:{img.mime_type};base64,{img.data}",
                        }
                    )
            else:
                output = msg.content
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": msg.tool_call_id,
                    "output": output,
                }
            )
    return items


def _responses_reasoning_text(item: dict[str, Any]) -> str:
    """提取 Responses reasoning 项的可读文本（摘要优先，其次 reasoning_text）。"""
    parts: list[str] = []
    for summary in item.get("summary") or []:
        if isinstance(summary, dict) and summary.get("text"):
            parts.append(str(summary["text"]))
    if not parts:
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("text"):
                parts.append(str(part["text"]))
    return "".join(parts)


def _responses_thinking_blocks(
    items: Sequence[dict[str, Any]],
    fallback_text: str,
) -> list[ThinkingBlock]:
    """把 Responses reasoning 项重建为可持久化/回放的 ``ThinkingBlock``。"""
    texts = [_responses_reasoning_text(item) for item in items]
    if not any(texts) and fallback_text:
        # 流内只有增量摘要事件时，把已累计文本挂到首个推理项上。
        texts = [fallback_text, *([""] * (len(items) - 1))]
    blocks: list[ThinkingBlock] = []
    for item, text in zip(items, texts, strict=True):
        encrypted = str(item.get("encrypted_content") or "")
        if not text and not encrypted:
            continue
        blocks.append(
            ThinkingBlock(
                thinking=text,
                encrypted_content=encrypted,
                reasoning_id=str(item.get("id") or ""),
            )
        )
    if not blocks and fallback_text:
        blocks.append(ThinkingBlock(thinking=fallback_text))
    return blocks


_THINKING_BUDGETS: dict[str, int] = {
    "minimal": 1024,
    "low": 2048,
    "medium": 8192,
    "high": 16384,
    "xhigh": 24576,
    "max": 32768,
}

_CONTEXT_SAFETY_MARGIN = 4096


def estimate_messages_tokens(
    messages: Sequence[LLMMessage],
    *,
    system_prompt: str = "",
    tools: Sequence[dict[str, Any]] | None = None,
) -> int:
    """按字符数快速估算本轮请求输入 tokens（用于动态收紧 max_tokens）。"""
    chars = len(system_prompt or "")
    image_tokens = 0
    for msg in messages:
        chars += len(msg.content or "") + len(msg.reasoning_content or "")
        for img in (*msg.images, *msg.tool_images):
            if img.data:
                image_tokens += max(1024, min(4096, len(img.data) // 1024))
            else:
                image_tokens += 1024
        for call in msg.tool_calls:
            chars += len(call.name) + len(call.raw_arguments or "")
    if tools:
        chars += len(json.dumps(list(tools), ensure_ascii=False))
    return max(1, (chars + 3) // 4 + image_tokens)


def clamp_max_tokens_to_context(
    context_window: int,
    estimated_input_tokens: int,
    requested_max_tokens: int,
    *,
    safety_margin: int = _CONTEXT_SAFETY_MARGIN,
    min_tokens: int = 256,
) -> int:
    """按剩余上下文窗口动态裁剪 `max_tokens`，防止超窗报 400。

    显式传入的小正整数（如缓存预热 ``max_tokens=1``）按原值透传，
    不被 ``min_tokens`` 下限抬高；仅自动解析的上限受下限钳制。
    """
    explicit_small = (
        0 < requested_max_tokens < min_tokens
        and isinstance(requested_max_tokens, int)
        and not isinstance(requested_max_tokens, bool)
    )
    if context_window <= 0:
        return max(min_tokens, requested_max_tokens) if not explicit_small else requested_max_tokens
    available = context_window - max(0, estimated_input_tokens) - max(0, safety_margin)
    if available <= 0:
        return min(requested_max_tokens, min_tokens)
    if explicit_small:
        return requested_max_tokens
    return min(requested_max_tokens, max(min_tokens, available))


def _resolve_thinking_budget(config: AIConfig, level: str) -> int:
    custom_map = getattr(config, "thinking_budgets", None) or {}
    val = custom_map.get(level)
    if isinstance(val, int) and val > 0:
        return max(1024, val)
    return max(1024, _THINKING_BUDGETS.get(level, 8192))


def _mapped_thinking_value(
    capabilities: ModelCapabilities | None,
    level: str,
) -> tuple[str | None, bool]:
    """按模型 `thinking_level_map` 把统一档位映射为上游枚举，同时返回是否允许关闭思考。"""
    level_map = getattr(capabilities, "thinking_level_map", None) if capabilities else None
    if level_map is None:
        return (None if level == "off" else level), True
    off_allowed = level_map.get("off") is not None
    if level not in level_map:
        return (None if level == "off" else level), off_allowed
    return level_map[level], off_allowed


def _anthropic_cache_control(
    config: AIConfig,
    capabilities: ModelCapabilities | None,
) -> dict[str, str]:
    """构造 Anthropic 缓存断点。

    只有显式选择 ``long`` 保留档、目标为官方 Anthropic 端点且模型目录确实
    声明了 1h TTL 时才下发 ``ttl="1h"``；第三方兼容代理与默认档位保持 5 分钟
    缓存，避免未知字段/计费口径（审计 #11/#18、R4-P0-4）。
    """
    control: dict[str, str] = {"type": "ephemeral"}
    ttl = resolve_anthropic_cache_ttl(
        retention=getattr(config, "llm_cache_retention", "short"),
        base_url=getattr(config, "llm_base_url", ""),
        prompt_cache_ttl_long_s=(
            capabilities.prompt_cache_ttl_long_s if capabilities is not None else 0
        ),
    )
    if ttl:
        control["ttl"] = ttl
    return control


def build_wire_request(
    *,
    protocol: str,
    config: AIConfig,
    model: str,
    messages: Sequence[LLMMessage],
    system_prompt: str,
    tools: Sequence[dict[str, Any]] | None = None,
    tool_choice: str | None = "auto",
    temperature: float | None = None,
    max_tokens: int | None = None,
    auth_headers: dict[str, str] | None = None,
    capabilities: ModelCapabilities | None = None,
    stream: bool = True,
    thinking_level: str | None = None,
    output_constraint: OutputConstraint | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """构造完整的 HTTP 请求三元组 ``(url, headers, payload)``。"""
    proto = _normalize_protocol(protocol)
    constraint_extra: dict[str, Any] = {}
    fallback_hint = ""
    if output_constraint is not None:
        constraint_extra, fallback_hint = build_constraint_payload(proto, output_constraint)
    if fallback_hint:
        system_prompt = (
            f"{system_prompt.rstrip()}\n\n{fallback_hint}"
            if system_prompt.strip()
            else fallback_hint
        )
    preset = get_llm_provider(config.llm_provider)
    extra_body = dict(preset.extra_body) if preset is not None else {}
    preset_headers = dict(preset.headers) if preset is not None else {}
    # 用户自定义请求头（全局 + provider/profile 级）；鉴权头始终最后合并。
    user_headers = resolve_custom_headers(config)
    compat = preset.compat if preset is not None else None
    effective_temp = (
        None if (capabilities is not None and capabilities.is_reasoning_model) else temperature
    )
    use_cache = bool(capabilities is not None and capabilities.supports_prompt_cache)
    raw_thinking = thinking_level if thinking_level is not None else config.llm_thinking_level
    if capabilities is not None:
        clamped_thinking = clamp_thinking_level(capabilities, raw_thinking)
        # 缓存预热以 max_tokens=1 重放：调用方显式要求关闭思考时，不因模型不支持
        # off 而被 clamp_thinking_level 抬到最低推理档（会额外烧推理额度，且与
        # 真实请求档位不一致）。预热策略层还会对无法对齐的模型整体跳过预热。
        # 注意：这里是按 max_tokens=1 识别预热的启发式；若未来真实请求也可能
        # 合法使用 1 token，调用侧必须显式传入“预热”标记来区分，不能依赖该值。
        if (
            max_tokens == 1
            and normalize_thinking_level(raw_thinking) == "off"
            and clamped_thinking != "off"
        ):
            clamped_thinking = "off"
    else:
        clamped_thinking = "off"
    mapped_thinking, off_allowed = _mapped_thinking_value(capabilities, clamped_thinking)
    # 统一解析本次请求实际生效的推理档位：clamped 为 off 但模型无法关闭思考时，
    # mapped_thinking 仍可能是具体档位（如 low/minimal），必须按“已开启推理”处理。
    reasoning_effort: str | None = None
    if isinstance(mapped_thinking, str) and mapped_thinking.strip():
        reasoning_effort = mapped_thinking.strip()
    elif clamped_thinking != "off":
        reasoning_effort = clamped_thinking

    if proto in {"gemini", "vertex"}:
        effective_budget = (
            _resolve_thinking_budget(config, clamped_thinking)
            if clamped_thinking != "off"
            else None
        )
        raw_headers = merge_headers(preset_headers, user_headers)
        static_key = (config.llm_api_key or "").strip()
        auth_type = (getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
        resolved_auth = auth_headers
        if resolved_auth is None and auth_type != "api_key":
            resolved_auth = {}
        return build_gemini_wire(
            is_vertex=(proto == "vertex"),
            base_url=config.llm_base_url,
            api_key=static_key if auth_type == "api_key" else "",
            model=model,
            messages=messages,
            system_prompt=system_prompt,
            temperature=effective_temp,
            max_tokens=max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra_body=extra_body,
            auth_headers=resolved_auth,
            custom_headers=raw_headers,
            thinking_level=clamped_thinking,
            thinking_budget=effective_budget,
            constraint_extra=constraint_extra,
        )

    if proto == "bedrock":
        raw_headers = merge_headers(preset_headers, user_headers)
        static_key = (config.llm_api_key or "").strip()
        auth_type = (getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
        resolved_auth = auth_headers
        if resolved_auth is None and auth_type != "api_key":
            resolved_auth = {}
        return build_bedrock_wire(
            base_url=config.llm_base_url,
            api_key=static_key if auth_type == "api_key" else "",
            model=model,
            messages=messages,
            system_prompt=system_prompt,
            temperature=effective_temp,
            max_tokens=max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra_body=extra_body,
            auth_headers=resolved_auth,
            custom_headers=raw_headers,
        )

    if proto == "anthropic":
        effective_max_tokens = max_tokens or 8192
        use_adaptive = bool(
            (compat is not None and compat.force_adaptive_thinking)
            or (capabilities is not None and capabilities.supports_adaptive_thinking)
        )
        cache_control = _anthropic_cache_control(config, capabilities) if use_cache else None
        payload: dict[str, Any] = {
            "model": model,
            "messages": _to_anthropic_messages(
                messages,
                use_cache=use_cache,
                cache_control=cache_control,
            ),
            "max_tokens": effective_max_tokens,
            "stream": stream,
        }
        if clamped_thinking != "off":
            if use_adaptive:
                effort = mapped_thinking or (
                    "low" if clamped_thinking == "minimal" else clamped_thinking
                )
                payload["thinking"] = {"type": "adaptive"}
                payload["output_config"] = {"effort": effort}
                effective_temp = None
            else:
                raw_budget = _resolve_thinking_budget(config, clamped_thinking)
                if max_tokens is None:
                    # 调用方未预裁剪 max_tokens 时，按剩余上下文窗口上限安全容纳自定义预算。
                    est_in = estimate_messages_tokens(
                        messages, system_prompt=system_prompt, tools=tools
                    )
                    ctx_win = capabilities.context_window if capabilities is not None else 200_000
                    avail = max(1024, ctx_win - est_in)
                    effective_max_tokens = min(avail, max(effective_max_tokens, raw_budget + 1024))
                    payload["max_tokens"] = effective_max_tokens
                # 严禁反向撑大已裁剪的 effective_max_tokens，以免在长对话击穿 context_window 触发 400
                budget = min(raw_budget, max(0, effective_max_tokens - 256))
                if budget >= 1024:
                    payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
                    effective_temp = None
        elif (
            (capabilities is None or capabilities.is_reasoning_model)
            and off_allowed
            and use_adaptive
        ):
            payload["thinking"] = {"type": "disabled"}
        if system_prompt.strip():
            if use_cache:
                payload["system"] = [
                    {
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": dict(cache_control or {"type": "ephemeral"}),
                    }
                ]
            else:
                payload["system"] = system_prompt
        if effective_temp is not None:
            payload["temperature"] = effective_temp
        if tools:
            ant_tools = [
                {
                    "name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "input_schema": t["function"].get("parameters") or {"type": "object"},
                }
                for t in tools
            ]
            # 工具定义末尾打上第二个缓存断点，稳定复用系统提示 + 工具集合前缀。
            if use_cache and ant_tools:
                ant_tools[-1]["cache_control"] = dict(cache_control or {"type": "ephemeral"})
            payload["tools"] = ant_tools
            if tool_choice is not None and tool_choice != "auto":
                if tool_choice == "none":
                    payload["tool_choice"] = {"type": "none"}
                elif tool_choice == "required":
                    payload["tool_choice"] = {"type": "any"}
                else:
                    payload["tool_choice"] = {"type": "auto"}
        payload.update(extra_body)
        if isinstance(constraint_extra.get("output_config"), dict) and isinstance(
            payload.get("output_config"), dict
        ):
            payload["output_config"] = {
                **payload["output_config"],
                **constraint_extra["output_config"],
            }
        elif "output_config" in constraint_extra:
            payload["output_config"] = constraint_extra["output_config"]
        headers = merge_headers(
            preset_headers,
            {"anthropic-version": _ANTHROPIC_VERSION, "content-type": "application/json"},
            user_headers,
        )
        auth_type = (getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
        static_key = (config.llm_api_key or "").strip()
        # 配置鉴权最终收口：清理冲突的自定义鉴权头后，凭证头仍然最高优先。
        headers = _merge_auth_headers(
            headers,
            auth_headers=auth_headers,
            auth_type=auth_type,
            static_auth={"x-api-key": static_key} if static_key else None,
        )
        # 1h 缓存 beta 仅 Anthropic 官方端点支持；第三方兼容代理加上未知 beta
        # 反而可能直接报错，因此只在确实下发 ttl="1h" 且域名为官方时追加。
        if payload_uses_cache_ttl(payload) and is_official_anthropic_endpoint(config.llm_base_url):
            headers = append_anthropic_beta(headers, ANTHROPIC_EXTENDED_CACHE_TTL_BETA)
        return _finalize_wire(config.llm_base_url, "/v1/messages", headers, payload)

    if proto == "responses":
        payload = {
            "model": model,
            "input": _to_responses_input(messages),
            "stream": stream,
            # 本应用始终无状态回放历史：必须显式关闭服务端存储，推理上下文
            # 全靠 reasoning 项的 encrypted_content 回传，避免静默丢失。
            "store": False,
        }
        if clamped_thinking != "off":
            # 请求加密推理载荷并索取摘要：无状态（store=false）下必须回放
            # encrypted_content，否则多轮工具调用的推理上下文会丢失。
            payload["reasoning"] = {
                "effort": reasoning_effort or clamped_thinking,
                "summary": "auto",
            }
        elif isinstance(mapped_thinking, str):
            reasoning_cfg: dict[str, Any] = {"effort": mapped_thinking}
            if mapped_thinking.strip().lower() != "none":
                # 不可关闭思考的模型即使请求 off 仍会开启推理，同样必须索取摘要，
                # 保证 reasoning 项始终携带 summary 字段（S3-P0-2）。
                reasoning_cfg["summary"] = "auto"
            payload["reasoning"] = reasoning_cfg
        # 只要推理处于开启状态（含“不可关闭思考”的模型）就统一索取加密推理项；
        # mapped_thinking == "none" 或 None 表示上游明确关闭/不支持，保持不请求。
        if reasoning_effort and reasoning_effort.lower() != "none":
            payload["include"] = ["reasoning.encrypted_content"]
        if system_prompt.strip():
            payload["instructions"] = system_prompt
        if effective_temp is not None:
            payload["temperature"] = effective_temp
        if max_tokens is not None:
            payload["max_output_tokens"] = max_tokens
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": t["function"]["name"],
                    "description": t["function"].get("description", ""),
                    "parameters": t["function"].get("parameters") or {"type": "object"},
                }
                for t in tools
            ]
            if tool_choice is not None and tool_choice != "auto":
                payload["tool_choice"] = tool_choice
        payload.update(extra_body)
        if "text" in constraint_extra:
            payload["text"] = constraint_extra["text"]
        headers = merge_headers(
            preset_headers,
            {"content-type": "application/json"},
            user_headers,
        )
        auth_type = (getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
        static_key = (config.llm_api_key or "").strip()
        headers = _merge_auth_headers(
            headers,
            auth_headers=auth_headers,
            auth_type=auth_type,
            static_auth={"Authorization": f"Bearer {static_key}"} if static_key else None,
        )
        return _finalize_wire(config.llm_base_url, "/v1/responses", headers, payload)

    # 默认 OpenAI Chat Completions 协议（结合 compat 声明式差异参数）
    thinking_fmt = compat.thinking_format if compat is not None else "openai"
    supports_effort = compat.supports_reasoning_effort if compat is not None else True
    requires_reasoning_content = bool(
        compat.requires_reasoning_content if compat is not None else False
    )
    max_tokens_field = compat.max_tokens_field if compat is not None else "max_tokens"
    payload = {
        "model": model,
        "messages": _to_openai_messages(
            messages,
            system_prompt=system_prompt,
            requires_reasoning_content=requires_reasoning_content,
        ),
        "stream": stream,
    }
    if clamped_thinking != "off":
        effort_val = mapped_thinking or clamped_thinking
        if thinking_fmt == "openrouter":
            payload["reasoning"] = {"effort": effort_val}
        elif thinking_fmt == "zai":
            payload["thinking"] = {"type": "enabled", "clear_thinking": False}
            if supports_effort:
                payload["reasoning_effort"] = effort_val
        elif thinking_fmt == "qwen":
            payload["enable_thinking"] = True
        elif thinking_fmt == "together":
            payload["reasoning"] = {"enabled": True}
            if supports_effort:
                payload["reasoning_effort"] = effort_val
        elif supports_effort:
            payload["reasoning_effort"] = effort_val
    else:
        if thinking_fmt == "zai" and off_allowed:
            payload["thinking"] = {"type": "disabled"}
        elif thinking_fmt == "openrouter" and isinstance(mapped_thinking, str):
            payload["reasoning"] = {"effort": mapped_thinking}
        elif supports_effort and isinstance(mapped_thinking, str):
            payload["reasoning_effort"] = mapped_thinking
    if stream:
        payload["stream_options"] = {"include_usage": True}
    if effective_temp is not None:
        payload["temperature"] = effective_temp
    if max_tokens is not None:
        effective_max_field = (
            "max_completion_tokens"
            if (proto == "azure" and capabilities is not None and capabilities.is_reasoning_model)
            else max_tokens_field
        )
        payload[effective_max_field] = max_tokens
    if tools:
        payload["tools"] = list(tools)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
    payload.update(extra_body)
    for key in ("response_format", "grammar", "guided_regex"):
        if key in constraint_extra:
            payload[key] = constraint_extra[key]
    if clamped_thinking != "off" and "enable_thinking" in payload:
        payload["enable_thinking"] = True
    headers = merge_headers(
        preset_headers,
        {"content-type": "application/json"},
        user_headers,
    )
    auth_type = (getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
    static_key = (config.llm_api_key or "").strip()
    if proto == "azure":
        api_version = str(
            payload.pop("api_version", DEFAULT_AZURE_API_VERSION) or DEFAULT_AZURE_API_VERSION
        )
        headers = _merge_auth_headers(
            headers,
            auth_headers=auth_headers,
            auth_type=auth_type,
            static_auth=build_azure_auth_headers(static_key) or None,
        )
        return (
            sanitize_outbound_text(
                build_azure_url(config.llm_base_url, model, api_version=api_version)
            ),
            ascii_safe_headers(sanitize_outbound_text(headers)),
            sanitize_outbound_text(payload),
        )
    headers = _merge_auth_headers(
        headers,
        auth_headers=auth_headers,
        auth_type=auth_type,
        static_auth={"Authorization": f"Bearer {static_key}"} if static_key else None,
    )
    return _finalize_wire(config.llm_base_url, "/v1/chat/completions", headers, payload)


class ModelProvider(ABC):
    """统一模型流式传输抽象接口（测试与运行时共用同一协议）。"""

    @property
    def configured(self) -> bool:
        return True

    def context_window(self, role: str | None = None) -> int:
        return 128_000

    def max_output_tokens(self, role: str | None = None) -> int:
        """本次请求实际可用的输出 Token 上限；0 表示 provider 未提供能力画像。"""
        return 0

    def model_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> str:
        """返回指定角色/请求原因对应的物理模型标识。"""
        del reason, session_id, round_index
        cfg = getattr(self, "config", None)
        return str(getattr(cfg, "llm_model", "") or "")

    def route_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> tuple[str, dict[str, Any]]:
        """解析模型并返回路由元数据 ``(model, metadata)``。"""
        kwargs: dict[str, Any] = {
            "reason": reason,
            "session_id": session_id,
            "round_index": round_index,
        }
        try:
            params = inspect.signature(self.model_for).parameters
            if not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs = {k: v for k, v in kwargs.items() if k in params}
        except (TypeError, ValueError):
            pass
        return self.model_for(role, **kwargs), {}

    def capabilities_for(
        self, role: str | None = None, *, model: str | None = None
    ) -> ModelCapabilities | None:
        """返回指定角色（或显式模型）的能力画像；基类默认返回 ``None`` 避免覆盖调用方视觉能力。"""
        del role, model
        return None

    @abstractmethod
    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
        thinking_level: str | None = None,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> AsyncIterator[StreamEvent]:
        """流式产出 ``StreamEvent``，并在结束时产出一个 ``StreamEnd`` 或 ``StreamError``。"""
        if False:  # pragma: no cover
            yield StreamStart()


class HttpModelProvider(ModelProvider):
    """基于全局连接池与 ``AIConfig`` 的默认 HTTP 流式模型传输实现。"""

    def __init__(self, config: AIConfig | None = None) -> None:
        self._explicit_config = config

    @property
    def config(self) -> AIConfig:
        return self._explicit_config if self._explicit_config is not None else current_ai_config()

    @property
    def configured(self) -> bool:
        return self.config.llm_configured

    def model_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> str:
        """解析角色/请求原因对应的物理模型（旧签名保持不变）。"""
        return model_for_config(
            self.config,
            role,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
        )

    def route_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> tuple[str, dict[str, Any]]:
        """解析模型并返回路由元数据 ``(model, metadata)``。"""
        return route_for_config(
            self.config,
            role,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
        )

    @staticmethod
    def _resolved_max_output_tokens(
        cfg: AIConfig,
        model: str,
        caps: ModelCapabilities,
        explicit: int | None = None,
    ) -> int:
        """与 ``stream`` 请求一致的输出上限解析（含运行时 cfg 的 min 钳制）。

        显式传入的小正整数（如缓存预热 ``max_tokens=1``）按原值透传，
        不被 ``64`` 下限抬高，避免后台刷新产生多余生成与计费失真。
        """
        explicit_value = (
            int(explicit) if isinstance(explicit, int) and not isinstance(explicit, bool) else None
        )
        if explicit_value is not None and 0 < explicit_value < 64:
            return explicit_value
        resolved = (
            explicit_value
            if explicit_value is not None
            else max(cfg.llm_max_tokens, caps.max_output_tokens)
        )
        if cfg.llm_max_output_tokens and model == cfg.llm_model:
            resolved = min(resolved, cfg.llm_max_output_tokens)
        return max(64, int(resolved))

    def max_output_tokens(self, role: str | None = None) -> int:
        """返回与 ``stream`` 实际发送的 ``max_tokens`` 一致的上限。"""
        return self._resolved_max_output_tokens(
            self.config,
            self.model_for(role),
            self.capabilities_for(role),
        )

    def capabilities_for(
        self, role: str | None = None, *, model: str | None = None
    ) -> ModelCapabilities:
        from app.ai.model_directory import (
            extract_authoritative_live_limits,
            get_cached_live_models,
        )

        cfg = self.config
        target_model = model or self.model_for(role)
        is_primary_model = target_model == cfg.llm_model
        cached = get_cached_live_models()
        profile_key = getattr(cfg, "llm_profile_id", "") or cfg.llm_provider
        items = cached.get(profile_key) or cached.get(cfg.llm_provider) or []
        live_meta = next(
            (item for item in items if str(item.get("model_id") or "") == target_model),
            {},
        )
        live_ctx, live_max_out = extract_authoritative_live_limits(live_meta)
        live_reasoning = live_meta.get("is_reasoning")
        live_thinking_map = live_meta.get("thinking_level_map")
        live_mods = live_meta.get("input_modalities")
        live_pricing = live_meta.get("pricing")
        live_ttl_short = live_meta.get("prompt_cache_ttl_short_s")
        live_ttl_long = live_meta.get("prompt_cache_ttl_long_s")
        preset = get_llm_provider(cfg.llm_provider)
        pm = next(
            (p for p in (preset.models if preset else ()) if p.id == target_model),
            None,
        )
        return resolve_capabilities(
            target_model,
            provider=cfg.llm_provider,
            protocol=cfg.llm_protocol,
            catalog_context=(
                (cfg.llm_context_tokens if is_primary_model else None)
                or (live_ctx if isinstance(live_ctx, int) and live_ctx > 0 else None)
                or (pm.context_tokens if pm and pm.context_tokens > 0 else None)
            ),
            catalog_max_output=(
                (cfg.llm_max_output_tokens if is_primary_model else None)
                or (live_max_out if isinstance(live_max_out, int) and live_max_out > 0 else None)
                or (pm.max_output_tokens if pm and pm.max_output_tokens > 0 else None)
            ),
            catalog_reasoning=(
                live_reasoning
                if isinstance(live_reasoning, bool)
                else (pm.reasoning if pm is not None else None)
            ),
            catalog_thinking_level_map=(
                live_thinking_map
                if isinstance(live_thinking_map, dict)
                else (pm.thinking_level_map if pm is not None else None)
            ),
            catalog_input_modalities=(
                live_mods
                if isinstance(live_mods, list)
                else (pm.input_modalities if pm is not None else None)
            ),
            catalog_pricing=(
                live_pricing
                if isinstance(live_pricing, dict)
                else (pm.pricing if pm is not None else None)
            ),
            catalog_adaptive_thinking=(pm.adaptive_thinking if pm is not None else None),
            catalog_prompt_cache_ttl_short_s=(
                live_ttl_short
                if isinstance(live_ttl_short, int) and live_ttl_short > 0
                else (pm.prompt_cache_ttl_short_s if pm is not None else None)
            ),
            catalog_prompt_cache_ttl_long_s=(
                live_ttl_long
                if isinstance(live_ttl_long, int) and live_ttl_long > 0
                else (pm.prompt_cache_ttl_long_s if pm is not None else None)
            ),
        )

    def context_window(self, role: str | None = None) -> int:
        return self.capabilities_for(role).context_window

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
        thinking_level: str | None = None,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
        output_constraint: OutputConstraint | None = None,
        model_override: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        cfg = self.config
        if not cfg.llm_configured:
            yield StreamError(error="No LLM API key is configured", retryable=False)
            return

        explicit_model = str(model_override or "").strip()
        if explicit_model:
            model = explicit_model
            route_metadata = {
                "route_reason": (reason or "").strip().lower() if reason else "",
                "routed_model": model,
                "fallback_used": False,
            }
        else:
            model, route_metadata = self.route_for(
                role,
                reason=reason,
                session_id=session_id,
                round_index=round_index,
            )
            model = pin_route(route_metadata, session_id=session_id, round_index=round_index)
        caps = self.capabilities_for(role, model=model)
        proto = _normalize_protocol(cfg.llm_protocol)
        resolved_max_tokens = self._resolved_max_output_tokens(cfg, model, caps, max_tokens)
        # 按剩余上下文窗口动态裁剪输出上限，避免长对话请求超窗。
        est_input = estimate_messages_tokens(messages, system_prompt=system_prompt, tools=tools)
        resolved_max_tokens = clamp_max_tokens_to_context(
            caps.context_window,
            est_input,
            resolved_max_tokens,
        )

        try:
            auth_headers = await resolve_credential_provider(cfg).get_headers(proto)
            url, headers, payload = build_wire_request(
                protocol=proto,
                config=cfg,
                model=model,
                messages=messages,
                system_prompt=system_prompt,
                tools=tools,
                tool_choice=tool_choice,
                temperature=cfg.llm_temperature if temperature is None else temperature,
                max_tokens=resolved_max_tokens,
                auth_headers=auth_headers,
                capabilities=caps,
                stream=True,
                thinking_level=thinking_level,
                output_constraint=output_constraint,
            )
        except (AppError, ValueError) as exc:
            err_text = exc.message if isinstance(exc, AppError) else str(exc)
            err_status = exc.status_code if isinstance(exc, AppError) else 400
            yield StreamError(
                error=err_text,
                retryable=False,
                status_code=err_status,
            )
            return

        if abort_event is not None and abort_event.is_set():
            # 请求发起前已中断：直接返回 aborted 的 StreamEnd，不产生网络请求。
            aborted_metadata: dict[str, Any] = {
                "provider": cfg.llm_provider,
                "model": model,
                "protocol": proto,
                "stop_reason": "aborted",
            }
            if route_metadata:
                aborted_metadata.update(
                    {
                        "route_reason": route_metadata.get("route_reason", ""),
                        "routed_model": route_metadata.get("routed_model", ""),
                        "fallback_used": bool(route_metadata.get("fallback_used", False)),
                    }
                )
                if route_metadata.get("route_rejected"):
                    aborted_metadata["route_rejected"] = True
                    aborted_metadata["rejected_model"] = route_metadata.get("rejected_model", "")
                    aborted_metadata["route_rejection_reason"] = route_metadata.get(
                        "route_rejection_reason", ""
                    )
            yield StreamEnd(
                message=AgentMessage.assistant(metadata=aborted_metadata),
                usage=Usage(),
                stop_reason="aborted",
                model=model,
            )
            return
        # 传输层不做内部 sleep 重试：统一交给会话循环执行可中断、可观测的
        # turn 级自动重试（含 mid-stream 断流的整轮重跑）。
        try:
            client = get_http_client()
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:800]
                    error_text = f"LLM HTTP {response.status_code}: {body}"
                    retryable = is_retryable_provider_error(error_text, response.status_code)
                    record_route_outcome(
                        cfg,
                        reason=reason,
                        session_id=session_id,
                        success=False,
                        retryable=retryable,
                    )
                    yield StreamError(
                        error=error_text,
                        retryable=retryable,
                        status_code=response.status_code,
                        retry_after_s=parse_retry_after_s(response),
                    )
                    return

                yield StreamStart(model=model)
                saw_stream_error = False
                failure_recorded = False
                async for ev in self._consume_sse_stream(
                    response,
                    proto=proto,
                    provider=cfg.llm_provider,
                    model=model,
                    abort_event=abort_event,
                    idle_timeout_s=float(getattr(cfg, "llm_stream_idle_timeout_s", 0.0) or 0.0),
                    route_metadata=route_metadata,
                ):
                    if isinstance(ev, StreamError):
                        saw_stream_error = True
                        if ev.retryable and not failure_recorded:
                            failure_recorded = True
                            record_route_outcome(
                                cfg,
                                reason=reason,
                                session_id=session_id,
                                success=False,
                                retryable=True,
                            )
                    elif (
                        isinstance(ev, StreamEnd)
                        and not saw_stream_error
                        and (ev.stop_reason or "stop") not in {"error", "aborted"}
                    ):
                        # 仅当流完整正常结束（未出错且未中断）才清理/升级路由状态。
                        record_route_outcome(
                            cfg,
                            reason=reason,
                            session_id=session_id,
                            success=True,
                            fallback_used=bool(route_metadata.get("fallback_used", False)),
                        )
                        if (
                            (reason or "").strip().lower() == "retry"
                            and getattr(cfg, "upgrade_on_success", False)
                            and route_metadata.get("fallback_used")
                        ):
                            route_metadata["upgraded_on_success"] = True
                            ev.message.metadata["upgraded_on_success"] = True
                    yield ev
                return
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            # httpx 异常文案可能内嵌代理 URL（含账号密码），日志与用户提示都必须先脱敏。
            detail = redact_url_credentials(str(exc))
            logger.warning("LLM transport error: %s", detail)
            record_route_outcome(
                cfg,
                reason=reason,
                session_id=session_id,
                success=False,
                retryable=True,
            )
            yield StreamError(error=f"LLM transport error: {detail}", retryable=True)
            return
        except AppError as exc:
            yield StreamError(error=exc.message, retryable=False)
            return

    async def _consume_sse_stream(
        self,
        response: httpx.Response,
        *,
        proto: str,
        provider: str = "",
        model: str,
        abort_event: asyncio.Event | None,
        idle_timeout_s: float = 0.0,
        route_metadata: dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        if proto in {"gemini", "vertex", "bedrock"}:
            async for ev in consume_native_stream(
                response,
                proto=proto,
                provider=provider,
                model=model,
                abort_event=abort_event,
                idle_timeout_s=idle_timeout_s,
                route_metadata=route_metadata,
            ):
                yield ev
            return

        text_parts: list[str] = []
        thinking_parts: list[str] = []
        thinking_sigs: list[str] = []
        ant_thinking_blocks: dict[int, dict[str, list[str]]] = {}
        ant_redacted_blocks: dict[int, str] = {}
        resp_reasoning_items: list[dict[str, Any]] = []
        tool_buffers: dict[int, dict[str, Any]] = {}
        ant_index_to_call: dict[int, int] = {}
        resp_item_to_idx: dict[str, int] = {}
        resp_output_to_idx: dict[int, int] = {}
        resp_call_seq = 0
        usage = Usage()
        seen_service_tier = ""
        stop_reason = "stop"
        resolved_model = model

        # 统一走 http.iter_sse_lines：空闲超时与显式关闭行迭代器都由其
        # try/finally 保证（正常结束、异常、取消均释放底层连接）。
        async for raw_line in iter_sse_lines(response, idle_timeout_s=idle_timeout_s):
            if abort_event is not None and abort_event.is_set():
                stop_reason = "aborted"
                break
            if not raw_line or not raw_line.startswith("data:"):
                continue
            data_str = raw_line[5:].strip()
            if not data_str or data_str == "[DONE]":
                if data_str == "[DONE]":
                    break
                continue
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue

            if chunk.get("model"):
                resolved_model = str(chunk["model"])

            if proto == "anthropic":
                ev_type = str(chunk.get("type") or "")
                if ev_type == "message_start":
                    msg_obj = chunk.get("message") or {}
                    if msg_obj.get("model"):
                        resolved_model = str(msg_obj["model"])
                    u = msg_obj.get("usage") or {}
                    cache_creation = u.get("cache_creation") or {}
                    usage = Usage(
                        input_tokens=int(u.get("input_tokens") or 0),
                        output_tokens=int(u.get("output_tokens") or 0),
                        cache_read_tokens=int(u.get("cache_read_input_tokens") or 0),
                        cache_write_tokens=int(u.get("cache_creation_input_tokens") or 0),
                        # 1h 缓存写是 cache_creation_input_tokens 的子集，单独拆出按 2× 计价。
                        cache_write_1h_tokens=int(
                            (cache_creation or {}).get("ephemeral_1h_input_tokens") or 0
                        ),
                        # Anthropic 若回传 service_tier（message 顶层或 usage 内）一并解析。
                        service_tier=str(
                            msg_obj.get("service_tier") or u.get("service_tier") or ""
                        ),
                    )
                elif ev_type == "content_block_start":
                    idx = int(chunk.get("index") or 0)
                    cb = chunk.get("content_block") or {}
                    cb_type = cb.get("type")
                    if cb_type == "thinking":
                        # content_block_start 可能直接携带初始 thinking/signature
                        # （部分网关不拆成 delta），必须并入缓冲区，否则首段内容丢失。
                        tb = ant_thinking_blocks.setdefault(idx, {"thinking": [], "sig": []})
                        initial_thinking = str(cb.get("thinking") or "")
                        initial_signature = str(cb.get("signature") or "")
                        if initial_thinking:
                            tb["thinking"].append(initial_thinking)
                            thinking_parts.append(initial_thinking)
                            yield ThinkingDelta(delta=initial_thinking)
                        if initial_signature:
                            tb["sig"].append(initial_signature)
                            thinking_sigs.append(initial_signature)
                    elif cb_type == "text":
                        # text 块同样可能带初始正文；另有个别兼容网关把签名挂在
                        # text 块起始事件上，单独留存为“空文本 + 签名”的思考块。
                        initial_text = str(cb.get("text") or "")
                        if initial_text:
                            text_parts.append(initial_text)
                            yield TextDelta(delta=initial_text)
                        initial_signature = str(cb.get("signature") or "")
                        if initial_signature:
                            tb = ant_thinking_blocks.setdefault(idx, {"thinking": [], "sig": []})
                            tb["sig"].append(initial_signature)
                            thinking_sigs.append(initial_signature)
                    elif cb_type == "redacted_thinking":
                        # 不可读的加密思考块：data 一次性给全，直接原样留存。
                        redacted_data = str(cb.get("data") or "")
                        if redacted_data:
                            ant_redacted_blocks[idx] = redacted_data
                    elif cb_type == "tool_use":
                        call_idx = len(tool_buffers)
                        ant_index_to_call[idx] = call_idx
                        call_id = str(cb.get("id") or f"call_{uuid.uuid4().hex[:10]}")
                        call_name = str(cb.get("name") or "")
                        initial_input = cb.get("input")
                        tool_buffers[call_idx] = {
                            "id": call_id,
                            "name": call_name,
                            "args": "",
                            "initial_input": (
                                json.dumps(initial_input, ensure_ascii=False)
                                if isinstance(initial_input, dict) and initial_input
                                else ""
                            ),
                            "started": True,
                        }
                        yield ToolCallStart(id=call_id, name=call_name, index=call_idx)
                elif ev_type == "content_block_delta":
                    idx = int(chunk.get("index") or 0)
                    delta = chunk.get("delta") or {}
                    dtype = delta.get("type")
                    if dtype == "text_delta" and delta.get("text"):
                        piece = str(delta["text"])
                        text_parts.append(piece)
                        yield TextDelta(delta=piece)
                    elif dtype == "thinking_delta" and delta.get("thinking"):
                        piece = str(delta["thinking"])
                        thinking_parts.append(piece)
                        tb = ant_thinking_blocks.setdefault(idx, {"thinking": [], "sig": []})
                        tb["thinking"].append(piece)
                        yield ThinkingDelta(delta=piece)
                    elif dtype == "signature_delta" and delta.get("signature"):
                        sig_piece = str(delta["signature"])
                        thinking_sigs.append(sig_piece)
                        tb = ant_thinking_blocks.setdefault(idx, {"thinking": [], "sig": []})
                        tb["sig"].append(sig_piece)
                    elif dtype == "input_json_delta" and delta.get("partial_json"):
                        call_idx = ant_index_to_call.get(idx)
                        if call_idx is not None and call_idx in tool_buffers:
                            piece = str(delta["partial_json"])
                            tool_buffers[call_idx]["args"] += piece
                            yield ToolCallDelta(
                                id=tool_buffers[call_idx]["id"],
                                arguments_delta=piece,
                                index=call_idx,
                            )
                elif ev_type == "message_delta":
                    delta = chunk.get("delta") or {}
                    if delta.get("stop_reason"):
                        stop_reason = str(delta["stop_reason"])
                    u = chunk.get("usage") or {}
                    if u:
                        cache_creation = u.get("cache_creation") or {}
                        usage = Usage(
                            input_tokens=usage.input_tokens or int(u.get("input_tokens") or 0),
                            output_tokens=int(u.get("output_tokens") or usage.output_tokens),
                            cache_read_tokens=int(
                                u.get("cache_read_input_tokens") or usage.cache_read_tokens
                            ),
                            cache_write_tokens=int(
                                u.get("cache_creation_input_tokens") or usage.cache_write_tokens
                            ),
                            cache_write_1h_tokens=int(
                                (cache_creation or {}).get("ephemeral_1h_input_tokens")
                                or usage.cache_write_1h_tokens
                            ),
                            service_tier=str(
                                chunk.get("service_tier")
                                or u.get("service_tier")
                                or usage.service_tier
                            ),
                        )
                elif ev_type == "error":
                    err_obj = chunk.get("error")
                    err_msg = _describe_stream_error(err_obj) or str(
                        err_obj or chunk.get("message") or "Anthropic stream error"
                    )
                    # HTTP 200 的 SSE 流内错误同样按文案做瞬态分类：overloaded /
                    # rate_limit / api_error 等必须能进入会话级自动重试。
                    yield StreamError(
                        error=err_msg,
                        retryable=is_retryable_provider_error(err_msg),
                    )
                    return
                continue

            if proto == "responses":
                ev_type = str(chunk.get("type") or "")
                if ev_type in {"error", "response.failed"}:
                    resp_err = (
                        (chunk.get("response") or {}).get("error")
                        if isinstance(chunk.get("response"), dict)
                        else None
                    )
                    err_obj = chunk.get("error") or resp_err
                    # Responses 顶层 ``event: error`` 无嵌套 ``error`` 键时，
                    # code/type/message 直接挂在 chunk 顶层，必须一并提取。
                    if not isinstance(err_obj, dict):
                        top_level = {
                            key: chunk[key] for key in ("type", "code", "message") if chunk.get(key)
                        }
                        err_obj = top_level or None
                    err_msg = _describe_stream_error(err_obj) or str(
                        err_obj or chunk.get("message") or "Responses stream error"
                    )
                    # 流内 ``response.failed`` / ``error`` 不再一律不可重试：
                    # server_error / rate_limit 等瞬态错误交由会话级自动重试。
                    yield StreamError(
                        error=err_msg,
                        retryable=is_retryable_provider_error(err_msg),
                    )
                    return
                if ev_type == "response.output_text.delta" and chunk.get("delta"):
                    piece = str(chunk["delta"])
                    text_parts.append(piece)
                    yield TextDelta(delta=piece)
                elif ev_type in {
                    "response.reasoning_summary_text.delta",
                    "response.reasoning_text.delta",
                } and chunk.get("delta"):
                    piece = str(chunk["delta"])
                    thinking_parts.append(piece)
                    yield ThinkingDelta(delta=piece)
                elif ev_type == "response.output_item.added":
                    item = chunk.get("item") or {}
                    if item.get("type") == "function_call":
                        call_idx = resp_call_seq
                        resp_call_seq += 1
                        call_id = str(item.get("call_id") or f"call_{uuid.uuid4().hex[:10]}")
                        call_name = str(item.get("name") or "")
                        tool_buffers[call_idx] = {
                            "id": call_id,
                            "name": call_name,
                            "args": "",
                            "started": True,
                        }
                        if item.get("id"):
                            resp_item_to_idx[str(item["id"])] = call_idx
                        if chunk.get("output_index") is not None:
                            resp_output_to_idx[int(chunk["output_index"])] = call_idx
                        yield ToolCallStart(id=call_id, name=call_name, index=call_idx)
                elif ev_type == "response.function_call_arguments.delta" and chunk.get("delta"):
                    if tool_buffers:
                        item_id = str(chunk.get("item_id") or "")
                        out_idx = chunk.get("output_index")
                        if item_id and item_id in resp_item_to_idx:
                            call_idx = resp_item_to_idx[item_id]
                        elif out_idx is not None and int(out_idx) in resp_output_to_idx:
                            call_idx = resp_output_to_idx[int(out_idx)]
                        else:
                            call_idx = max(tool_buffers)
                        piece = str(chunk["delta"])
                        tool_buffers[call_idx]["args"] += piece
                        yield ToolCallDelta(
                            id=tool_buffers[call_idx]["id"],
                            arguments_delta=piece,
                            index=call_idx,
                        )
                elif ev_type == "response.function_call_arguments.done" and chunk.get("arguments"):
                    if tool_buffers:
                        item_id = str(chunk.get("item_id") or "")
                        out_idx = chunk.get("output_index")
                        if item_id and item_id in resp_item_to_idx:
                            call_idx = resp_item_to_idx[item_id]
                        elif out_idx is not None and int(out_idx) in resp_output_to_idx:
                            call_idx = resp_output_to_idx[int(out_idx)]
                        else:
                            call_idx = max(tool_buffers)
                        if not tool_buffers[call_idx]["args"]:
                            full_args = str(chunk["arguments"])
                            tool_buffers[call_idx]["args"] = full_args
                            yield ToolCallDelta(
                                id=tool_buffers[call_idx]["id"],
                                arguments_delta=full_args,
                                index=call_idx,
                            )
                elif ev_type == "response.output_item.done":
                    item = chunk.get("item") or {}
                    if item.get("type") == "reasoning":
                        resp_reasoning_items.append(dict(item))
                    elif item.get("type") == "function_call":
                        item_id = str(item.get("id") or "")
                        out_idx = chunk.get("output_index")
                        call_idx_opt: int | None = None
                        if item_id and item_id in resp_item_to_idx:
                            call_idx_opt = resp_item_to_idx[item_id]
                        elif out_idx is not None and int(out_idx) in resp_output_to_idx:
                            call_idx_opt = resp_output_to_idx[int(out_idx)]
                        if call_idx_opt is None:
                            call_idx = resp_call_seq
                            resp_call_seq += 1
                            call_id = str(item.get("call_id") or f"call_{uuid.uuid4().hex[:10]}")
                            call_name = str(item.get("name") or "")
                            tool_buffers[call_idx] = {
                                "id": call_id,
                                "name": call_name,
                                "args": str(item.get("arguments") or ""),
                                "started": True,
                            }
                            if item_id:
                                resp_item_to_idx[item_id] = call_idx
                            if out_idx is not None:
                                resp_output_to_idx[int(out_idx)] = call_idx
                            yield ToolCallStart(id=call_id, name=call_name, index=call_idx)
                        elif not tool_buffers[call_idx_opt]["args"] and item.get("arguments"):
                            tool_buffers[call_idx_opt]["args"] = str(item["arguments"])
                elif ev_type in {"response.completed", "response.incomplete"}:
                    resp_obj = chunk.get("response") or {}
                    u = resp_obj.get("usage") or {}
                    details = u.get("input_tokens_details") or {}
                    raw_in = int(u.get("input_tokens") or 0)
                    cached_tok = int(details.get("cached_tokens") or 0)
                    usage = Usage(
                        input_tokens=max(0, raw_in - cached_tok),
                        output_tokens=int(u.get("output_tokens") or 0),
                        cache_read_tokens=cached_tok,
                        # Responses API 会在响应体回传实际生效的服务档位。
                        service_tier=str(resp_obj.get("service_tier") or ""),
                    )
                    if ev_type == "response.incomplete":
                        reason = str((resp_obj.get("incomplete_details") or {}).get("reason") or "")
                        stop_reason = "content_filter" if reason == "content_filter" else "length"
                    if not resp_reasoning_items:
                        # 部分网关只发 response.completed 而省略 output_item.done，
                        # 从完整 output 中补齐 reasoning 项及其 encrypted_content。
                        for output_item in resp_obj.get("output") or []:
                            if (
                                isinstance(output_item, dict)
                                and output_item.get("type") == "reasoning"
                            ):
                                resp_reasoning_items.append(dict(output_item))
                continue

            # OpenAI Chat Completions 增量解析（input_tokens 统一扣除 cached_tokens 与 Anthropic 对齐）
            raw_tier = str(chunk.get("service_tier") or "").strip()
            if raw_tier:
                seen_service_tier = raw_tier
            u = chunk.get("usage")
            if isinstance(u, dict):
                prompt_details = u.get("prompt_tokens_details") or {}
                raw_in = int(u.get("prompt_tokens") or 0)
                cached_tok = int(prompt_details.get("cached_tokens") or 0)
                usage = Usage(
                    input_tokens=max(0, raw_in - cached_tok),
                    output_tokens=int(u.get("completion_tokens") or 0),
                    cache_read_tokens=cached_tok,
                    # OpenAI Chat Completions 的 service_tier 在 chunk 顶层；真实流中
                    # 首 chunk 常带 service_tier 且 usage 为 null，必须跨 chunk 保留。
                    service_tier=str(
                        raw_tier
                        or u.get("service_tier")
                        or seen_service_tier
                        or usage.service_tier
                        or ""
                    ),
                )
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0] or {}
            if choice.get("finish_reason"):
                stop_reason = str(choice["finish_reason"])
            delta = choice.get("delta") or {}
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if reasoning:
                piece = str(reasoning)
                thinking_parts.append(piece)
                yield ThinkingDelta(delta=piece)
            if delta.get("content"):
                piece = str(delta["content"])
                text_parts.append(piece)
                yield TextDelta(delta=piece)
            for tc in delta.get("tool_calls") or []:
                raw_idx = tc.get("index")
                tc_id = str(tc.get("id") or "")
                if raw_idx is not None:
                    idx = int(raw_idx)
                    if idx in tool_buffers and tc_id and tool_buffers[idx]["id"] != tc_id:
                        idx = (max(tool_buffers) + 1) if tool_buffers else 0
                elif tc_id:
                    matched_idx = next(
                        (k for k, v in tool_buffers.items() if v.get("id") == tc_id),
                        None,
                    )
                    idx = matched_idx if matched_idx is not None else len(tool_buffers)
                else:
                    idx = max(tool_buffers) if tool_buffers else 0
                buf = tool_buffers.setdefault(
                    idx,
                    {
                        "id": tc_id or f"call_{uuid.uuid4().hex[:10]}",
                        "name": "",
                        "args": "",
                        "started": False,
                    },
                )
                if tc_id:
                    buf["id"] = tc_id
                fn = tc.get("function") or {}
                if fn.get("name"):
                    fname = str(fn["name"])
                    if not buf["name"]:
                        buf["name"] = fname
                    elif fname != buf["name"] and not buf["name"].endswith(fname):
                        buf["name"] += fname
                if not buf["started"] and buf["name"]:
                    buf["started"] = True
                    yield ToolCallStart(id=buf["id"], name=buf["name"], index=idx)
                if fn.get("arguments"):
                    piece = str(fn["arguments"])
                    buf["args"] += piece
                    yield ToolCallDelta(id=buf["id"], arguments_delta=piece, index=idx)

        full_text = "".join(text_parts)
        full_thinking = "".join(thinking_parts)
        tool_calls: list[ToolCallBlock] = []
        for idx in sorted(tool_buffers):
            buf = tool_buffers[idx]
            if not buf["name"]:
                continue
            # Anthropic 可能在 content_block_start 直接给出初始 input，需与增量参数合并取用。
            raw_args = buf["args"] or buf.get("initial_input", "")
            parsed_args, args_error = parse_tool_call_arguments(raw_args)
            call = ToolCallBlock(
                id=buf["id"],
                name=buf["name"],
                arguments=parsed_args,
                raw_arguments=raw_args,
                arguments_error=args_error,
            )
            tool_calls.append(call)
            yield ToolCallEnd(call=call, index=idx)

        if not tool_calls and full_text:
            cleaned_text, xml_calls = _extract_xml_tool_calls(full_text)
            if xml_calls:
                full_text = cleaned_text
                for idx, call in enumerate(xml_calls):
                    tool_calls.append(call)
                    yield ToolCallStart(id=call.id, name=call.name, index=idx)
                    yield ToolCallEnd(call=call, index=idx)

        blocks: list[ContentBlock] = []
        if ant_thinking_blocks or ant_redacted_blocks:
            for tb_idx in sorted(set(ant_thinking_blocks) | set(ant_redacted_blocks)):
                redacted_data = ant_redacted_blocks.get(tb_idx)
                if redacted_data:
                    blocks.append(
                        ThinkingBlock(
                            thinking="",
                            redacted=True,
                            redacted_data=redacted_data,
                        )
                    )
                    continue
                tb_data = ant_thinking_blocks.get(tb_idx) or {"thinking": [], "sig": []}
                tb_text = "".join(tb_data["thinking"])
                tb_signature = "".join(tb_data["sig"])
                # 空文本但带签名的思考块同样必须保留：签名是后续回放的凭证，
                # 直接丢弃会让下一轮 Anthropic 请求无法复用该推理块。
                if tb_text or tb_signature:
                    blocks.append(
                        ThinkingBlock(
                            thinking=tb_text,
                            signature=tb_signature,
                        )
                    )
        elif resp_reasoning_items:
            blocks.extend(_responses_thinking_blocks(resp_reasoning_items, full_thinking))
        elif full_thinking:
            blocks.append(
                ThinkingBlock(
                    thinking=full_thinking,
                    signature="".join(thinking_sigs),
                )
            )
        if full_text:
            blocks.append(TextBlock(text=full_text))
        blocks.extend(tool_calls)

        message_metadata: dict[str, Any] = {
            "provider": provider,
            "model": resolved_model,
            "protocol": proto,
            "stop_reason": stop_reason,
        }
        # 审计 #28：路由决策可解释性；只写原因/模型/降级标记，不含密钥。
        if route_metadata:
            message_metadata.update(
                {
                    "route_reason": route_metadata.get("route_reason", ""),
                    "routed_model": route_metadata.get("routed_model", ""),
                    "fallback_used": bool(route_metadata.get("fallback_used", False)),
                }
            )
            if route_metadata.get("route_rejected"):
                message_metadata["route_rejected"] = True
                message_metadata["rejected_model"] = route_metadata.get("rejected_model", "")
                message_metadata["route_rejection_reason"] = route_metadata.get(
                    "route_rejection_reason", ""
                )
        message = AgentMessage(
            role="assistant",
            blocks=blocks,
            metadata=message_metadata,
        )
        yield StreamEnd(
            message=message,
            usage=usage,
            stop_reason=stop_reason,
            model=resolved_model,
        )

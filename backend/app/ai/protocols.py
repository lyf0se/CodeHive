"""供应商协议适配：OpenAI Chat Completions / OpenAI Responses / Anthropic Messages.

对齐 DeepSeek Harness 的做法（它在 `pi-ai` 之上按 `model.api` 分派三种协议），
这里提供一个不依赖第三方 SDK 的薄适配层：

- :func:`build_request` 把统一的对话请求翻译成各家 wire 格式；
- :func:`parse_stream_event` 把各家流式事件归一成 ``(kind, text)`` /
  ``(kind, payload)``，其中 kind ∈ reasoning | content | done | usage；
- :func:`parse_response` 解析非流式响应（含 tool_calls 与用量）。

三种协议的差异集中在这里，网关（gateway.py）不再关心格式细节。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Sequence

from app.ai.capabilities import ModelCapabilities
from app.ai.http import (
    ANTHROPIC_EXTENDED_CACHE_TTL_BETA,
    append_anthropic_beta,
    apply_auth_headers,
    ascii_safe_headers,
    is_official_anthropic_endpoint,
    merge_headers,
    payload_uses_cache_ttl,
    resolve_anthropic_cache_ttl,
    sanitize_outbound_text,
)
from app.ai.native_protocols import (
    DEFAULT_AZURE_API_VERSION,
    build_azure_auth_headers,
    build_azure_url,
    build_bedrock_wire,
    build_gemini_wire,
    parse_bedrock_response,
    parse_bedrock_stream_chunk,
    parse_gemini_response,
    parse_gemini_stream_chunk,
    resolve_native_protocol_alias,
)

Protocol = Literal["openai", "responses", "anthropic", "gemini", "vertex", "bedrock", "azure"]

PROTOCOLS: tuple[Protocol, ...] = (
    "openai",
    "responses",
    "anthropic",
    "gemini",
    "vertex",
    "bedrock",
    "azure",
)

DEFAULT_PROTOCOL: Protocol = "openai"

ANTHROPIC_VERSION = "2023-06-01"


def normalize_protocol(value: str | None) -> Protocol:
    candidate = resolve_native_protocol_alias((value or "").strip().lower())
    if candidate in PROTOCOLS:
        return candidate  # type: ignore[return-value]
    return DEFAULT_PROTOCOL


@dataclass
class WireRequest:
    """一次请求的 wire 形态。"""

    url: str
    headers: dict[str, str]
    payload: dict[str, Any]


@dataclass
class ParsedResponse:
    """非流式响应解析结果（仅可读文本与用量）。

    结构化推理块不在本类型中承载：Anthropic ``redacted_thinking`` 与 Responses
    ``reasoning.encrypted_content`` 属于“不可读但需原样回放”的载荷，只有流式
    Agent 路径（``app.ai.stream.HttpModelProvider`` → ``ThinkingBlock``）负责解析、
    持久化与回放。网关的非流式调用方只读取可读正文/思考文本，不参与多轮推理回放。
    """

    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


def _endpoint(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    # 允许用户把 /v1 写进 base_url（常见），也允许写到域名根。
    if path.startswith("/v1/") and base.endswith("/v1"):
        return f"{base}{path[len('/v1') :]}"
    return f"{base}{path}"


def _split_system(messages: Sequence[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Anthropic 把 system 提示放在顶层字段，不进 messages。"""
    system_parts: list[str] = []
    rest: list[dict[str, Any]] = []
    for message in messages:
        if message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                system_parts.append(content)
            continue
        rest.append(message)
    return "\n\n".join(system_parts), rest


def _static_auth_header(api_key: str, *, bearer: bool) -> dict[str, str]:
    """构造静态密钥鉴权头；空密钥返回空字典，禁止发送空鉴权头。"""
    key = str(api_key or "").strip()
    if not key:
        return {}
    if bearer:
        return {"Authorization": f"Bearer {key}"}
    return {"x-api-key": key}


def _anthropic_cache_control(
    capabilities: ModelCapabilities | None,
    retention: str = "short",
    base_url: str = "",
) -> dict[str, str]:
    """构造 Anthropic 缓存断点；仅官方端点 + long 档 + 模型声明 1h TTL 时下发 ``ttl``。"""
    control: dict[str, str] = {"type": "ephemeral"}
    ttl = resolve_anthropic_cache_ttl(
        retention=retention,
        base_url=base_url,
        prompt_cache_ttl_long_s=(
            capabilities.prompt_cache_ttl_long_s if capabilities is not None else 0
        ),
    )
    if ttl:
        control["ttl"] = ttl
    return control


def _finalize_wire_request(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> WireRequest:
    """统一清洗出站请求（审计 #12：孤立代理对会让上游 UTF-8 解码 400）。"""
    return WireRequest(
        sanitize_outbound_text(url),
        # 与 stream._finalize_wire 同一口径：清理孤立代理对后仍要做 ASCII 兜底，
        # 否则 U+FFFD 等非 ASCII 头值会让 httpx 抛 UnicodeEncodeError。
        ascii_safe_headers(sanitize_outbound_text(headers)),
        sanitize_outbound_text(payload),
    )


def _to_anthropic_blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list):
        out: list[dict[str, Any]] = []
        for item in content:
            if isinstance(item, dict):
                out.append(dict(item))
            elif item is not None:
                out.append({"type": "text", "text": str(item)})
        return out or [{"type": "text", "text": " "}]
    if isinstance(content, str):
        return [{"type": "text", "text": content or " "}]
    return [{"type": "text", "text": str(content) if content is not None else " "}]


def _append_anthropic_msg(
    converted: list[dict[str, Any]], role: str, content: list[dict[str, Any]] | str
) -> None:
    norm_role = "assistant" if role == "assistant" else "user"
    new_blocks = _to_anthropic_blocks(content)
    if converted and converted[-1]["role"] == norm_role:
        prev = _to_anthropic_blocks(converted[-1].get("content"))
        converted[-1]["content"] = prev + new_blocks
    else:
        converted.append({"role": norm_role, "content": new_blocks})


def _anthropic_messages(rest: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 OpenAI 风格消息（含 assistant tool_calls 与 tool 结果）转换为 Anthropic Messages 格式。"""
    converted: list[dict[str, Any]] = []
    for msg in rest:
        role = str(msg.get("role") or "user")
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": str(msg.get("tool_call_id") or ""),
                "content": str(msg.get("content") or ""),
            }
            _append_anthropic_msg(converted, "user", [block])
            continue
        if role == "assistant" and msg.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            text_val = msg.get("content")
            if isinstance(text_val, str) and text_val:
                blocks.append({"type": "text", "text": text_val})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except json.JSONDecodeError:
                        parsed_args = {}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or ""),
                        "name": str(fn.get("name") or ""),
                        "input": parsed_args if isinstance(parsed_args, dict) else {},
                    }
                )
            _append_anthropic_msg(converted, "assistant", blocks or [{"type": "text", "text": " "}])
            continue
        _append_anthropic_msg(converted, role, _to_anthropic_blocks(msg.get("content")))
    if converted and converted[0]["role"] != "user":
        converted.insert(0, {"role": "user", "content": [{"type": "text", "text": " "}]})
    return converted


def build_request(
    protocol: Protocol,
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[dict[str, Any]],
    temperature: float | None,
    max_tokens: int | None,
    stream: bool,
    tools: Sequence[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    extra_body: dict[str, Any] | None = None,
    auth_headers: dict[str, str] | None = None,
    custom_headers: dict[str, str] | None = None,
    cache_retention: str = "short",
    capabilities: ModelCapabilities | None = None,
) -> WireRequest:
    """把统一请求翻译成指定协议的 URL / 头 / 请求体。

    ``custom_headers`` 为用户自定义请求头；合并顺序为
    协议默认头 < 用户自定义 < 鉴权头。
    """
    extra = dict(extra_body or {})
    # 自定义请求头无论来自 env 解析还是直接构造，都要经过同一套合规校验。
    if custom_headers:
        from app.ai.runtime import normalize_custom_headers

        custom_headers = normalize_custom_headers(custom_headers)
    # 推理模型通常不支持或禁止自由温度参数，按能力画像剥除 temperature。
    effective_temperature = (
        None if (capabilities is not None and capabilities.is_reasoning_model) else temperature
    )

    if protocol in {"gemini", "vertex"}:
        url, headers, payload = build_gemini_wire(
            is_vertex=(protocol == "vertex"),
            base_url=base_url,
            api_key=api_key,
            model=model,
            messages=messages,
            temperature=effective_temperature,
            max_tokens=max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra_body=extra,
            auth_headers=auth_headers,
            custom_headers=custom_headers,
        )
        return WireRequest(url, headers, payload)

    if protocol == "bedrock":
        url, headers, payload = build_bedrock_wire(
            base_url=base_url,
            api_key=api_key,
            model=model,
            messages=messages,
            temperature=effective_temperature,
            max_tokens=max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra_body=extra,
            auth_headers=auth_headers,
            custom_headers=custom_headers,
        )
        return WireRequest(url, headers, payload)

    if protocol == "azure":
        api_version = str(
            extra.pop("api_version", DEFAULT_AZURE_API_VERSION) or DEFAULT_AZURE_API_VERSION
        )
        payload = {
            "model": model,
            "messages": list(messages),
            "stream": stream,
        }
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if max_tokens is not None:
            max_field = (
                "max_completion_tokens"
                if (capabilities is not None and capabilities.is_reasoning_model)
                else "max_tokens"
            )
            payload[max_field] = max_tokens
        if tools:
            payload["tools"] = list(tools)
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice
        payload.update(extra)
        headers = merge_headers({"content-type": "application/json"}, custom_headers)
        headers = apply_auth_headers(
            headers,
            auth_headers if auth_headers is not None else build_azure_auth_headers(api_key),
        )
        return _finalize_wire_request(
            build_azure_url(base_url, model, api_version=api_version),
            headers,
            payload,
        )

    if protocol == "anthropic":
        system, rest = _split_system(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": _anthropic_messages(rest),
            # Anthropic 要求 max_tokens 必填。
            "max_tokens": max_tokens or 4096,
        }
        if system:
            if capabilities is not None and capabilities.supports_prompt_cache:
                payload["system"] = [
                    {
                        "type": "text",
                        "text": system,
                        "cache_control": _anthropic_cache_control(
                            capabilities, cache_retention, base_url
                        ),
                    }
                ]
            else:
                payload["system"] = system
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if stream:
            payload["stream"] = True
        if tools:
            payload["tools"] = [
                {
                    "name": tool["function"]["name"],
                    "description": tool["function"].get("description", ""),
                    "input_schema": tool["function"].get("parameters") or {"type": "object"},
                }
                for tool in tools
            ]
            if tool_choice is not None and tool_choice != "auto":
                if tool_choice == "none":
                    payload["tool_choice"] = {"type": "none"}
                elif tool_choice == "required":
                    payload["tool_choice"] = {"type": "any"}
                else:
                    payload["tool_choice"] = {"type": "auto"}
        if isinstance(extra.get("output_config"), dict) and isinstance(
            payload.get("output_config"), dict
        ):
            extra = {
                **extra,
                "output_config": {**payload["output_config"], **extra["output_config"]},
            }
        payload.update(extra)
        headers = merge_headers(
            {
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            },
            custom_headers,
        )
        headers = apply_auth_headers(
            headers,
            auth_headers
            if auth_headers is not None
            else _static_auth_header(api_key, bearer=False),
        )
        # 1h 缓存 beta 仅 Anthropic 官方端点支持：第三方兼容代理加上未知 beta
        # 反而可能直接报错，因此只在确实下发 ttl="1h" 且域名为官方时追加。
        if payload_uses_cache_ttl(payload) and is_official_anthropic_endpoint(base_url):
            headers = append_anthropic_beta(headers, ANTHROPIC_EXTENDED_CACHE_TTL_BETA)
        return _finalize_wire_request(_endpoint(base_url, "/v1/messages"), headers, payload)

    if protocol == "responses":
        payload = {
            "model": model,
            "input": _responses_input(messages),
        }
        if effective_temperature is not None:
            payload["temperature"] = effective_temperature
        if max_tokens is not None:
            payload["max_output_tokens"] = max_tokens
        if stream:
            payload["stream"] = True
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "name": tool["function"]["name"],
                    "description": tool["function"].get("description", ""),
                    "parameters": tool["function"].get("parameters") or {"type": "object"},
                }
                for tool in tools
            ]
            if tool_choice is not None and tool_choice != "auto":
                payload["tool_choice"] = tool_choice
        payload.update(extra)
        headers = merge_headers(
            {"content-type": "application/json"},
            custom_headers,
        )
        headers = apply_auth_headers(
            headers,
            auth_headers if auth_headers is not None else _static_auth_header(api_key, bearer=True),
        )
        return _finalize_wire_request(_endpoint(base_url, "/v1/responses"), headers, payload)

    payload = {
        "model": model,
        "messages": list(messages),
        "stream": stream,
    }
    if effective_temperature is not None:
        payload["temperature"] = effective_temperature
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if tools:
        payload["tools"] = list(tools)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
    payload.update(extra)
    headers = merge_headers(
        {"content-type": "application/json"},
        custom_headers,
    )
    headers = apply_auth_headers(
        headers,
        auth_headers if auth_headers is not None else _static_auth_header(api_key, bearer=True),
    )
    return _finalize_wire_request(_endpoint(base_url, "/v1/chat/completions"), headers, payload)


def _responses_input(messages: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Responses API 用扁平 input 列表；tool 结果用 function_call_output。"""
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("tool_call_id", ""),
                    "output": message.get("content") or "",
                }
            )
            continue
        if role == "assistant" and message.get("tool_calls"):
            if message.get("content"):
                items.append({"role": "assistant", "content": message["content"]})
            for call in message["tool_calls"]:
                function = call.get("function") or {}
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call.get("id", ""),
                        "name": function.get("name", ""),
                        "arguments": function.get("arguments", "{}"),
                    }
                )
            continue
        content = message.get("content")
        items.append({"role": role, "content": content})
    return items


def parse_stream_event(protocol: Protocol, data: str) -> list[tuple[str, Any]]:
    """解析一条 SSE 的 data 负载，返回归一后的事件列表。

    kind:
      - ``reasoning`` / ``content``：增量文本
      - ``tool``：一次完整的工具调用（responses / anthropic 可能分片到达）
      - ``usage``：用量
    """
    if data.strip() in {"", "[DONE]"}:
        return []
    try:
        payload = json.loads(data)
    except json.JSONDecodeError:
        return []

    if protocol in {"gemini", "vertex"}:
        return parse_gemini_stream_chunk(payload)

    if protocol == "bedrock":
        return parse_bedrock_stream_chunk(payload)

    if protocol == "anthropic":
        kind = payload.get("type")
        if kind == "content_block_start":
            cb = payload.get("content_block") or {}
            if cb.get("type") == "tool_use":
                return [
                    (
                        "tool",
                        {
                            "index": int(payload.get("index") or 0),
                            "id": str(cb.get("id") or ""),
                            "name": str(cb.get("name") or ""),
                            "arguments": "",
                        },
                    )
                ]
            return []
        if kind == "content_block_delta":
            delta = payload.get("delta") or {}
            if delta.get("type") == "thinking_delta":
                return [("reasoning", delta.get("thinking") or "")]
            if delta.get("type") == "text_delta":
                return [("content", delta.get("text") or "")]
            if delta.get("type") == "input_json_delta":
                return [
                    (
                        "tool",
                        {
                            "index": int(payload.get("index") or 0),
                            "arguments": delta.get("partial_json") or "",
                        },
                    )
                ]
            return []
        if kind == "message_delta":
            usage = payload.get("usage") or {}
            events: list[tuple[str, Any]] = []
            if usage:
                events.append(
                    (
                        "usage",
                        {
                            "tokens_in": int(usage.get("input_tokens") or 0)
                            + int(usage.get("cache_read_input_tokens") or 0)
                            + int(usage.get("cache_creation_input_tokens") or 0),
                            "tokens_out": int(usage.get("output_tokens") or 0),
                        },
                    )
                )
            return events
        if kind == "message_start":
            usage = (payload.get("message") or {}).get("usage") or {}
            if usage:
                return [
                    (
                        "usage",
                        {
                            "tokens_in": int(usage.get("input_tokens") or 0)
                            + int(usage.get("cache_read_input_tokens") or 0)
                            + int(usage.get("cache_creation_input_tokens") or 0),
                            "tokens_out": int(usage.get("output_tokens") or 0),
                        },
                    )
                ]
            return []
        if kind == "error":
            err_obj = payload.get("error")
            err_msg = (
                str(err_obj.get("message") or err_obj.get("type") or payload)
                if isinstance(err_obj, dict)
                else str(err_obj or payload.get("message") or "Anthropic stream error")
            )
            return [("error", err_msg)]
        return []

    if protocol == "responses":
        kind = payload.get("type")
        if kind in {"error", "response.failed"}:
            resp_err = (
                (payload.get("response") or {}).get("error")
                if isinstance(payload.get("response"), dict)
                else None
            )
            err_obj = payload.get("error") or resp_err
            err_msg = (
                str(err_obj.get("message") or err_obj.get("code") or err_obj)
                if isinstance(err_obj, dict)
                else str(payload.get("message") or err_obj or "Responses stream error")
            )
            return [("error", err_msg)]
        if kind == "response.output_text.delta":
            return [("content", payload.get("delta") or "")]
        if kind in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}:
            return [("reasoning", payload.get("delta") or "")]
        if kind == "response.output_item.done":
            item = payload.get("item") or {}
            if item.get("type") == "function_call":
                tool_entry: dict[str, Any] = {
                    "id": item.get("call_id") or item.get("id") or "",
                    "name": item.get("name") or "",
                    "arguments": item.get("arguments") or "{}",
                }
                if payload.get("output_index") is not None:
                    tool_entry["index"] = int(payload["output_index"])
                return [("tool", tool_entry)]
            return []
        if kind in {"response.completed", "response.incomplete"}:
            usage = (payload.get("response") or {}).get("usage") or {}
            if usage:
                return [
                    (
                        "usage",
                        {
                            "tokens_in": int(usage.get("input_tokens") or 0),
                            "tokens_out": int(usage.get("output_tokens") or 0),
                        },
                    )
                ]
            return []
        return []

    events: list[tuple[str, Any]] = []
    chunk_tier = str(payload.get("service_tier") or "").strip()
    usage = payload.get("usage")
    if isinstance(usage, dict) and usage:
        usage_event: dict[str, Any] = {
            "tokens_in": int(usage.get("prompt_tokens") or 0),
            "tokens_out": int(usage.get("completion_tokens") or 0),
        }
        # OpenAI Chat 的尾块把 service_tier 放在 chunk 顶层（个别网关放 usage 内）；
        # 若首块 usage 为 null 而仅尾块带 usage，也要先透出供网关缓存。
        tier = str(chunk_tier or usage.get("service_tier") or "").strip()
        if tier:
            usage_event["service_tier"] = tier
        events.append(("usage", usage_event))
    elif chunk_tier:
        events.append(("usage", {"tokens_in": 0, "tokens_out": 0, "service_tier": chunk_tier}))
    choices = payload.get("choices") or []
    if not choices:
        return events
    delta = choices[0].get("delta") or {}
    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if reasoning:
        events.append(("reasoning", str(reasoning)))
    if delta.get("content"):
        events.append(("content", delta["content"]))
    for call in delta.get("tool_calls") or []:
        function = call.get("function") or {}
        events.append(
            (
                "tool",
                {
                    "index": call.get("index", 0),
                    "id": call.get("id") or "",
                    "name": function.get("name") or "",
                    "arguments": function.get("arguments") or "",
                },
            )
        )
    return events


def strip_tool_call_markup(text: str) -> str:
    """清理混入思考或正文中的 XML / DSML 工具调用标签，防止内部协议泄露到前端。"""
    if not text:
        return ""
    # 清除 < | DSML | | calls> ... </invokes> 等块
    cleaned = re.sub(
        r"<\s*\|\s*DSML\s*\|\s*\|\s*calls\s*>[\s\S]*?(?:</\s*\|\s*DSML\s*\|\s*\|\s*calls\s*>|</invokes>|$)",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # 清除残留的单个 DSML / invoke 标签
    cleaned = re.sub(
        r"</?\s*\|\s*DSML\s*\|\s*\|[^>]*>",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"</?(?:invoke|invokes|invokelement|tool_call|tool_calls|parameter)[^>]*>",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned.strip()


def extract_xml_tool_calls(text: str) -> list[dict[str, Any]]:
    """从可能混在文本或思考中的 XML / DSML 标签提取 tool calls（兼容 Claude / Qwen / Spark DSML 等格式）。"""
    if not text:
        return []
    # 归一化 DSML 标签
    normalized = re.sub(r"<\s*\|\s*DSML\s*\|\s*\|\s*invoke\b", "<invoke", text, flags=re.IGNORECASE)
    normalized = re.sub(
        r"<\s*\|\s*DSML\s*\|\s*\|\s*parameter\b", "<parameter", normalized, flags=re.IGNORECASE
    )
    normalized = re.sub(
        r"</\s*\|\s*DSML\s*\|\s*\|\s*parameter>", "</parameter>", normalized, flags=re.IGNORECASE
    )
    normalized = re.sub(
        r"</\s*\|\s*DSML\s*\|\s*\|\s*invoke>", "</invoke>", normalized, flags=re.IGNORECASE
    )

    if "<invoke" not in normalized and "<tool_call" not in normalized:
        return []
    pattern = re.compile(
        r"<invoke\s+name=[\x22\x27]([^\x22\x27]+)[\x22\x27]>([\s\S]*?)(?:</invoke>|</invokelement>|</tool_call>|$)",
        re.IGNORECASE,
    )
    calls = []
    param_pattern = re.compile(
        r"<parameter\s+name=[\x22\x27]([^\x22\x27]+)[\x22\x27][^>]*>([\s\S]*?)(?:</parameter>|</arg_value>|</arg>|(?=<parameter)|$)",
        re.IGNORECASE,
    )
    for match in pattern.finditer(normalized):
        name = match.group(1).strip()
        body = match.group(2)
        args: dict[str, Any] = {}
        for pmatch in param_pattern.finditer(body):
            pname = pmatch.group(1).strip()
            pval = pmatch.group(2).strip()
            pval = re.sub(
                r"</?(?:parameter|arg_value|arg|invoke|invokelement|tool_call)[^>]*>", "", pval
            ).strip()
            # 清理 1999_null 这种模型幻觉后缀
            if pval.endswith("_null"):
                clean_num = pval[:-5].strip()
                if clean_num.isdigit():
                    pval = clean_num
            elif pval.lower() == "null" or (pval.lower() == "false" and pname in {"start", "end"}):
                continue
            try:
                args[pname] = json.loads(pval)
            except Exception:
                args[pname] = pval
        calls.append(
            {
                "id": f"call_{uuid.uuid4().hex[:8]}",
                "name": name,
                "arguments": json.dumps(args, ensure_ascii=False),
            }
        )
    return calls


def parse_response(protocol: Protocol, payload: dict[str, Any]) -> ParsedResponse:
    """解析非流式响应（可读正文/思考文本、工具调用与用量）。

    审计 #18 的取舍：``redacted_thinking`` 与 Responses 加密推理项无法在
    ``ParsedResponse`` 中结构化表达，也没有回放载体；本函数只提取可读文本。
    需要跨轮回放加密推理的调用必须走流式 Agent 路径（``ThinkingBlock``）。
    """
    if protocol in {"gemini", "vertex"}:
        parsed_gemini = parse_gemini_response(payload)
        return ParsedResponse(
            content=parsed_gemini["content"],
            reasoning=parsed_gemini["reasoning"],
            tool_calls=parsed_gemini["tool_calls"],
            tokens_in=parsed_gemini["tokens_in"],
            tokens_out=parsed_gemini["tokens_out"],
        )

    if protocol == "bedrock":
        parsed_bedrock = parse_bedrock_response(payload)
        return ParsedResponse(
            content=parsed_bedrock["content"],
            reasoning=parsed_bedrock["reasoning"],
            tool_calls=parsed_bedrock["tool_calls"],
            tokens_in=parsed_bedrock["tokens_in"],
            tokens_out=parsed_bedrock["tokens_out"],
        )

    if protocol == "anthropic":
        content = ""
        reasoning = ""
        tool_calls: list[dict[str, Any]] = []
        for block in payload.get("content") or []:
            if block.get("type") == "text":
                content += block.get("text") or ""
            elif block.get("type") == "thinking":
                reasoning += block.get("thinking") or ""
            elif block.get("type") == "redacted_thinking":
                # 加密思考块没有可读文本；流式路径由 ThinkingBlock.redacted 承载。
                continue
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id") or "",
                        "name": block.get("name") or "",
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    }
                )
        usage = payload.get("usage") or {}
        tokens_in = (
            int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0)
        )
        return ParsedResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            tokens_in=tokens_in,
            tokens_out=int(usage.get("output_tokens") or 0),
        )

    if protocol == "responses":
        content = ""
        reasoning = ""
        tool_calls = []
        for item in payload.get("output") or []:
            if item.get("type") == "message":
                for block in item.get("content") or []:
                    if block.get("type") == "output_text":
                        content += block.get("text") or ""
            elif item.get("type") == "reasoning":
                for summary in item.get("summary") or []:
                    reasoning += summary.get("text") or ""
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") in {
                        "reasoning_text",
                        "summary_text",
                    }:
                        reasoning += str(part.get("text") or "")
            elif item.get("type") == "function_call":
                tool_calls.append(
                    {
                        "id": item.get("call_id") or item.get("id") or "",
                        "name": item.get("name") or "",
                        "arguments": item.get("arguments") or "{}",
                    }
                )
        if not content:
            content = payload.get("output_text") or ""
        usage = payload.get("usage") or {}
        return ParsedResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            tokens_in=int(usage.get("input_tokens") or 0),
            tokens_out=int(usage.get("output_tokens") or 0),
        )

    choices = payload.get("choices") or [{}]
    message = choices[0].get("message") or {}
    tool_calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        tool_calls.append(
            {
                "id": call.get("id") or "",
                "name": function.get("name") or "",
                "arguments": function.get("arguments") or "{}",
            }
        )
    content_text = message.get("content") or ""
    reasoning_text = str(message.get("reasoning_content") or message.get("reasoning") or "")
    if not tool_calls:
        # 容错：若模型在内容或思考中输出了 XML / DSML tool call，自动补全
        fallback_calls = extract_xml_tool_calls(content_text) or extract_xml_tool_calls(
            reasoning_text
        )
        if fallback_calls:
            tool_calls = fallback_calls

    # 剥离泄露到文本与思考中的内部协议标记
    content_text = strip_tool_call_markup(content_text)
    reasoning_text = strip_tool_call_markup(reasoning_text)

    usage = payload.get("usage") or {}
    return ParsedResponse(
        content=content_text,
        reasoning=reasoning_text,
        tool_calls=tool_calls,
        tokens_in=int(usage.get("prompt_tokens") or 0),
        tokens_out=int(usage.get("completion_tokens") or 0),
    )


def accumulate_tool_deltas(chunks: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 OpenAI 的 tool_call 分片（按 index 递增）合并成完整调用。"""
    merged: dict[int, dict[str, Any]] = {}
    for chunk in chunks:
        index = int(chunk.get("index") or 0)
        entry = merged.setdefault(index, {"id": "", "name": "", "arguments": ""})
        if chunk.get("id"):
            entry["id"] = chunk["id"]
        if chunk.get("name"):
            entry["name"] = chunk["name"]
        entry["arguments"] += chunk.get("arguments") or ""
    return [merged[key] for key in sorted(merged)]

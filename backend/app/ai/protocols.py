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
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal, Sequence

Protocol = Literal["openai", "responses", "anthropic"]

PROTOCOLS: tuple[Protocol, ...] = ("openai", "responses", "anthropic")

DEFAULT_PROTOCOL: Protocol = "openai"

ANTHROPIC_VERSION = "2023-06-01"


def normalize_protocol(value: str | None) -> Protocol:
    candidate = (value or "").strip().lower()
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
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


def _endpoint(base_url: str, path: str) -> str:
    base = base_url.rstrip("/")
    # 允许用户把 /v1 写进 base_url（常见），也允许写到域名根。
    if path.startswith("/v1/") and base.endswith("/v1"):
        return f"{base}{path[len('/v1'):]}"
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
) -> WireRequest:
    """把统一请求翻译成指定协议的 URL / 头 / 请求体。"""
    extra = dict(extra_body or {})

    if protocol == "anthropic":
        system, rest = _split_system(messages)
        payload: dict[str, Any] = {
            "model": model,
            "messages": rest,
            # Anthropic 要求 max_tokens 必填。
            "max_tokens": max_tokens or 4096,
        }
        if system:
            payload["system"] = system
        if temperature is not None:
            payload["temperature"] = temperature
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
                payload["tool_choice"] = (
                    {"type": "none"}
                    if tool_choice == "none"
                    else {"type": "auto"}
                )
        payload.update(extra)
        headers = {
            "x-api-key": api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        return WireRequest(_endpoint(base_url, "/v1/messages"), headers, payload)

    if protocol == "responses":
        payload = {
            "model": model,
            "input": _responses_input(messages),
        }
        if temperature is not None:
            payload["temperature"] = temperature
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
        headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}
        return WireRequest(_endpoint(base_url, "/v1/responses"), headers, payload)

    payload = {
        "model": model,
        "messages": list(messages),
        "stream": stream,
    }
    if temperature is not None:
        payload["temperature"] = temperature
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if tools:
        payload["tools"] = list(tools)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
    payload.update(extra)
    headers = {"Authorization": f"Bearer {api_key}", "content-type": "application/json"}
    return WireRequest(_endpoint(base_url, "/v1/chat/completions"), headers, payload)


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

    if protocol == "anthropic":
        kind = payload.get("type")
        if kind == "content_block_delta":
            delta = payload.get("delta") or {}
            if delta.get("type") == "thinking_delta":
                return [("reasoning", delta.get("thinking") or "")]
            if delta.get("type") == "text_delta":
                return [("content", delta.get("text") or "")]
            return []
        if kind == "message_delta":
            usage = payload.get("usage") or {}
            events: list[tuple[str, Any]] = []
            if usage:
                events.append(
                    (
                        "usage",
                        {
                            "tokens_in": int(usage.get("input_tokens") or 0),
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
                            "tokens_in": int(usage.get("input_tokens") or 0),
                            "tokens_out": int(usage.get("output_tokens") or 0),
                        },
                    )
                ]
            return []
        return []

    if protocol == "responses":
        kind = payload.get("type")
        if kind == "response.output_text.delta":
            return [("content", payload.get("delta") or "")]
        if kind in {"response.reasoning_summary_text.delta", "response.reasoning_text.delta"}:
            return [("reasoning", payload.get("delta") or "")]
        if kind == "response.output_item.done":
            item = payload.get("item") or {}
            if item.get("type") == "function_call":
                return [
                    (
                        "tool",
                        {
                            "id": item.get("call_id") or item.get("id") or "",
                            "name": item.get("name") or "",
                            "arguments": item.get("arguments") or "{}",
                        },
                    )
                ]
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

    choices = payload.get("choices") or []
    if not choices:
        usage = payload.get("usage") or {}
        if usage:
            return [
                (
                    "usage",
                    {
                        "tokens_in": int(usage.get("prompt_tokens") or 0),
                        "tokens_out": int(usage.get("completion_tokens") or 0),
                    },
                )
            ]
        return []
    delta = choices[0].get("delta") or {}
    events = []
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


def parse_response(protocol: Protocol, payload: dict[str, Any]) -> ParsedResponse:
    """解析非流式响应。"""
    if protocol == "anthropic":
        content = ""
        reasoning = ""
        tool_calls: list[dict[str, Any]] = []
        for block in payload.get("content") or []:
            if block.get("type") == "text":
                content += block.get("text") or ""
            elif block.get("type") == "thinking":
                reasoning += block.get("thinking") or ""
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    {
                        "id": block.get("id") or "",
                        "name": block.get("name") or "",
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    }
                )
        usage = payload.get("usage") or {}
        return ParsedResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            tokens_in=int(usage.get("input_tokens") or 0),
            tokens_out=int(usage.get("output_tokens") or 0),
        )

    if protocol == "responses":
        content = payload.get("output_text") or ""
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
            elif item.get("type") == "function_call":
                tool_calls.append(
                    {
                        "id": item.get("call_id") or item.get("id") or "",
                        "name": item.get("name") or "",
                        "arguments": item.get("arguments") or "{}",
                    }
                )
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
    usage = payload.get("usage") or {}
    return ParsedResponse(
        content=message.get("content") or "",
        reasoning=str(message.get("reasoning_content") or message.get("reasoning") or ""),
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

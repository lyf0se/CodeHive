"""原生多云模型协议适配（#21）：Gemini / Vertex AI / AWS Bedrock / Azure OpenAI.

零第三方 SDK 依赖，全部基于 Python 标准库（``hmac`` / ``hashlib`` / ``struct`` / ``zlib`` /
``urllib.parse`` / ``datetime``）与既有 ``httpx`` 流式传输实现：

1. **Google Gemini**（Google AI Studio ``generateContent`` / ``streamGenerateContent?alt=sse``）；
2. **Google Vertex AI**（``publishers/google/models/...:generateContent``，Bearer OAuth/ADC 鉴权）；
3. **AWS Bedrock**（Converse / ConverseStream + 纯标准库 AWS SigV4 签名与二进制 EventStream 解码）；
4. **Azure OpenAI**（Deployment 路径、``api-version`` 查询参数与 ``api-key`` / Entra ID Bearer 鉴权）。

模块设计遵循无循环导入原则：仅依赖标准库与 ``app.ai.http`` / ``app.ai.capabilities`` /
``app.ai.types``，绝不在顶层导入 ``app.agent.*``。
"""

from __future__ import annotations

import asyncio
import copy
import datetime as _dt
import hashlib
import hmac
import json
import os
import re
import struct
import uuid
import zlib
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx

from app.ai.http import (
    apply_auth_headers,
    ascii_safe_headers,
    iter_sse_lines,
    merge_headers,
    sanitize_outbound_text,
)
from app.ai.types import (
    AgentMessage,
    ContentBlock,
    StreamEnd,
    StreamError,
    StreamEvent,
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

NATIVE_PROTOCOLS = frozenset({"gemini", "vertex", "bedrock", "azure"})

DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_BEDROCK_REGION = "us-east-1"
DEFAULT_AZURE_API_VERSION = "2024-10-21"

_PROTOCOL_ALIASES: dict[str, str] = {
    "google": "gemini",
    "google_gemini": "gemini",
    "gemini_ai": "gemini",
    "vertex_ai": "vertex",
    "google_vertex": "vertex",
    "aws_bedrock": "bedrock",
    "bedrock_converse": "bedrock",
    "azure_openai": "azure",
}

_GEMINI_UNSUPPORTED_SCHEMA_KEYS = frozenset(
    {
        "$schema",
        "$id",
        "$anchor",
        "$comment",
        "$defs",
        "$ref",
        "definitions",
        "const",
        "default",
        "title",
        "additionalProperties",
        "unevaluatedProperties",
        "exclusiveMinimum",
        "exclusiveMaximum",
    }
)
_OFFICIAL_BEDROCK_HOST_RE = re.compile(
    r"^bedrock(?:-runtime)?(?:-fips)?\.([a-z0-9](?:[a-z0-9-]*[a-z0-9])?)\.amazonaws\.com(?:\.cn)?$"
)
MAX_AWS_EVENTSTREAM_FRAME_BYTES = 16 * 1024 * 1024
MAX_AWS_EVENTSTREAM_HEADERS_BYTES = 128 * 1024


def resolve_native_protocol_alias(value: str | None) -> str:
    """将常见别名归一化为标准协议标识。"""
    cleaned = str(value or "").strip().lower()
    return _PROTOCOL_ALIASES.get(cleaned, cleaned)


def _strip_auth_conflict_headers(headers: dict[str, str]) -> dict[str, str]:
    """剥离跨协议可能冲突的旧鉴权头。"""
    conflict_keys = {"authorization", "x-api-key", "x-goog-api-key", "api-key"}
    return {k: v for k, v in headers.items() if k.lower() not in conflict_keys}


def _finalize_pair(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    return (
        sanitize_outbound_text(url),
        ascii_safe_headers(sanitize_outbound_text(headers)),
        sanitize_outbound_text(payload),
    )


# ---------------------------------------------------------------------------
# 消息转换辅助：同时兼容 OpenAI dict 列表与强类型 LLMMessage 列表
# ---------------------------------------------------------------------------


def _msg_role(msg: Any) -> str:
    if isinstance(msg, Mapping):
        return str(msg.get("role") or "user")
    return str(getattr(msg, "role", "user") or "user")


def _msg_content(msg: Any) -> Any:
    if isinstance(msg, Mapping):
        return msg.get("content")
    return getattr(msg, "content", "")


def _msg_tool_calls(msg: Any) -> list[dict[str, Any]]:
    if isinstance(msg, Mapping):
        raw = msg.get("tool_calls") or []
        return [dict(item) for item in raw if isinstance(item, Mapping)]
    raw = getattr(msg, "tool_calls", None) or []
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, Mapping):
            out.append(dict(item))
        else:
            out.append(
                {
                    "id": str(getattr(item, "id", "") or ""),
                    "type": "function",
                    "function": {
                        "name": str(getattr(item, "name", "") or ""),
                        "arguments": json.dumps(
                            getattr(item, "arguments", {}) or {}, ensure_ascii=False
                        ),
                    },
                }
            )
    return out


def _msg_tool_call_id(msg: Any) -> str:
    if isinstance(msg, Mapping):
        return str(msg.get("tool_call_id") or "")
    return str(getattr(msg, "tool_call_id", "") or "")


def _validate_http_endpoint(raw_url: str, *, allow_empty_default: str = "") -> str:
    """校验出站基础端点包含合法 ``http(s)://`` 协议与主机名，防止空或相对路径误拼接。"""
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        if allow_empty_default:
            return allow_empty_default
        raise ValueError("端点 base_url 不能为空，请填写完整的 https:// URL")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"非法的 HTTP 端点 URL: {cleaned}")
    return cleaned


def _validate_model_segment(model: str) -> str:
    """校验模型 ID 非空且不含路径穿越、控制字符、查询串或锚点字符。"""
    cleaned = str(model or "").strip()
    if not cleaned:
        raise ValueError("model 不能为空")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("model 包含非法控制字符")
    if any(ch in cleaned for ch in ("?", "#", "\\")):
        raise ValueError("model 不允许包含 ?, # 或反斜杠")
    parts = [seg for seg in cleaned.split("/") if seg != ""]
    if not parts or any(seg in {".", ".."} for seg in parts):
        raise ValueError("model 不允许包含 . 或 .. 路径穿越片段")
    return cleaned


def is_official_aws_bedrock_endpoint(base_url: str) -> bool:
    """严格判断端点是否为官方 AWS Bedrock（含中国区与 FIPS）HTTPS 主机。"""
    parsed = urlsplit(str(base_url or "").strip())
    if parsed.scheme.lower() != "https" or parsed.port not in (None, 443):
        return False
    host = (parsed.hostname or "").lower()
    return bool(_OFFICIAL_BEDROCK_HOST_RE.fullmatch(host))


def _msg_name(msg: Any) -> str:
    if isinstance(msg, Mapping):
        return str(msg.get("tool_name") or msg.get("name") or "")
    return str(getattr(msg, "tool_name", "") or getattr(msg, "name", "") or "")


def _msg_images(msg: Any) -> tuple[Any, ...]:
    """统一提取普通消息图片 ``images`` 与工具结果图片 ``tool_images``。"""
    out: list[Any] = []
    for attr in ("images", "tool_images"):
        raw = msg.get(attr) if isinstance(msg, Mapping) else getattr(msg, attr, None)
        if isinstance(raw, (list, tuple)):
            out.extend(raw)
    return tuple(out)


def _image_to_inline_data(img: Any) -> tuple[str, str] | None:
    """提取 ``(mime_type, base64_data)``；不支持外链抓取，仅处理内联 base64/data URL。"""
    if isinstance(img, Mapping):
        data = str(img.get("data") or "").strip()
        mime = str(img.get("mime_type") or img.get("media_type") or "image/png").strip()
        if not data and isinstance(img.get("image_url"), Mapping):
            url_val = str(img["image_url"].get("url") or "")
            if url_val.startswith("data:") and ";base64," in url_val:
                hdr, b64 = url_val.split(";base64,", 1)
                return (hdr[5:] or "image/png"), b64
        if data:
            return mime or "image/png", data
        return None
    data = str(getattr(img, "data", "") or "").strip()
    mime = str(
        getattr(img, "mime_type", "") or getattr(img, "media_type", "") or "image/png"
    ).strip()
    if data:
        return mime or "image/png", data
    return None


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, Mapping) and item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content)


def _parse_json_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, Mapping):
        return dict(raw_args)
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}
        try:
            loaded = json.loads(stripped)
            return loaded if isinstance(loaded, dict) else {"value": loaded}
        except json.JSONDecodeError:
            return {}
    return {}


def clean_schema_for_gemini(
    schema: Any,
    *,
    _depth: int = 0,
    _seen: set[int] | None = None,
) -> Any:
    """递归剥离 Gemini API 不支持的 JSON Schema 关键字，防环与超深栈溢出。"""
    if _depth > 32:
        raise ValueError("JSON Schema 超出 Gemini 转换最大嵌套深度 (32)")
    active_seen = _seen if _seen is not None else set()
    if isinstance(schema, list):
        return [
            clean_schema_for_gemini(item, _depth=_depth + 1, _seen=active_seen) for item in schema
        ]
    if not isinstance(schema, Mapping):
        return copy.deepcopy(schema)

    node_id = id(schema)
    if node_id in active_seen:
        raise ValueError("cyclic JSON Schema is not supported for Gemini")
    active_seen.add(node_id)
    try:
        out: dict[str, Any] = {}
        for key, val in schema.items():
            if key in _GEMINI_UNSUPPORTED_SCHEMA_KEYS:
                if key == "const" and "enum" not in out:
                    out["enum"] = [val]
                continue
            if key == "oneOf" and isinstance(val, list):
                non_null = [
                    b for b in val if not (isinstance(b, Mapping) and b.get("type") == "null")
                ]
                has_null = len(non_null) < len(val)
                if len(non_null) == 1 and isinstance(non_null[0], Mapping):
                    sub = clean_schema_for_gemini(non_null[0], _depth=_depth + 1, _seen=active_seen)
                    if isinstance(sub, dict):
                        if has_null:
                            sub["nullable"] = True
                        out.update(sub)
                elif non_null:
                    out["anyOf"] = [
                        clean_schema_for_gemini(b, _depth=_depth + 1, _seen=active_seen)
                        for b in non_null
                    ]
                    if has_null:
                        out["nullable"] = True
                continue
            if key == "type" and isinstance(val, list):
                non_null = [str(item) for item in val if item != "null"]
                out["type"] = non_null[0] if non_null else "string"
                if "null" in val:
                    out["nullable"] = True
                continue
            if key == "properties" and isinstance(val, Mapping):
                out["properties"] = {
                    str(k): clean_schema_for_gemini(v, _depth=_depth + 1, _seen=active_seen)
                    for k, v in val.items()
                }
                continue
            out[key] = clean_schema_for_gemini(val, _depth=_depth + 1, _seen=active_seen)
        return out
    finally:
        active_seen.discard(node_id)


# ---------------------------------------------------------------------------
# Google Gemini / Vertex AI
# ---------------------------------------------------------------------------


def build_gemini_url(
    base_url: str,
    model: str,
    *,
    stream: bool,
    is_vertex: bool = False,
) -> str:
    """构造 Gemini / Vertex AI 请求端点 URL（密钥仅走请求头，绝不写入 URL）。"""
    action = "streamGenerateContent" if stream else "generateContent"
    cleaned_model = _validate_model_segment((model or "").strip().lstrip("/"))
    if cleaned_model.startswith("models/"):
        cleaned_model = _validate_model_segment(cleaned_model.removeprefix("models/"))
    # 整段编码模型名，禁止含 "/" 的模型名注入额外子路径段。
    quoted_model = quote(cleaned_model, safe="")

    if is_vertex:
        raw = _validate_http_endpoint(base_url, allow_empty_default="")
    else:
        raw = _validate_http_endpoint(base_url, allow_empty_default=DEFAULT_GEMINI_BASE_URL)

    parsed_base = urlsplit(raw)
    base_path = parsed_base.path.rstrip("/")

    # 如果调用方已传入完整动作路径则原样保留（按需切换 stream/non-stream）。
    if base_path.endswith(":generateContent") or base_path.endswith(":streamGenerateContent"):
        prefix = base_path.rsplit(":", 1)[0]
        final_path = f"{prefix}:{action}"
    elif "/models/" in base_path and base_path.split("/models/", 1)[1]:
        final_path = f"{base_path}:{action}"
    elif base_path.endswith("/models"):
        final_path = f"{base_path}/{quoted_model}:{action}"
    elif is_vertex:
        if "/publishers/" in base_path:
            final_path = f"{base_path}/models/{quoted_model}:{action}"
        else:
            final_path = f"{base_path}/publishers/google/models/{quoted_model}:{action}"
    else:
        # Gemini AI Studio：自动补齐 /v1beta（若用户已包含 /v1 或 /v1beta 则保留）
        if re.search(r"/v1(?:beta\d*)?$", base_path):
            final_path = f"{base_path}/models/{quoted_model}:{action}"
        else:
            final_path = f"{base_path}/v1beta/models/{quoted_model}:{action}"

    q_items = parse_qsl(parsed_base.query, keep_blank_values=True)
    if stream:
        q_items = [(k, v) for k, v in q_items if k != "alt"] + [("alt", "sse")]
    return urlunsplit((parsed_base.scheme, parsed_base.netloc, final_path, urlencode(q_items), ""))


def _gemini_parts_from_content(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, list):
        parts: list[dict[str, Any]] = []
        for item in content:
            if not isinstance(item, Mapping):
                if item is not None:
                    parts.append({"text": str(item)})
                continue
            itype = item.get("type")
            if itype == "text":
                text_val = str(item.get("text") or "")
                if text_val:
                    parts.append({"text": text_val})
            elif itype == "image_url":
                url_val = str(
                    (
                        (item.get("image_url") or {})
                        if isinstance(item.get("image_url"), Mapping)
                        else {}
                    ).get("url")
                    or ""
                )
                if url_val.startswith("data:") and ";base64," in url_val:
                    header, b64 = url_val.split(";base64,", 1)
                    mime = header[5:] or "image/png"
                    parts.append({"inlineData": {"mimeType": mime, "data": b64}})
                elif url_val:
                    parts.append({"fileData": {"fileUri": url_val}})
            elif itype in {"image", "input_image"}:
                parts.append({"text": "[image]"})
        return parts or [{"text": " "}]
    text = _content_to_text(content)
    return [{"text": text or " "}]


def _build_gemini_contents(
    messages: Sequence[Any],
    *,
    system_prompt: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    sys_parts: list[str] = []
    if system_prompt and system_prompt.strip():
        sys_parts.append(system_prompt.strip())

    # 跟踪 tool_call_id -> function_name，供后续 tool 角色转 functionResponse。
    call_id_to_name: dict[str, str] = {}
    contents: list[dict[str, Any]] = []

    def _append(role: str, parts: list[dict[str, Any]]) -> None:
        if not parts:
            return
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": list(parts)})

    for msg in messages:
        role = _msg_role(msg)
        if role == "system":
            txt = _content_to_text(_msg_content(msg)).strip()
            if txt:
                sys_parts.append(txt)
            continue
        if role == "assistant":
            parts: list[dict[str, Any]] = []
            txt = _content_to_text(_msg_content(msg))
            if txt:
                parts.append({"text": txt})
            for tc in _msg_tool_calls(msg):
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                tc_id = str(tc.get("id") or "")
                if tc_id and fn_name:
                    call_id_to_name[tc_id] = fn_name
                parts.append(
                    {
                        "functionCall": {
                            "name": fn_name,
                            "args": _parse_json_args(fn.get("arguments")),
                        }
                    }
                )
            _append("model", parts or [{"text": " "}])
            continue
        if role == "tool":
            tc_id = _msg_tool_call_id(msg)
            fn_name = _msg_name(msg) or call_id_to_name.get(tc_id) or "tool"
            raw_out = _content_to_text(_msg_content(msg))
            try:
                parsed_out = json.loads(raw_out) if raw_out.strip() else {"result": ""}
                resp_obj = parsed_out if isinstance(parsed_out, dict) else {"result": parsed_out}
            except json.JSONDecodeError:
                resp_obj = {"result": raw_out}
            tool_parts: list[dict[str, Any]] = [
                {
                    "functionResponse": {
                        "name": fn_name,
                        "response": resp_obj,
                    }
                }
            ]
            for img in _msg_images(msg):
                inline = _image_to_inline_data(img)
                if inline is not None:
                    tool_parts.append({"inlineData": {"mimeType": inline[0], "data": inline[1]}})
            _append("user", tool_parts)
            continue
        user_parts = _gemini_parts_from_content(_msg_content(msg))
        img_parts: list[dict[str, Any]] = []
        for img in _msg_images(msg):
            inline = _image_to_inline_data(img)
            if inline is not None:
                img_parts.append({"inlineData": {"mimeType": inline[0], "data": inline[1]}})
        if img_parts:
            if user_parts == [{"text": " "}]:
                user_parts = img_parts
            else:
                user_parts = [*user_parts, *img_parts]
        _append("user", user_parts)

    if not contents:
        contents.append({"role": "user", "parts": [{"text": " "}]})
    elif contents[0].get("role") != "user":
        # Gemini 要求对话首条必须为 user 角色；若历史以 model 开头则前置占位。
        contents.insert(0, {"role": "user", "parts": [{"text": " "}]})

    return "\n\n".join(sys_parts), contents


def build_gemini_wire(
    *,
    is_vertex: bool,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[Any],
    system_prompt: str = "",
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool = True,
    tools: Sequence[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    extra_body: dict[str, Any] | None = None,
    auth_headers: dict[str, str] | None = None,
    custom_headers: dict[str, str] | None = None,
    thinking_level: str | None = None,
    thinking_budget: int | None = None,
    constraint_extra: dict[str, Any] | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """构造 Gemini / Vertex AI 请求三元组 ``(url, headers, payload)``。"""
    combined_system, contents = _build_gemini_contents(messages, system_prompt=system_prompt)
    payload: dict[str, Any] = {"contents": contents}
    if combined_system:
        payload["systemInstruction"] = {"parts": [{"text": combined_system}]}

    gen_cfg: dict[str, Any] = {}
    if temperature is not None:
        gen_cfg["temperature"] = temperature
    if max_tokens is not None:
        gen_cfg["maxOutputTokens"] = int(max_tokens)
    if thinking_level and thinking_level != "off":
        t_cfg: dict[str, Any] = {"includeThoughts": True}
        if thinking_budget is not None and thinking_budget > 0:
            t_cfg["thinkingBudget"] = int(thinking_budget)
        gen_cfg["thinkingConfig"] = t_cfg
    if constraint_extra:
        gc_extra = constraint_extra.get("generationConfig")
        if isinstance(gc_extra, Mapping):
            gen_cfg.update(dict(gc_extra))
    if gen_cfg:
        payload["generationConfig"] = gen_cfg

    if extra_body:
        extra = dict(extra_body)
        if isinstance(extra.get("generationConfig"), Mapping) and isinstance(
            payload.get("generationConfig"), dict
        ):
            extra_gc = dict(extra.pop("generationConfig"))
            payload["generationConfig"] = {**extra_gc, **payload["generationConfig"]}
        for k, v in extra.items():
            if k not in payload:
                payload[k] = v

    if tools:
        decls = []
        for t in tools:
            if not (isinstance(t, Mapping) and isinstance(t.get("function"), Mapping)):
                continue
            cleaned_params = clean_schema_for_gemini(
                t["function"].get("parameters") or {"type": "object", "properties": {}}
            )
            decl_item: dict[str, Any] = {
                "name": str(t["function"]["name"]),
                "description": str(t["function"].get("description") or ""),
            }
            if isinstance(cleaned_params, Mapping) and (
                cleaned_params.get("properties") or cleaned_params.get("type") != "object"
            ):
                decl_item["parameters"] = cleaned_params
            decls.append(decl_item)
        if decls:
            payload["tools"] = [{"functionDeclarations": decls}]
        if tool_choice is not None and tool_choice != "auto":
            mode = "AUTO"
            if tool_choice == "none":
                mode = "NONE"
            elif tool_choice == "required":
                mode = "ANY"
            payload["toolConfig"] = {"functionCallingConfig": {"mode": mode}}

    headers = merge_headers({"content-type": "application/json"}, custom_headers)
    static_key = str(api_key or "").strip()
    if auth_headers is not None:
        headers = apply_auth_headers(_strip_auth_conflict_headers(headers), auth_headers)
    elif static_key:
        if is_vertex:
            headers = apply_auth_headers(
                _strip_auth_conflict_headers(headers),
                {"Authorization": f"Bearer {static_key}"},
            )
        else:
            headers = apply_auth_headers(
                _strip_auth_conflict_headers(headers),
                {"x-goog-api-key": static_key},
            )

    url = build_gemini_url(base_url, model, stream=stream, is_vertex=is_vertex)
    return _finalize_pair(url, headers, payload)


def parse_gemini_stream_chunk(chunk: dict[str, Any]) -> list[tuple[str, Any]]:
    """解析单条 Gemini / Vertex SSE JSON chunk。"""
    if isinstance(chunk.get("error"), Mapping):
        err = chunk["error"]
        # 保留 code 与 status（如 429、RESOURCE_EXHAUSTED、503、UNAVAILABLE），避免下游重试判定丢失分类信号。
        meta_parts = [
            str(err.get(k)).strip()
            for k in ("code", "status")
            if err.get(k) not in (None, "") and str(err.get(k)).strip()
        ]
        msg = str(err.get("message") or "").strip()
        prefix = f"[{'/'.join(meta_parts)}]" if meta_parts else ""
        if prefix and msg:
            err_text = f"{prefix} {msg}"
        elif prefix or msg:
            err_text = prefix or msg
        else:
            err_text = str(err)
        return [("error", err_text)]
    prompt_fb = chunk.get("promptFeedback")
    if isinstance(prompt_fb, Mapping) and prompt_fb.get("blockReason"):
        return [("error", f"Gemini prompt blocked: {prompt_fb['blockReason']}")]

    events: list[tuple[str, Any]] = []
    usage = chunk.get("usageMetadata")
    if isinstance(usage, Mapping):
        prompt_toks = int(usage.get("promptTokenCount") or 0)
        cached_toks = int(usage.get("cachedContentTokenCount") or 0)
        cand_toks = int(usage.get("candidatesTokenCount") or 0)
        thoughts_toks = int(usage.get("thoughtsTokenCount") or 0)
        events.append(
            (
                "usage",
                {
                    "tokens_in": max(0, prompt_toks - cached_toks),
                    "tokens_out": cand_toks + thoughts_toks,
                    "cache_read_tokens": cached_toks,
                },
            )
        )

    candidates = chunk.get("candidates") or []
    if not candidates or not isinstance(candidates[0], Mapping):
        return events

    cand = candidates[0]
    if cand.get("finishReason"):
        events.append(("finish_reason", str(cand["finishReason"])))

    content = cand.get("content") or {}
    parts = content.get("parts") or []
    for part in parts:
        if not isinstance(part, Mapping):
            continue
        if part.get("thought") and part.get("text"):
            events.append(("reasoning", str(part["text"])))
            continue
        if "text" in part and part.get("text"):
            events.append(("content", str(part["text"])))
        fn_call = part.get("functionCall")
        if isinstance(fn_call, Mapping):
            args_obj = fn_call.get("args")
            args_str = (
                json.dumps(args_obj, ensure_ascii=False)
                if isinstance(args_obj, Mapping)
                else str(args_obj or "{}")
            )
            events.append(
                (
                    "tool",
                    {
                        "id": str(fn_call.get("id") or f"call_{uuid.uuid4().hex[:10]}"),
                        "name": str(fn_call.get("name") or ""),
                        "arguments": args_str,
                    },
                )
            )
    return events


def parse_gemini_response(payload: dict[str, Any]) -> dict[str, Any]:
    """解析非流式 Gemini / Vertex 响应字典。"""
    if isinstance(payload.get("promptFeedback"), Mapping) and payload["promptFeedback"].get(
        "blockReason"
    ):
        raise ValueError(f"Gemini prompt blocked: {payload['promptFeedback']['blockReason']}")
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    candidates = payload.get("candidates") or []
    if candidates and isinstance(candidates[0], Mapping):
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        for part in parts:
            if not isinstance(part, Mapping):
                continue
            if part.get("thought") and part.get("text"):
                reasoning_parts.append(str(part["text"]))
            elif part.get("text"):
                content_parts.append(str(part["text"]))
            fn_call = part.get("functionCall")
            if isinstance(fn_call, Mapping):
                args_obj = fn_call.get("args")
                tool_calls.append(
                    {
                        "id": str(fn_call.get("id") or f"call_{uuid.uuid4().hex[:10]}"),
                        "name": str(fn_call.get("name") or ""),
                        "arguments": (
                            json.dumps(args_obj, ensure_ascii=False)
                            if isinstance(args_obj, Mapping)
                            else str(args_obj or "{}")
                        ),
                    }
                )

    usage = payload.get("usageMetadata") or {}
    prompt_toks = int(usage.get("promptTokenCount") or 0)
    cached_toks = int(usage.get("cachedContentTokenCount") or 0)
    cand_toks = int(usage.get("candidatesTokenCount") or 0)
    thoughts_toks = int(usage.get("thoughtsTokenCount") or 0)
    return {
        "content": "".join(content_parts),
        "reasoning": "".join(reasoning_parts),
        "tool_calls": tool_calls,
        "tokens_in": max(0, prompt_toks - cached_toks),
        "tokens_out": cand_toks + thoughts_toks,
    }


# ---------------------------------------------------------------------------
# AWS Bedrock Converse + 纯标准库 SigV4 签名 + 二进制 EventStream 解码
# ---------------------------------------------------------------------------


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_signing_key(secret_key: str, date_stamp: str, region: str, service: str) -> bytes:
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    return _hmac_sha256(k_service, "aws4_request")


def sign_aws_sigv4(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "bedrock",
    session_token: str = "",
    amz_date: str | None = None,
) -> dict[str, str]:
    """使用纯标准库对请求生成 AWS Signature Version 4 签名头。"""
    parsed = urlsplit(url)
    now_iso = amz_date or _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now_iso[:8]

    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or "").lower()
    if parsed.port is not None and not (
        (scheme == "https" and parsed.port == 443) or (scheme == "http" and parsed.port == 80)
    ):
        host_header = f"{hostname}:{parsed.port}"
    else:
        host_header = hostname
    payload_hash = hashlib.sha256(body).hexdigest()

    # 先进行 ASCII 头安全清洗，保证参与 SigV4 签名的头值与真实 httpx 线缆字节完全一致。
    cleaned_headers = ascii_safe_headers(dict(headers))
    drop = {"authorization", "x-amz-date", "x-amz-content-sha256", "x-amz-security-token", "host"}
    signed_input: dict[str, str] = {
        k.lower(): " ".join(str(v).strip().split())
        for k, v in cleaned_headers.items()
        if k.lower() not in drop
    }
    signed_input["host"] = host_header
    signed_input["x-amz-date"] = now_iso
    signed_input["x-amz-content-sha256"] = payload_hash
    if session_token:
        signed_input["x-amz-security-token"] = session_token

    sorted_header_keys = sorted(signed_input.keys())
    canonical_headers = "".join(f"{k}:{signed_input[k]}\n" for k in sorted_header_keys)
    signed_headers = ";".join(sorted_header_keys)

    # Canonical URI 与 QueryString
    raw_path = parsed.path or "/"
    canonical_uri = quote(raw_path, safe="/-_.~")
    query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
    query_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    canonical_query = "&".join(
        f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in query_pairs
    )

    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            now_iso,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _sigv4_signing_key(secret_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {k: v for k, v in cleaned_headers.items() if k.lower() not in drop}
    out["x-amz-date"] = now_iso
    out["x-amz-content-sha256"] = payload_hash
    if session_token:
        out["x-amz-security-token"] = session_token
    out["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out


def infer_bedrock_region(base_url: str, extra_headers: Mapping[str, str] | None = None) -> str:
    """从自定义请求头、Bedrock URL 主机名或环境变量推断 AWS Region。"""
    if extra_headers:
        for k, v in extra_headers.items():
            if k.lower() in {"x-aws-region", "x-bedrock-region"} and str(v).strip():
                return str(v).strip()
    host = (urlsplit(base_url or "").hostname or "").lower()
    m = _OFFICIAL_BEDROCK_HOST_RE.fullmatch(host)
    if m:
        return m.group(1)
    env_region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    return env_region.strip() or DEFAULT_BEDROCK_REGION


def parse_bedrock_credentials(
    api_key: str,
    base_url: str,
    extra_headers: Mapping[str, str] | None = None,
    *,
    allow_env_fallback: bool = True,
) -> tuple[str, dict[str, str]]:
    """解析 Bedrock 凭证形态：返回 ``("sigv4"|"bearer"|"none", dict)``。

    安全红线：
    - 仅官方 Bedrock 域名（``*.amazonaws.com(.cn)``）且显式允许回退时才读取宿主机 AWS 环境变量；
    - 命中 ``AWS_ACCESS_KEY_ID`` 且存在配对 ``AWS_SECRET_ACCESS_KEY`` 时自动组装 SigV4，
      绝不把裸 ``AKIA...`` 当作 ``Bearer`` 发往网络。
    """
    region = infer_bedrock_region(base_url, extra_headers)
    key = str(api_key or "").strip()
    if key and ":" in key and not key.startswith("ABSK"):
        parts = key.split(":", 2)
        if len(parts) >= 2 and parts[0].strip() and parts[1].strip():
            return (
                "sigv4",
                {
                    "access_key": parts[0].strip(),
                    "secret_key": parts[1].strip(),
                    "session_token": parts[2].strip() if len(parts) == 3 else "",
                    "region": region,
                },
            )
    official = is_official_aws_bedrock_endpoint(base_url)
    env_ak = os.environ.get("AWS_ACCESS_KEY_ID", "").strip()
    env_sk = os.environ.get("AWS_SECRET_ACCESS_KEY", "").strip()
    is_bare_ak = bool(re.fullmatch(r"(?:AKIA|ASIA)[0-9A-Z]{16}", key))
    if (not key or is_bare_ak) and allow_env_fallback and official:
        matched_ak = (
            key if (is_bare_ak and (not env_ak or key == env_ak)) else ("" if key else env_ak)
        )
        if matched_ak and env_sk:
            return (
                "sigv4",
                {
                    "access_key": matched_ak,
                    "secret_key": env_sk,
                    "session_token": os.environ.get("AWS_SESSION_TOKEN", "").strip(),
                    "region": region,
                },
            )
        if is_bare_ak:
            return "none", {}
        return "none", {}
    if not key or is_bare_ak:
        return "none", {}
    return "bearer", {"token": key}


def build_bedrock_url(base_url: str, model: str, *, stream: bool) -> str:
    """构造 AWS Bedrock Converse / ConverseStream URL。"""
    action = "converse-stream" if stream else "converse"
    default_url = f"https://bedrock-runtime.{DEFAULT_BEDROCK_REGION}.amazonaws.com"
    raw = _validate_http_endpoint(base_url, allow_empty_default=default_url)
    parsed = urlsplit(raw)
    path = parsed.path.rstrip("/")
    if path.endswith("/converse") or path.endswith("/converse-stream"):
        final_path = f"{path.rsplit('/', 1)[0]}/{action}"
    elif "/model/" in path and path.split("/model/", 1)[1]:
        final_path = f"{path}/{action}"
    else:
        cleaned_model = _validate_model_segment(model)
        quoted_model = quote(cleaned_model, safe="")
        final_path = f"{path}/model/{quoted_model}/{action}"
    return urlunsplit((parsed.scheme, parsed.netloc, final_path, parsed.query, ""))


def _bedrock_image_blocks(msg: Any) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for img in _msg_images(msg):
        inline = _image_to_inline_data(img)
        if inline is None:
            continue
        mime, b64 = inline
        fmt = mime.split("/", 1)[-1].lower()
        if fmt == "jpg":
            fmt = "jpeg"
        if fmt not in {"png", "jpeg", "gif", "webp"}:
            fmt = "png"
        blocks.append({"image": {"format": fmt, "source": {"bytes": b64}}})
    return blocks


def _build_bedrock_messages(
    messages: Sequence[Any],
    *,
    system_prompt: str = "",
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    sys_blocks: list[dict[str, str]] = []
    if system_prompt and system_prompt.strip():
        sys_blocks.append({"text": system_prompt.strip()})

    converted: list[dict[str, Any]] = []

    def _append(role: str, content_blocks: list[dict[str, Any]]) -> None:
        if not content_blocks:
            return
        if converted and converted[-1]["role"] == role:
            converted[-1]["content"].extend(content_blocks)
        else:
            converted.append({"role": role, "content": list(content_blocks)})

    for msg in messages:
        role = _msg_role(msg)
        if role == "system":
            txt = _content_to_text(_msg_content(msg)).strip()
            if txt:
                sys_blocks.append({"text": txt})
            continue
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            txt = _content_to_text(_msg_content(msg))
            if txt:
                blocks.append({"text": txt})
            for tc in _msg_tool_calls(msg):
                fn = tc.get("function") or {}
                blocks.append(
                    {
                        "toolUse": {
                            "toolUseId": str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
                            "name": str(fn.get("name") or ""),
                            "input": _parse_json_args(fn.get("arguments")),
                        }
                    }
                )
            _append("assistant", blocks or [{"text": " "}])
            continue
        if role == "tool":
            tc_id = _msg_tool_call_id(msg)
            raw_out = _content_to_text(_msg_content(msg))
            is_err = bool(
                msg.get("is_error") if isinstance(msg, Mapping) else getattr(msg, "is_error", False)
            )
            tr_content: list[dict[str, Any]] = [
                {"text": raw_out or " "},
                *_bedrock_image_blocks(msg),
            ]
            tool_res: dict[str, Any] = {
                "toolUseId": tc_id or "tool_call",
                "content": tr_content,
            }
            if is_err:
                tool_res["status"] = "error"
            _append("user", [{"toolResult": tool_res}])
            continue
        txt = _content_to_text(_msg_content(msg))
        user_blocks: list[dict[str, Any]] = []
        if txt:
            user_blocks.append({"text": txt})
        user_blocks.extend(_bedrock_image_blocks(msg))
        _append("user", user_blocks or [{"text": " "}])

    if not converted:
        converted.append({"role": "user", "content": [{"text": " "}]})
    elif converted[0]["role"] != "user":
        converted.insert(0, {"role": "user", "content": [{"text": " "}]})
    return sys_blocks, converted


def serialize_wire_json(payload: dict[str, Any]) -> bytes:
    """与 ``httpx`` ``json=payload`` 完全等价的紧凑 UTF-8 JSON 序列化，确保 SigV4 哈希一致。"""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
        "utf-8"
    )


def build_bedrock_wire(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: Sequence[Any],
    system_prompt: str = "",
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool = True,
    tools: Sequence[dict[str, Any]] | None = None,
    tool_choice: str | dict[str, Any] | None = None,
    extra_body: dict[str, Any] | None = None,
    auth_headers: dict[str, str] | None = None,
    custom_headers: dict[str, str] | None = None,
    constraint_prompt: str = "",
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """构造 AWS Bedrock Converse / ConverseStream 请求三元组（支持 Bearer 与 SigV4）。"""
    effective_sys = system_prompt or ""
    if constraint_prompt:
        effective_sys = f"{effective_sys}\n\n{constraint_prompt}".strip()
    sys_blocks, conv_messages = _build_bedrock_messages(messages, system_prompt=effective_sys)

    payload: dict[str, Any] = {"messages": conv_messages}
    if sys_blocks:
        payload["system"] = sys_blocks

    inf_cfg: dict[str, Any] = {}
    if temperature is not None:
        inf_cfg["temperature"] = temperature
    if max_tokens is not None:
        inf_cfg["maxTokens"] = int(max_tokens)
    if inf_cfg:
        payload["inferenceConfig"] = inf_cfg

    if tools and tool_choice != "none":
        tool_specs = [
            {
                "toolSpec": {
                    "name": str(t["function"]["name"]),
                    "description": str(t["function"].get("description") or ""),
                    "inputSchema": {"json": t["function"].get("parameters") or {"type": "object"}},
                }
            }
            for t in tools
            if isinstance(t, Mapping) and isinstance(t.get("function"), Mapping)
        ]
        if tool_specs:
            tool_cfg: dict[str, Any] = {"tools": tool_specs}
            if tool_choice == "required":
                tool_cfg["toolChoice"] = {"any": {}}
            elif tool_choice == "auto":
                tool_cfg["toolChoice"] = {"auto": {}}
            elif isinstance(tool_choice, Mapping):
                fn_obj = (
                    tool_choice.get("function")
                    if isinstance(tool_choice.get("function"), Mapping)
                    else {}
                )
                chosen_name = str(
                    (fn_obj or {}).get("name") or tool_choice.get("name") or ""
                ).strip()
                if chosen_name:
                    tool_cfg["toolChoice"] = {"tool": {"name": chosen_name}}
            payload["toolConfig"] = tool_cfg

    if extra_body:
        payload.update(dict(extra_body))

    url = build_bedrock_url(base_url, model, stream=stream)
    headers = merge_headers({"content-type": "application/json"}, custom_headers)

    if auth_headers:
        headers = apply_auth_headers(_strip_auth_conflict_headers(headers), auth_headers)
    elif auth_headers is not None and not str(api_key or "").strip():
        # 显式传入 auth_headers={} 且无静态 api_key（例如 auth_type="none"）：严禁回退宿主 AWS 环境变量。
        headers = _strip_auth_conflict_headers(headers)
    else:
        allow_env = (auth_headers is None) and is_official_aws_bedrock_endpoint(base_url)
        mode, creds = parse_bedrock_credentials(
            api_key,
            base_url,
            headers,
            allow_env_fallback=allow_env
            or (bool(api_key) and is_official_aws_bedrock_endpoint(base_url)),
        )
        if mode == "bearer":
            headers = apply_auth_headers(
                _strip_auth_conflict_headers(headers),
                {"Authorization": f"Bearer {creds['token']}"},
            )
        elif mode == "sigv4":
            headers = _strip_auth_conflict_headers(headers)
            # 先对出站负载做统一代理对清洗再按真实线缆字节签名，保证签名绝对匹配。
            cleaned_payload = sanitize_outbound_text(payload)
            body_bytes = serialize_wire_json(cleaned_payload)
            headers = sign_aws_sigv4(
                "POST",
                sanitize_outbound_text(url),
                headers,
                body_bytes,
                access_key=creds["access_key"],
                secret_key=creds["secret_key"],
                region=creds["region"],
                session_token=creds.get("session_token", ""),
            )
            return _finalize_pair(url, headers, cleaned_payload)
        else:
            headers = _strip_auth_conflict_headers(headers)

    return _finalize_pair(url, headers, payload)


def decode_aws_eventstream_frames(
    raw_bytes: bytes | bytearray,
) -> list[tuple[dict[str, str], bytes]]:
    """从完整或累积字节缓冲区解码 AWS EventStream 二进制帧，返回 ``[(headers, payload), ...]``。"""
    frames, _ = _consume_aws_eventstream_buffer(raw_bytes)
    return frames


def _consume_aws_eventstream_buffer(
    buffer: bytes | bytearray,
) -> tuple[list[tuple[dict[str, str], bytes]], bytearray]:
    """增量消费 AWS EventStream 缓冲区，先校验 prelude CRC 与帧上限再缓冲解包。"""
    frames: list[tuple[dict[str, str], bytes]] = []
    offset = 0
    length = len(buffer)
    mv = memoryview(buffer)

    while offset + 12 <= length:
        total_len, headers_len, prelude_crc = struct.unpack_from(">III", mv, offset)
        expected_prelude_crc = zlib.crc32(mv[offset : offset + 8]) & 0xFFFFFFFF
        if prelude_crc != expected_prelude_crc:
            raise ValueError("AWS EventStream prelude CRC 校验失败")
        if (
            total_len < 16
            or total_len > MAX_AWS_EVENTSTREAM_FRAME_BYTES
            or headers_len > MAX_AWS_EVENTSTREAM_HEADERS_BYTES
            or headers_len > total_len - 16
        ):
            raise ValueError(
                f"非法的 AWS EventStream 帧长度: total={total_len}, headers={headers_len}"
            )
        if offset + total_len > length:
            break

        msg_crc_offset = offset + total_len - 4
        expected_msg_crc = zlib.crc32(mv[offset:msg_crc_offset]) & 0xFFFFFFFF
        (actual_msg_crc,) = struct.unpack_from(">I", mv, msg_crc_offset)
        if actual_msg_crc != expected_msg_crc:
            raise ValueError("AWS EventStream message CRC 校验失败")

        headers_start = offset + 12
        headers_end = headers_start + headers_len
        hdr_buf = bytes(mv[headers_start:headers_end])
        parsed_headers: dict[str, str] = {}
        h_off = 0
        hdr_total = len(hdr_buf)
        while h_off < hdr_total:
            name_len = hdr_buf[h_off]
            h_off += 1
            if h_off + name_len + 1 > hdr_total:
                raise ValueError("AWS EventStream header 名称越界")
            name = hdr_buf[h_off : h_off + name_len].decode("utf-8", "replace")
            h_off += name_len
            val_type = hdr_buf[h_off]
            h_off += 1
            if val_type in {0, 1}:
                parsed_headers[name] = "true" if val_type == 0 else "false"
            elif val_type == 2:
                if h_off + 1 > hdr_total:
                    raise ValueError("AWS EventStream header byte 值越界")
                h_off += 1
            elif val_type == 3:
                if h_off + 2 > hdr_total:
                    raise ValueError("AWS EventStream header short 值越界")
                h_off += 2
            elif val_type == 4:
                if h_off + 4 > hdr_total:
                    raise ValueError("AWS EventStream header int 值越界")
                h_off += 4
            elif val_type in {5, 8}:
                if h_off + 8 > hdr_total:
                    raise ValueError("AWS EventStream header long/timestamp 值越界")
                h_off += 8
            elif val_type == 6:
                if h_off + 2 > hdr_total:
                    raise ValueError("AWS EventStream header bytes 长度越界")
                (val_len,) = struct.unpack_from(">H", hdr_buf, h_off)
                h_off += 2
                if h_off + val_len > hdr_total:
                    raise ValueError("AWS EventStream header bytes 数据越界")
                h_off += val_len
            elif val_type == 7:
                if h_off + 2 > hdr_total:
                    raise ValueError("AWS EventStream header string 长度越界")
                (val_len,) = struct.unpack_from(">H", hdr_buf, h_off)
                h_off += 2
                if h_off + val_len > hdr_total:
                    raise ValueError("AWS EventStream header string 数据越界")
                parsed_headers[name] = hdr_buf[h_off : h_off + val_len].decode("utf-8", "replace")
                h_off += val_len
            elif val_type == 9:
                if h_off + 16 > hdr_total:
                    raise ValueError("AWS EventStream header uuid 值越界")
                h_off += 16
            else:
                raise ValueError(f"不支持的 AWS EventStream header 类型: {val_type}")

        payload = bytes(mv[headers_end:msg_crc_offset])
        frames.append((parsed_headers, payload))
        offset += total_len

    return frames, bytearray(mv[offset:])


def encode_aws_eventstream_frame(headers: Mapping[str, str], payload: bytes) -> bytes:
    """构造合规 AWS EventStream 二进制帧（用于测试及本地回环）。"""
    hdr_parts = bytearray()
    for name, value in headers.items():
        name_b = name.encode("utf-8")
        val_b = str(value).encode("utf-8")
        hdr_parts.append(len(name_b))
        hdr_parts.extend(name_b)
        hdr_parts.append(7)  # string header type
        hdr_parts.extend(struct.pack(">H", len(val_b)))
        hdr_parts.extend(val_b)

    headers_bytes = bytes(hdr_parts)
    total_len = 12 + len(headers_bytes) + len(payload) + 4
    prelude = struct.pack(">II", total_len, len(headers_bytes))
    prelude_crc = struct.pack(">I", zlib.crc32(prelude) & 0xFFFFFFFF)
    body = prelude + prelude_crc + headers_bytes + payload
    msg_crc = struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
    return body + msg_crc


async def iter_aws_eventstream_chunks(
    response: httpx.Response,
    *,
    idle_timeout_s: float = 0.0,
) -> AsyncIterator[dict[str, Any]]:
    """逐帧流式解码 AWS EventStream HTTP 响应并产出归一化字典。"""
    timeout = max(0.0, float(idle_timeout_s or 0.0))
    byte_iter = response.aiter_bytes()
    buf = bytearray()
    try:
        while True:
            try:
                if timeout > 0:
                    chunk = await asyncio.wait_for(byte_iter.__anext__(), timeout=timeout)
                else:
                    chunk = await byte_iter.__anext__()
            except StopAsyncIteration:
                break
            except TimeoutError as exc:
                raise httpx.ReadTimeout(
                    f"AWS Bedrock stream idle for more than {timeout:g}s"
                ) from exc
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > MAX_AWS_EVENTSTREAM_FRAME_BYTES:
                raise ValueError("AWS EventStream 缓冲帧超出 16 MiB 安全上限")
            frames, buf = _consume_aws_eventstream_buffer(buf)
            for frame_headers, frame_payload in frames:
                exc_type = frame_headers.get(":exception-type") or ""
                ev_type = frame_headers.get(":event-type") or exc_type or ""
                msg_type = frame_headers.get(":message-type") or "event"
                if frame_payload:
                    try:
                        parsed = json.loads(frame_payload.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        parsed = {"raw": frame_payload.decode("utf-8", "replace")}
                else:
                    parsed = {}
                if not isinstance(parsed, dict):
                    parsed = {"value": parsed}
                if msg_type == "exception" or exc_type:
                    msg = str(parsed.get("message") or exc_type or "Bedrock exception")
                    yield {
                        "error": f"{exc_type}: {msg}" if exc_type and exc_type not in msg else msg,
                        "exception_type": exc_type,
                    }
                elif ev_type:
                    yield {ev_type: parsed}
                else:
                    yield parsed
        if len(buf) > 0:
            raise ValueError("AWS EventStream 响应流在完整帧结束前被截断")
    finally:
        aclose = getattr(byte_iter, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:  # noqa: BLE001
                pass


def parse_bedrock_stream_chunk(chunk: dict[str, Any]) -> list[tuple[str, Any]]:
    """解析单条 Bedrock ConverseStream 事件（兼容 EventStream 解包字典与直出 SSE 包装）。"""
    if "error" in chunk:
        return [("error", str(chunk["error"]))]
    for err_key in (
        "internalServerException",
        "modelStreamErrorException",
        "validationException",
        "throttlingException",
        "serviceUnavailableException",
    ):
        if isinstance(chunk.get(err_key), Mapping):
            err_obj = chunk[err_key]
            msg = str(err_obj.get("message") or "").strip()
            return [("error", f"{err_key}: {msg}" if msg else err_key)]

    events: list[tuple[str, Any]] = []

    cbs = chunk.get("contentBlockStart")
    if isinstance(cbs, Mapping):
        start = cbs.get("start") or {}
        tool_use = start.get("toolUse")
        if isinstance(tool_use, Mapping):
            events.append(
                (
                    "tool",
                    {
                        "index": int(cbs.get("contentBlockIndex") or 0),
                        "id": str(tool_use.get("toolUseId") or f"call_{uuid.uuid4().hex[:10]}"),
                        "name": str(tool_use.get("name") or ""),
                        "arguments": "",
                    },
                )
            )

    cbd = chunk.get("contentBlockDelta")
    if isinstance(cbd, Mapping):
        idx = int(cbd.get("contentBlockIndex") or 0)
        delta = cbd.get("delta") or {}
        if isinstance(delta, Mapping):
            if delta.get("text"):
                events.append(("content", str(delta["text"])))
            rc = delta.get("reasoningContent")
            if isinstance(rc, Mapping) and rc.get("text"):
                events.append(("reasoning", str(rc["text"])))
            tu = delta.get("toolUse")
            if isinstance(tu, Mapping) and tu.get("input") is not None:
                events.append(
                    (
                        "tool",
                        {
                            "index": idx,
                            "arguments": str(tu["input"]),
                        },
                    )
                )

    stop = chunk.get("messageStop")
    if isinstance(stop, Mapping) and stop.get("stopReason"):
        events.append(("finish_reason", str(stop["stopReason"])))

    meta = chunk.get("metadata")
    if isinstance(meta, Mapping):
        usage = meta.get("usage")
        if isinstance(usage, Mapping):
            events.append(
                (
                    "usage",
                    {
                        "tokens_in": int(usage.get("inputTokens") or 0),
                        "tokens_out": int(usage.get("outputTokens") or 0),
                        "cache_read_tokens": int(usage.get("cacheReadInputTokens") or 0),
                        "cache_write_tokens": int(usage.get("cacheWriteInputTokens") or 0),
                    },
                )
            )
    return events


def parse_bedrock_response(payload: dict[str, Any]) -> dict[str, Any]:
    """解析非流式 AWS Bedrock Converse API 响应。"""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    message = ((payload.get("output") or {}).get("message")) or {}
    for block in message.get("content") or []:
        if not isinstance(block, Mapping):
            continue
        if block.get("text"):
            content_parts.append(str(block["text"]))
        rc = block.get("reasoningContent")
        if isinstance(rc, Mapping):
            rtxt = rc.get("reasoningText")
            if isinstance(rtxt, Mapping) and rtxt.get("text"):
                reasoning_parts.append(str(rtxt["text"]))
        tu = block.get("toolUse")
        if isinstance(tu, Mapping):
            inp = tu.get("input")
            tool_calls.append(
                {
                    "id": str(tu.get("toolUseId") or f"call_{uuid.uuid4().hex[:10]}"),
                    "name": str(tu.get("name") or ""),
                    "arguments": (
                        json.dumps(inp, ensure_ascii=False)
                        if isinstance(inp, Mapping)
                        else str(inp or "{}")
                    ),
                }
            )

    usage = payload.get("usage") or {}
    return {
        "content": "".join(content_parts),
        "reasoning": "".join(reasoning_parts),
        "tool_calls": tool_calls,
        "tokens_in": int(usage.get("inputTokens") or 0),
        "tokens_out": int(usage.get("outputTokens") or 0),
    }


# ---------------------------------------------------------------------------
# Azure OpenAI
# ---------------------------------------------------------------------------


def build_azure_url(
    base_url: str,
    model: str,
    *,
    api_version: str = DEFAULT_AZURE_API_VERSION,
) -> str:
    """构造 Azure OpenAI Chat Completions 端点并补齐 ``api-version`` 查询参数。"""
    raw = _validate_http_endpoint(base_url, allow_empty_default="")
    parsed = urlsplit(raw)
    q_items = parse_qsl(parsed.query, keep_blank_values=True)
    has_ver = any(k == "api-version" and v for k, v in q_items)
    ver = api_version.strip() or DEFAULT_AZURE_API_VERSION
    if not has_ver:
        q_items = [(k, v) for k, v in q_items if k != "api-version"] + [("api-version", ver)]

    path = parsed.path.rstrip("/")
    cleaned_model = _validate_model_segment(model)
    quoted_model = quote(cleaned_model, safe="")
    if path.endswith("/chat/completions"):
        final_path = path
    elif "/openai/deployments/" in path:
        final_path = f"{path}/chat/completions"
    elif path.endswith("/openai") or path.endswith("/openai/v1"):
        base_openai = path[:-3] if path.endswith("/openai/v1") else path
        final_path = f"{base_openai}/deployments/{quoted_model}/chat/completions"
    else:
        final_path = f"{path}/openai/deployments/{quoted_model}/chat/completions"

    return urlunsplit((parsed.scheme, parsed.netloc, final_path, urlencode(q_items), ""))


def build_azure_auth_headers(api_key: str) -> dict[str, str]:
    key = str(api_key or "").strip()
    if not key:
        return {}
    return {"api-key": key}


# ---------------------------------------------------------------------------
# 流式统一消费辅助（供 stream.py 调用，支持 Gemini / Vertex / Bedrock）
# ---------------------------------------------------------------------------


async def consume_native_stream(
    response: httpx.Response,
    *,
    proto: str,
    provider: str,
    model: str,
    abort_event: asyncio.Event | None,
    idle_timeout_s: float = 0.0,
    route_metadata: dict[str, Any] | None = None,
) -> AsyncIterator[StreamEvent]:
    """统一消费 Gemini / Vertex（SSE JSON）与 Bedrock（EventStream 二进制 / SSE）流。"""
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_buffers: dict[int, dict[str, Any]] = {}
    usage = Usage()
    stop_reason = "stop"
    resolved_model = model

    content_type = (response.headers.get("content-type") or "").lower()

    async def _chunk_iterator() -> AsyncIterator[dict[str, Any]]:
        if proto == "bedrock" and "eventstream" in content_type:
            async for item in iter_aws_eventstream_chunks(response, idle_timeout_s=idle_timeout_s):
                yield item
            return
        async for raw_line in iter_sse_lines(response, idle_timeout_s=idle_timeout_s):
            if not raw_line or not raw_line.startswith("data:"):
                continue
            data_str = raw_line[5:].strip()
            if not data_str or data_str == "[DONE]":
                if data_str == "[DONE]":
                    break
                continue
            try:
                parsed = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                yield parsed

    try:
        async for chunk in _chunk_iterator():
            if abort_event is not None and abort_event.is_set():
                stop_reason = "aborted"
                break

            if chunk.get("modelVersion"):
                resolved_model = str(chunk["modelVersion"])

            if proto in {"gemini", "vertex"}:
                ev_list = parse_gemini_stream_chunk(chunk)
            else:
                ev_list = parse_bedrock_stream_chunk(chunk)

            for kind, val in ev_list:
                if kind == "error":
                    from app.ai.stream import is_retryable_provider_error

                    err_msg = str(val)
                    retryable = is_retryable_provider_error(err_msg)
                    yield StreamError(error=err_msg, retryable=retryable)
                    return
                if kind == "reasoning":
                    piece = str(val)
                    thinking_parts.append(piece)
                    yield ThinkingDelta(delta=piece)
                elif kind == "content":
                    piece = str(val)
                    text_parts.append(piece)
                    yield TextDelta(delta=piece)
                elif kind == "finish_reason":
                    stop_reason = str(val).lower()
                elif kind == "usage" and isinstance(val, dict):
                    usage = Usage(
                        input_tokens=int(val.get("tokens_in") or usage.input_tokens),
                        output_tokens=int(val.get("tokens_out") or usage.output_tokens),
                        cache_read_tokens=int(
                            val.get("cache_read_tokens") or usage.cache_read_tokens
                        ),
                        cache_write_tokens=int(
                            val.get("cache_write_tokens") or usage.cache_write_tokens
                        ),
                    )
                elif kind == "tool" and isinstance(val, dict):
                    if proto in {"gemini", "vertex"}:
                        call_idx = len(tool_buffers)
                        call_id = str(val.get("id") or f"call_{uuid.uuid4().hex[:10]}")
                        call_name = str(val.get("name") or "")
                        args_str = str(val.get("arguments") or "{}")
                        tool_buffers[call_idx] = {
                            "id": call_id,
                            "name": call_name,
                            "args": args_str,
                        }
                        yield ToolCallStart(id=call_id, name=call_name, index=call_idx)
                        yield ToolCallDelta(id=call_id, arguments_delta=args_str, index=call_idx)
                    else:
                        idx = int(val.get("index") or 0)
                        buf = tool_buffers.setdefault(
                            idx,
                            {
                                "id": str(val.get("id") or f"call_{uuid.uuid4().hex[:10]}"),
                                "name": str(val.get("name") or ""),
                                "args": "",
                                "started": False,
                            },
                        )
                        if val.get("id"):
                            buf["id"] = str(val["id"])
                        if val.get("name"):
                            buf["name"] = str(val["name"])
                        if not buf.get("started") and buf["name"]:
                            buf["started"] = True
                            yield ToolCallStart(id=buf["id"], name=buf["name"], index=idx)
                        if val.get("arguments"):
                            piece = str(val["arguments"])
                            buf["args"] += piece
                            yield ToolCallDelta(id=buf["id"], arguments_delta=piece, index=idx)
    except (ValueError, IndexError, struct.error) as exc:
        yield StreamError(error=f"原生流解码失败: {exc}", retryable=True)
        return

    tool_calls: list[ToolCallBlock] = []
    if tool_buffers:
        from app.ai.stream import parse_tool_call_arguments

        for idx in sorted(tool_buffers):
            buf = tool_buffers[idx]
            if not buf.get("name"):
                continue
            raw_args = buf.get("args") or "{}"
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

    full_text = "".join(text_parts)
    full_thinking = "".join(thinking_parts)
    blocks: list[ContentBlock] = []
    if full_thinking:
        blocks.append(ThinkingBlock(thinking=full_thinking))
    if full_text:
        blocks.append(TextBlock(text=full_text))
    blocks.extend(tool_calls)

    metadata: dict[str, Any] = {
        "provider": provider,
        "model": resolved_model,
        "protocol": proto,
        "stop_reason": stop_reason,
    }
    if route_metadata:
        metadata.update(
            {
                "route_reason": route_metadata.get("route_reason", ""),
                "routed_model": route_metadata.get("routed_model", ""),
                "fallback_used": bool(route_metadata.get("fallback_used", False)),
            }
        )
    yield StreamEnd(
        message=AgentMessage(role="assistant", blocks=blocks, metadata=metadata),
        usage=usage,
        stop_reason=stop_reason,
        model=resolved_model,
    )

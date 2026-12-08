from __future__ import annotations

import asyncio
import json
import logging
import struct
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Sequence

import httpx

from app.ai.capabilities import ModelCapabilities, resolve_capabilities
from app.ai.catalog import get_llm_provider
from app.ai.credentials import CredentialProvider, resolve_credential_provider
from app.ai.native_protocols import (
    iter_aws_eventstream_chunks,
    parse_bedrock_stream_chunk,
)
from app.ai.protocols import (
    WireRequest,
    build_request,
    normalize_protocol,
    parse_response,
    parse_stream_event,
)
from app.ai.http import (
    get_http_client,
    iter_sse_lines,
    parse_retry_after,
    redact_url_credentials,
    resolve_custom_headers,
)
from app.ai.runtime import (
    AIConfig,
    current,
    pin_route,
    record_route_outcome,
    resolve_route,
)
from app.ai.stream import is_retryable_provider_error
from app.ai.structured_output import (
    OutputConstraint,
    build_constraint_payload,
    validate_constrained_output,
)
from app.core.errors import AppError

# 网关偶发断连（Server disconnected）会直接让一次 coder 调用失败，
# 进而污染整臂实验。传输层失败与 5xx 重试一次，429 按 Retry-After 退避
# （至多再等 2 次），4xx 立即返回。
LLM_MAX_ATTEMPTS = 2
LLM_RETRY_BACKOFF = 1.0
LLM_MAX_RATE_LIMIT_RETRIES = 2

logger = logging.getLogger(__name__)


def _is_terminal_sse_payload(protocol: str, raw: str) -> bool:
    """判断单帧 SSE data 是否携带协议级正常终止信号，过滤空流/静默截断。"""
    if raw == "[DONE]":
        return True
    try:
        payload = json.loads(raw)
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    if protocol == "anthropic":
        kind = payload.get("type")
        if kind == "message_stop":
            return True
        if kind == "message_delta":
            delta = payload.get("delta")
            return isinstance(delta, dict) and bool(delta.get("stop_reason"))
        return False
    if protocol == "responses":
        return payload.get("type") in {"response.completed", "response.incomplete"}
    if protocol in {"gemini", "vertex"}:
        candidates = payload.get("candidates")
        if isinstance(candidates, list) and candidates:
            return any(isinstance(c, dict) and bool(c.get("finishReason")) for c in candidates)
        return False
    if protocol == "bedrock":
        return isinstance(payload.get("messageStop"), dict)
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        return isinstance(first, dict) and bool(first.get("finish_reason"))
    return False


def _upstream_error_detail(status: int, body: str, model: str) -> str:
    """把上游错误体压成一行人话，便于在 UI/日志里直接定位。

    典型情况：401 invalid key、402 余额不足、404 model not found、429 限流。
    只保留上游 message 字段，去掉噪音字段。
    """
    message = ""
    try:
        payload = json.loads(body)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            message = error
        if not message and isinstance(payload, dict):
            message = str(payload.get("message") or "")
    except (ValueError, TypeError):
        message = body.strip()
    message = " ".join(message.split())[:240]
    hint = ""
    if status == 401:
        hint = "（API 密钥无效或已过期，请在设置 → AI 模型 里重新填写）"
    elif status == 402:
        hint = "（账户余额不足）"
    elif status == 404:
        hint = "（模型不存在或该账号无权访问）"
    elif status == 429:
        hint = "（触发限流，请稍后重试）"
    return f"上游返回 HTTP {status}{hint}：{message or '无响应体'} [model={model}]"


@dataclass(slots=True)
class LLMResult:
    content: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    # 审计 #28：路由可解释性；不含密钥。
    route_metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class ToolLLMResult:
    content: str
    model: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls: list[ToolCall] | None = None
    # 推理模型的思考过程（deepseek-reasoner 的 reasoning_content 等）。
    reasoning: str = ""
    # 上游返回的服务档位（OpenAI Chat 流式尾块 service_tier）。
    service_tier: str = ""
    # 审计 #28：路由可解释性；不含密钥。
    route_metadata: dict[str, Any] = field(default_factory=dict)


def _json_payload(response: httpx.Response) -> dict[str, Any]:
    """解析 JSON；网关返回 HTML 错误页时给出可读错误而不是裸 ValueError。"""
    try:
        data = response.json()
    except ValueError as exc:
        raise AppError(
            502,
            "llm_bad_response",
            "LLM gateway returned a non-JSON response",
            {"body": response.text[:300]},
        ) from exc
    if not isinstance(data, dict):
        raise AppError(
            502,
            "llm_bad_response",
            "LLM gateway returned an unexpected JSON shape",
        )
    return data


async def _post_chat(url: str, headers: dict[str, str], payload: dict[str, Any]) -> httpx.Response:
    """POST 一次 chat 请求：共享客户端；传输层失败或 5xx 重试一次；
    429 按 Retry-After 退避（至多 2 次）。"""
    client = get_http_client()
    last_error: Exception | None = None
    rate_limit_retries = 0
    attempt = 0
    while True:
        try:
            response = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            last_error = exc
            response = None
        else:
            if response.status_code == 429:
                if rate_limit_retries >= LLM_MAX_RATE_LIMIT_RETRIES:
                    return response
                rate_limit_retries += 1
                await asyncio.sleep(max(parse_retry_after(response), LLM_RETRY_BACKOFF))
                attempt += 1
                continue
            if response.status_code < 500:
                return response
            last_error = None
            if attempt + 1 >= LLM_MAX_ATTEMPTS:
                return response
        if attempt + 1 >= LLM_MAX_ATTEMPTS + LLM_MAX_RATE_LIMIT_RETRIES:
            break
        if last_error is not None or response is None:
            await asyncio.sleep(LLM_RETRY_BACKOFF)
        attempt += 1
    raise AppError(
        502,
        "llm_unreachable",
        f"LLM request failed: {redact_url_credentials(last_error)}",
    )


def _merge_nested_dicts(base: dict[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, val in extra.items():
        if isinstance(val, Mapping) and isinstance(out.get(key), Mapping):
            out[key] = _merge_nested_dicts(dict(out[key]), val)
        else:
            out[key] = val
    return out


class LLMGateway:
    """Thin OpenAI-compatible chat client (Qwen, DeepSeek, Kimi, GLM, Ollama, ...)."""

    def __init__(
        self,
        config: AIConfig | None = None,
        credential_provider: CredentialProvider | None = None,
    ) -> None:
        self.config = config or current()
        self._credential_provider = credential_provider

    def credential_provider(self) -> CredentialProvider:
        """返回当前网关使用的凭证提供器（优先注入实例，否则按配置推导）。"""
        if self._credential_provider is None:
            self._credential_provider = resolve_credential_provider(self.config)
        return self._credential_provider

    @property
    def configured(self) -> bool:
        return self.credential_provider().is_configured()

    def model_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> str:
        """解析角色/请求原因对应的物理模型（旧签名保持不变）。"""
        model, _metadata = resolve_route(
            self.config,
            role=role,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
        )
        return model

    def route_for(
        self,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> tuple[str, dict[str, Any]]:
        """解析模型并返回路由元数据 ``(model, metadata)``。"""
        model, metadata = resolve_route(
            self.config,
            role=role,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
        )
        return model, metadata

    def capabilities_for(
        self, role: str | None = None, *, model: str | None = None
    ) -> ModelCapabilities:
        """推导指定角色（或显式模型）的通用能力画像，对齐实时目录缓存与预设。"""
        from app.ai.model_directory import (
            extract_authoritative_live_limits,
            get_cached_live_models,
        )

        model = model or self.model_for(role)
        is_primary_model = model == self.config.llm_model
        preset = get_llm_provider(self.config.llm_provider)
        pm = next((item for item in (preset.models if preset else ()) if item.id == model), None)
        live_meta: dict[str, Any] = {}
        try:
            cached = get_cached_live_models()
            for bucket in (self.config.llm_profile_id, self.config.llm_provider):
                if bucket and bucket in cached:
                    for entry in cached[bucket]:
                        if isinstance(entry, dict) and entry.get("model_id") == model:
                            live_meta = entry
                            break
                if live_meta:
                    break
        except Exception:
            live_meta = {}
        live_ctx, live_max = extract_authoritative_live_limits(live_meta)
        return resolve_capabilities(
            model,
            provider=self.config.llm_provider,
            protocol=self._protocol,
            catalog_context=(
                (self.config.llm_context_tokens if is_primary_model else None)
                or (live_ctx if isinstance(live_ctx, int) and live_ctx > 0 else None)
                or (pm.context_tokens if pm and pm.context_tokens > 0 else None)
            ),
            catalog_max_output=(
                (self.config.llm_max_output_tokens if is_primary_model else None)
                or (live_max if isinstance(live_max, int) and live_max > 0 else None)
                or (pm.max_output_tokens if pm and pm.max_output_tokens > 0 else None)
            ),
            catalog_reasoning=(
                live_meta.get("is_reasoning")
                if isinstance(live_meta.get("is_reasoning"), bool)
                else (pm.reasoning if pm is not None else None)
            ),
            catalog_thinking_level_map=(
                live_meta.get("thinking_level_map")
                if isinstance(live_meta.get("thinking_level_map"), dict)
                else (pm.thinking_level_map if pm is not None else None)
            ),
            catalog_input_modalities=(
                live_meta.get("input_modalities")
                if isinstance(live_meta.get("input_modalities"), list)
                else (pm.input_modalities if pm is not None else None)
            ),
            catalog_pricing=(
                live_meta.get("pricing")
                if isinstance(live_meta.get("pricing"), dict)
                else (pm.pricing if pm is not None else None)
            ),
            catalog_adaptive_thinking=(pm.adaptive_thinking if pm is not None else None),
            # 网关路径同样要透传实时目录/预设的缓存 TTL，否则 long 档 1h
            # 缓存无法按 3600s 排程，预热会退化成短缓存节奏（P1-9）。
            catalog_prompt_cache_ttl_short_s=(
                live_meta.get("prompt_cache_ttl_short_s")
                if isinstance(live_meta.get("prompt_cache_ttl_short_s"), int)
                and live_meta.get("prompt_cache_ttl_short_s") > 0
                else (pm.prompt_cache_ttl_short_s if pm is not None else None)
            ),
            catalog_prompt_cache_ttl_long_s=(
                live_meta.get("prompt_cache_ttl_long_s")
                if isinstance(live_meta.get("prompt_cache_ttl_long_s"), int)
                and live_meta.get("prompt_cache_ttl_long_s") > 0
                else (pm.prompt_cache_ttl_long_s if pm is not None else None)
            ),
        )

    @property
    def _protocol(self):
        return normalize_protocol(getattr(self.config, "llm_protocol", "openai"))

    def _wire(
        self,
        *,
        messages,
        model: str,
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
        tools=None,
        tool_choice=None,
        extra: dict | None = None,
        auth_headers: dict[str, str] | None = None,
        capabilities: ModelCapabilities | None = None,
    ) -> WireRequest:
        """按当前协议构造 URL/头/请求体（三种 wire 差异都在 protocols 里）。"""
        config = self.config
        preset = get_llm_provider(self.config.llm_provider)
        extra_body = dict(preset.extra_body) if preset is not None else {}
        if extra:
            extra_body = _merge_nested_dicts(extra_body, extra)
        auth_type = str(getattr(config, "llm_auth_type", "api_key") or "api_key").strip().lower()
        effective_api_key = config.llm_api_key if auth_type == "api_key" else ""
        # 当鉴权模式不是 api_key（如 none/oauth）时，显式传入空鉴权头字典以阻断 Bedrock 宿主环境变量回退。
        resolved_auth = auth_headers
        if resolved_auth is None and auth_type != "api_key":
            resolved_auth = {}
        return build_request(
            self._protocol,
            base_url=config.llm_base_url,
            api_key=effective_api_key,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra_body=extra_body,
            auth_headers=resolved_auth,
            custom_headers=resolve_custom_headers(config),
            cache_retention=str(getattr(config, "llm_cache_retention", "short") or "short"),
            capabilities=capabilities,
        )

    async def _prepare_wire(
        self,
        *,
        messages,
        role: str | None,
        temperature: float | None,
        max_tokens: int | None,
        stream: bool,
        tools=None,
        tool_choice=None,
        extra: dict | None = None,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
        route_metadata: dict | None = None,
    ) -> tuple[str, WireRequest]:
        """异步获取鉴权头与模型能力画像，构造完整的 wire 请求。"""
        route_metadata = route_metadata if route_metadata is not None else {}
        if not route_metadata:
            model, resolved = self.route_for(
                role,
                reason=reason,
                session_id=session_id,
                round_index=round_index,
            )
            route_metadata.update(resolved)
        # 单次调用内模型固定：直接采用本次解析结果，不写进程内状态。
        model = pin_route(route_metadata, session_id=session_id, round_index=round_index)
        capabilities = self.capabilities_for(role, model=model)
        auth_headers = await self.credential_provider().get_headers(self._protocol)
        resolved_max_tokens = (
            max_tokens if max_tokens is not None else self._default_max_tokens(role, model=model)
        )
        wire = self._wire(
            messages=messages,
            model=model,
            temperature=self.config.llm_temperature if temperature is None else temperature,
            max_tokens=resolved_max_tokens,
            stream=stream,
            tools=tools,
            tool_choice=tool_choice,
            extra=extra,
            auth_headers=auth_headers,
            capabilities=capabilities,
        )
        return model, wire

    def _default_max_tokens(self, role: str | None = None, *, model: str | None = None) -> int:
        """默认输出上限：综合全局配置与模型能力画像，并受目录显式上限约束。"""
        capabilities = self.capabilities_for(role, model=model)
        limit = max(self.config.llm_max_tokens, capabilities.max_output_tokens)
        if (
            self.config.llm_max_output_tokens
            and (model or self.model_for(role)) == self.config.llm_model
        ):
            limit = min(limit, self.config.llm_max_output_tokens)
        return max(64, limit)

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
        response_schema: dict[str, Any] | None = None,
        schema_name: str = "response",
        strict_schema: bool = True,
        grammar: str | None = None,
        grammar_syntax: Literal["lark", "regex"] = "lark",
        validate_output: bool = False,
        output_constraint: OutputConstraint | None = None,
    ) -> LLMResult:
        if not self.configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        constraint = output_constraint
        if constraint is None:
            if response_schema is not None:
                constraint = OutputConstraint(
                    mode="json_schema",
                    schema=response_schema,
                    name=schema_name,
                    strict=strict_schema,
                )
            elif grammar and grammar.strip():
                constraint = OutputConstraint(
                    mode="grammar",
                    grammar=grammar,
                    grammar_syntax=grammar_syntax,
                )
            elif json_mode:
                constraint = OutputConstraint(mode="json_object")

        json_extra: dict[str, Any] | None = None
        eff_messages = list(messages)
        if constraint is not None:
            constraint_extra, fallback_hint = build_constraint_payload(self._protocol, constraint)
            json_extra = constraint_extra or None
            if fallback_hint:
                if eff_messages and eff_messages[0].get("role") == "system":
                    first = dict(eff_messages[0])
                    prev_sys = str(first.get("content") or "").rstrip()
                    first["content"] = (
                        f"{prev_sys}\n\n{fallback_hint}" if prev_sys else fallback_hint
                    )
                    eff_messages[0] = first
                else:
                    eff_messages.insert(0, {"role": "system", "content": fallback_hint})

        route_metadata: dict[str, Any] = {}
        model, wire = await self._prepare_wire(
            messages=eff_messages,
            role=role,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            extra=json_extra,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
            route_metadata=route_metadata,
        )
        try:
            response = await _post_chat(wire.url, wire.headers, wire.payload)
        except AppError as exc:
            if exc.code == "llm_unreachable":
                record_route_outcome(
                    self.config,
                    reason=reason,
                    session_id=session_id,
                    success=False,
                    retryable=True,
                )
            raise

        if response.status_code >= 400:
            body_snippet = response.text[:1000]
            error_text = _upstream_error_detail(response.status_code, body_snippet, model)
            record_route_outcome(
                self.config,
                reason=reason,
                session_id=session_id,
                success=False,
                retryable=is_retryable_provider_error(
                    f"LLM HTTP {response.status_code}: {body_snippet}",
                    response.status_code,
                ),
            )
            raise AppError(
                502,
                "llm_error",
                error_text,
                {"status": response.status_code, "body": body_snippet},
            )

        data = _json_payload(response)
        parsed = parse_response(self._protocol, data)
        if not parsed.content and not parsed.tool_calls:
            raise AppError(502, "llm_bad_response", "unexpected LLM response shape")
        if validate_output and constraint is not None:
            ok, _validated_val, err_msg = validate_constrained_output(parsed.content, constraint)
            if not ok:
                raise AppError(
                    502,
                    "structured_output_invalid",
                    err_msg,
                    {"raw": parsed.content[:500]},
                )
        record_route_outcome(
            self.config,
            reason=reason,
            session_id=session_id,
            success=True,
            fallback_used=bool(route_metadata.get("fallback_used", False)),
        )
        if (
            (reason or "").strip().lower() == "retry"
            and bool(getattr(self.config, "upgrade_on_success", False))
            and route_metadata.get("fallback_used")
        ):
            route_metadata["upgraded_on_success"] = True
        return LLMResult(
            content=parsed.content,
            model=str(data.get("model") or model),
            tokens_in=parsed.tokens_in,
            tokens_out=parsed.tokens_out,
            route_metadata=route_metadata,
        )

    async def stream(
        self,
        messages: Sequence[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> AsyncIterator[str]:
        """OpenAI-compatible ``stream: true`` call.

        产出 ``(kind, text)``：``reasoning`` 是推理模型的思考过程
        （deepseek-reasoner 等返回的 ``reasoning_content`` / ``reasoning``），
        ``content`` 是正式回答的增量。

        Unlike :meth:`complete` this is not retried: once a token has been
        forwarded to the client a retry would duplicate the answer.
        """
        if not self.configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        route_metadata: dict[str, Any] = {}
        stream_model, wire = await self._prepare_wire(
            messages=messages,
            role=role,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
            route_metadata=route_metadata,
        )
        protocol = self._protocol
        idle_timeout_s = max(
            0.0, float(getattr(self.config, "llm_stream_idle_timeout_s", 0.0) or 0.0)
        )

        try:
            client = get_http_client()
            async with client.stream(
                "POST", wire.url, headers=wire.headers, json=wire.payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:1000]
                    record_route_outcome(
                        self.config,
                        reason=reason,
                        session_id=session_id,
                        success=False,
                        retryable=is_retryable_provider_error(
                            f"LLM HTTP {response.status_code}: {body}",
                            response.status_code,
                        ),
                    )
                    raise AppError(
                        502,
                        "llm_error",
                        _upstream_error_detail(response.status_code, body, stream_model),
                        {"status": response.status_code, "body": body},
                    )
                saw_terminal = False
                headers_obj = getattr(response, "headers", None)
                content_type = (
                    (headers_obj.get("content-type") if headers_obj else "") or ""
                ).lower()
                if protocol == "bedrock" and "eventstream" in content_type:
                    try:
                        async for chunk in iter_aws_eventstream_chunks(
                            response, idle_timeout_s=idle_timeout_s
                        ):
                            if isinstance(chunk.get("messageStop"), dict):
                                saw_terminal = True
                            for kind, value in parse_bedrock_stream_chunk(chunk):
                                if kind == "content" and value:
                                    yield "content", value
                                elif kind == "reasoning" and value:
                                    yield "reasoning", value
                                elif kind == "finish_reason":
                                    saw_terminal = True
                                elif kind == "error" and value:
                                    err_text = str(value)
                                    record_route_outcome(
                                        self.config,
                                        reason=reason,
                                        session_id=session_id,
                                        success=False,
                                        retryable=is_retryable_provider_error(err_text),
                                    )
                                    raise AppError(502, "llm_stream_error", err_text)
                    except (ValueError, IndexError, struct.error) as exc:
                        record_route_outcome(
                            self.config,
                            reason=reason,
                            session_id=session_id,
                            success=False,
                            retryable=True,
                        )
                        raise AppError(
                            502, "llm_stream_error", f"Bedrock 流解码失败: {exc}"
                        ) from exc
                else:
                    async for line in iter_sse_lines(response, idle_timeout_s=idle_timeout_s):
                        if not line or not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            saw_terminal = True
                            break
                        if _is_terminal_sse_payload(protocol, raw):
                            saw_terminal = True
                        for kind, value in parse_stream_event(protocol, raw):
                            if kind == "content" and value:
                                yield "content", value
                            elif kind == "reasoning" and value:
                                yield "reasoning", value
                            elif kind == "error" and value:
                                err_text = str(value)
                                record_route_outcome(
                                    self.config,
                                    reason=reason,
                                    session_id=session_id,
                                    success=False,
                                    retryable=is_retryable_provider_error(err_text),
                                )
                                raise AppError(502, "llm_stream_error", err_text)
                if saw_terminal:
                    record_route_outcome(
                        self.config,
                        reason=reason,
                        session_id=session_id,
                        success=True,
                        fallback_used=bool(route_metadata.get("fallback_used", False)),
                    )
        except httpx.HTTPError as exc:
            record_route_outcome(
                self.config,
                reason=reason,
                session_id=session_id,
                success=False,
                retryable=True,
            )
            raise AppError(
                502,
                "llm_unreachable",
                f"LLM request failed: {redact_url_credentials(exc)}",
            ) from exc

    async def complete_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
        _record_failure: bool = True,
    ) -> ToolLLMResult:
        """OpenAI 兼容的 tool calling；``complete()`` 的行为保持不变。"""
        if not self.configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        preset = get_llm_provider(self.config.llm_provider)
        extra = dict(preset.tool_extra_body) if preset is not None else {}
        route_metadata: dict[str, Any] = {}
        model, wire = await self._prepare_wire(
            messages=messages,
            role=role,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=False,
            tools=tools,
            tool_choice=tool_choice,
            extra=extra,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
            route_metadata=route_metadata,
        )
        try:
            response = await _post_chat(wire.url, wire.headers, wire.payload)
        except AppError as exc:
            if _record_failure and exc.code == "llm_unreachable":
                record_route_outcome(
                    self.config,
                    reason=reason,
                    session_id=session_id,
                    success=False,
                    retryable=True,
                )
            raise

        if response.status_code >= 400:
            body_snippet = response.text[:1000]
            if _record_failure:
                record_route_outcome(
                    self.config,
                    reason=reason,
                    session_id=session_id,
                    success=False,
                    retryable=is_retryable_provider_error(
                        f"LLM HTTP {response.status_code}: {body_snippet}",
                        response.status_code,
                    ),
                )
            raise AppError(
                502,
                "llm_error",
                _upstream_error_detail(response.status_code, body_snippet, model),
                {"status": response.status_code, "body": body_snippet},
            )

        data = _json_payload(response)
        parsed = parse_response(self._protocol, data)
        calls = [
            ToolCall(
                id=str(item.get("id") or ""),
                name=str(item.get("name") or ""),
                arguments=item.get("arguments")
                if isinstance(item.get("arguments"), str)
                else json.dumps(item.get("arguments") or {}, ensure_ascii=False),
            )
            for item in parsed.tool_calls
        ]
        record_route_outcome(
            self.config,
            reason=reason,
            session_id=session_id,
            success=True,
            fallback_used=bool(route_metadata.get("fallback_used", False)),
        )
        if (
            (reason or "").strip().lower() == "retry"
            and bool(getattr(self.config, "upgrade_on_success", False))
            and route_metadata.get("fallback_used")
        ):
            route_metadata["upgraded_on_success"] = True
        return ToolLLMResult(
            content=parsed.content,
            reasoning=parsed.reasoning,
            model=str(data.get("model") or model),
            tokens_in=parsed.tokens_in,
            tokens_out=parsed.tokens_out,
            tool_calls=calls,
            route_metadata=route_metadata,
        )

    async def stream_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
        *,
        reason: str | None = None,
        session_id: str = "",
        round_index: int = 0,
    ) -> AsyncIterator[tuple[str, Any]]:
        """流式调用带工具的大模型，实时 yield ("reasoning", text) 或 ("content", text)，
        结束时 yield ("result", ToolLLMResult)。
        若流式调用失败且未产出任何数据，自动 fallback 回 complete_with_tools。
        """
        if not self.configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        preset = get_llm_provider(self.config.llm_provider)
        extra = dict(preset.tool_extra_body) if preset is not None else {}
        route_metadata: dict[str, Any] = {}
        model, wire = await self._prepare_wire(
            messages=messages,
            role=role,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            tools=tools,
            tool_choice=tool_choice,
            extra=extra,
            reason=reason,
            session_id=session_id,
            round_index=round_index,
            route_metadata=route_metadata,
        )
        protocol = self._protocol
        idle_timeout_s = max(
            0.0, float(getattr(self.config, "llm_stream_idle_timeout_s", 0.0) or 0.0)
        )

        reasoning_pieces: list[str] = []
        content_pieces: list[str] = []
        tool_calls_map: dict[int, dict[str, str]] = {}
        tokens_in = 0
        tokens_out = 0
        service_tier = ""
        yielded_any = False

        saw_terminal = False
        failure_recorded = False
        try:
            client = get_http_client()
            async with client.stream(
                "POST", wire.url, headers=wire.headers, json=wire.payload
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")[:1000]
                    failure_recorded = True
                    record_route_outcome(
                        self.config,
                        reason=reason,
                        session_id=session_id,
                        success=False,
                        retryable=is_retryable_provider_error(
                            f"LLM HTTP {response.status_code}: {body}",
                            response.status_code,
                        ),
                    )
                    raise AppError(
                        502,
                        "llm_error",
                        _upstream_error_detail(response.status_code, body, model),
                        {"status": response.status_code, "body": body},
                    )

                async def _event_pairs() -> AsyncIterator[tuple[str, Any]]:
                    nonlocal saw_terminal, failure_recorded
                    headers_obj = getattr(response, "headers", None)
                    content_type = (
                        (headers_obj.get("content-type") if headers_obj else "") or ""
                    ).lower()
                    if protocol == "bedrock" and "eventstream" in content_type:
                        try:
                            async for chunk in iter_aws_eventstream_chunks(
                                response, idle_timeout_s=idle_timeout_s
                            ):
                                if isinstance(chunk.get("messageStop"), dict):
                                    saw_terminal = True
                                for pair in parse_bedrock_stream_chunk(chunk):
                                    if pair[0] == "finish_reason":
                                        saw_terminal = True
                                    yield pair
                        except (ValueError, IndexError, struct.error) as exc:
                            failure_recorded = True
                            record_route_outcome(
                                self.config,
                                reason=reason,
                                session_id=session_id,
                                success=False,
                                retryable=True,
                            )
                            raise AppError(
                                502, "llm_stream_error", f"Bedrock 流解码失败: {exc}"
                            ) from exc
                        return
                    async for line in iter_sse_lines(response, idle_timeout_s=idle_timeout_s):
                        if not line or not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            saw_terminal = True
                            break
                        if _is_terminal_sse_payload(protocol, raw):
                            saw_terminal = True
                        for pair in parse_stream_event(protocol, raw):
                            yield pair

                async for kind, value in _event_pairs():
                    if kind == "reasoning" and value:
                        reasoning_pieces.append(value)
                        yielded_any = True
                        yield "reasoning", value
                    elif kind == "content" and value:
                        content_pieces.append(value)
                        yielded_any = True
                        yield "content", value
                    elif kind == "tool" and isinstance(value, dict):
                        if "index" in value and value["index"] is not None:
                            idx = int(value["index"])
                        else:
                            call_id_hint = str(value.get("id") or "")
                            matched_idx = (
                                next(
                                    (
                                        k
                                        for k, v in tool_calls_map.items()
                                        if v.get("id") == call_id_hint
                                    ),
                                    None,
                                )
                                if call_id_hint
                                else None
                            )
                            idx = (
                                matched_idx
                                if matched_idx is not None
                                else (max(tool_calls_map) + 1 if tool_calls_map else 0)
                            )
                        entry = tool_calls_map.setdefault(
                            idx, {"id": "", "name": "", "arguments": ""}
                        )
                        if value.get("id"):
                            entry["id"] = value["id"]
                        if value.get("name"):
                            entry["name"] = value["name"]
                        if value.get("arguments"):
                            entry["arguments"] += value["arguments"]
                    elif kind == "usage" and isinstance(value, dict):
                        in_val = int(value.get("tokens_in") or 0)
                        out_val = int(value.get("tokens_out") or 0)
                        if in_val > 0:
                            tokens_in = in_val
                        if out_val > 0:
                            tokens_out = out_val
                        tier = str(value.get("service_tier") or "").strip()
                        if tier:
                            service_tier = tier
                    elif kind == "error" and value:
                        err_text = str(value)
                        failure_recorded = True
                        record_route_outcome(
                            self.config,
                            reason=reason,
                            session_id=session_id,
                            success=False,
                            retryable=is_retryable_provider_error(err_text),
                        )
                        raise AppError(502, "llm_stream_error", err_text)
        except Exception as exc:
            if isinstance(exc, httpx.HTTPError) and not failure_recorded:
                failure_recorded = True
                record_route_outcome(
                    self.config,
                    reason=reason,
                    session_id=session_id,
                    success=False,
                    retryable=True,
                )
            if not yielded_any:
                logger.warning(
                    "stream_with_tools failed before yielding; falling back to "
                    "complete_with_tools: %s",
                    redact_url_credentials(exc),
                )
                fallback_res = await self.complete_with_tools(
                    messages=messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    role=role,
                    reason="retry",
                    session_id=session_id,
                    round_index=round_index,
                    _record_failure=not failure_recorded,
                )
                if fallback_res.reasoning:
                    yield "reasoning", fallback_res.reasoning
                if fallback_res.content:
                    yield "content", fallback_res.content
                yield "result", fallback_res
                return
            if isinstance(exc, httpx.HTTPError):
                # 已产出正文后不再回退重试；统一转为脱敏后的可读错误。
                raise AppError(
                    502,
                    "llm_unreachable",
                    f"LLM request failed: {redact_url_credentials(exc)}",
                ) from exc
            raise

        calls: list[ToolCall] = []
        for idx, entry in sorted(tool_calls_map.items()):
            if entry["name"]:
                calls.append(
                    ToolCall(
                        id=entry["id"] or f"call_{idx}",
                        name=entry["name"],
                        arguments=entry["arguments"] or "{}",
                    )
                )

        full_content = "".join(content_pieces)
        full_reasoning = "".join(reasoning_pieces)
        if saw_terminal:
            record_route_outcome(
                self.config,
                reason=reason,
                session_id=session_id,
                success=True,
                fallback_used=bool(route_metadata.get("fallback_used", False)),
            )
            if (
                (reason or "").strip().lower() == "retry"
                and bool(getattr(self.config, "upgrade_on_success", False))
                and route_metadata.get("fallback_used")
            ):
                route_metadata["upgraded_on_success"] = True
        res = ToolLLMResult(
            content=full_content,
            reasoning=full_reasoning,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            tool_calls=calls if calls else None,
            service_tier=service_tier,
            route_metadata=route_metadata,
        )
        yield "result", res

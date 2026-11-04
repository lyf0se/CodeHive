from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Sequence

import httpx

from app.ai.catalog import get_llm_provider
from app.ai.http import get_http_client, parse_retry_after
from app.ai.runtime import AIConfig, current
from app.core.errors import AppError

# 网关偶发断连（Server disconnected）会直接让一次 coder 调用失败，
# 进而污染整臂实验。传输层失败与 5xx 重试一次，429 按 Retry-After 退避
# （至多再等 2 次），4xx 立即返回。
LLM_MAX_ATTEMPTS = 2
LLM_RETRY_BACKOFF = 1.0
LLM_MAX_RATE_LIMIT_RETRIES = 2

logger = logging.getLogger(__name__)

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


async def _post_chat(
    url: str, headers: dict[str, str], payload: dict[str, Any]
) -> httpx.Response:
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
                await asyncio.sleep(
                    max(parse_retry_after(response), LLM_RETRY_BACKOFF)
                )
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
    raise AppError(502, "llm_unreachable", f"LLM request failed: {last_error}")


class LLMGateway:
    """Thin OpenAI-compatible chat client (Qwen, DeepSeek, Kimi, GLM, Ollama, ...)."""

    def __init__(self, config: AIConfig | None = None) -> None:
        self.config = config or current()

    @property
    def configured(self) -> bool:
        return self.config.llm_configured

    def model_for(self, role: str | None = None) -> str:
        """Resolve a role-specific model, falling back to the global default."""
        if role:
            return self.config.role_models.get(role) or self.config.llm_model
        return self.config.llm_model

    def _default_max_tokens(self) -> int:
        """默认输出上限：模型目录登记的 max_output_tokens 会收紧全局值。"""
        limit = self.config.llm_max_tokens
        if self.config.llm_max_output_tokens:
            limit = min(limit, self.config.llm_max_output_tokens)
        return max(64, limit)

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        role: str | None = None,
    ) -> LLMResult:
        config = self.config
        if not config.llm_configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        model = self.model_for(role)
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "temperature": config.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens if max_tokens is not None else self._default_max_tokens(),
        }
        preset = get_llm_provider(config.llm_provider)
        if preset is not None:
            # Provider-specific switches (e.g. Qwen's enable_thinking) ride along
            # as extra request fields and never override the core ones.
            for key, value in preset.extra_body.items():
                payload.setdefault(key, value)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        url = f"{config.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {config.llm_api_key}"}
        response = await _post_chat(url, headers, payload)

        if response.status_code >= 400:
            raise AppError(
                502,
                "llm_error",
                _upstream_error_detail(
                    response.status_code, response.text[:1000], self.config.llm_model
                ),
                {"status": response.status_code, "body": response.text[:1000]},
            )

        data = _json_payload(response)
        try:
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AppError(502, "llm_bad_response", "unexpected LLM response shape") from exc
        usage = data.get("usage") or {}
        return LLMResult(
            content=content,
            model=data.get("model", model),
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
        )

    async def stream(
        self,
        messages: Sequence[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
    ) -> AsyncIterator[str]:
        """OpenAI-compatible ``stream: true`` call.

        产出 ``(kind, text)``：``reasoning`` 是推理模型的思考过程
        （deepseek-reasoner 等返回的 ``reasoning_content`` / ``reasoning``），
        ``content`` 是正式回答的增量。

        Unlike :meth:`complete` this is not retried: once a token has been
        forwarded to the client a retry would duplicate the answer.
        """
        config = self.config
        if not config.llm_configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        model = self.model_for(role)
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "temperature": config.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens if max_tokens is not None else self._default_max_tokens(),
            "stream": True,
        }
        preset = get_llm_provider(config.llm_provider)
        if preset is not None:
            for key, value in preset.extra_body.items():
                payload.setdefault(key, value)

        url = f"{config.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {config.llm_api_key}"}

        try:
            client = get_http_client()
            async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code >= 400:
                        body = (await response.aread()).decode("utf-8", "replace")[:1000]
                        raise AppError(
                            502,
                            "llm_error",
                            _upstream_error_detail(
                                response.status_code, body, config.llm_model
                            ),
                            {"status": response.status_code, "body": body},
                        )
                    async for line in response.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if reasoning:
                            yield "reasoning", str(reasoning)
                        content = delta.get("content")
                        if content:
                            yield "content", content
        except httpx.HTTPError as exc:
            raise AppError(502, "llm_unreachable", f"LLM request failed: {exc}") from exc

    async def complete_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        role: str | None = None,
    ) -> ToolLLMResult:
        """OpenAI 兼容的 tool calling；``complete()`` 的行为保持不变。"""
        config = self.config
        if not config.llm_configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        model = self.model_for(role)
        payload: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": tool_choice,
            "temperature": config.llm_temperature if temperature is None else temperature,
            "max_tokens": max_tokens if max_tokens is not None else self._default_max_tokens(),
        }
        preset = get_llm_provider(config.llm_provider)
        if preset is not None:
            for key, value in preset.extra_body.items():
                payload.setdefault(key, value)
            # 工具调用可能需要与普通对话不同的开关（见 ProviderPreset）。
            payload.update(preset.tool_extra_body)

        url = f"{config.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {config.llm_api_key}"}
        response = await _post_chat(url, headers, payload)

        if response.status_code >= 400:
            raise AppError(
                502,
                "llm_error",
                _upstream_error_detail(
                    response.status_code, response.text[:1000], model
                ),
                {"status": response.status_code, "body": response.text[:1000]},
            )

        data = _json_payload(response)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AppError(502, "llm_bad_response", "unexpected LLM response shape") from exc

        calls: list[ToolCall] = []
        for item in message.get("tool_calls") or []:
            function = item.get("function") or {}
            arguments = function.get("arguments")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments or {}, ensure_ascii=False)
            calls.append(
                ToolCall(
                    id=str(item.get("id") or ""),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                )
            )
        usage = data.get("usage") or {}
        return ToolLLMResult(
            content=message.get("content") or "",
            reasoning=str(
                message.get("reasoning_content") or message.get("reasoning") or ""
            ),
            model=data.get("model", model),
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            tool_calls=calls,
        )

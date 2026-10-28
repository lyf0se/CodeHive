from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Sequence

import httpx

from app.ai.catalog import get_llm_provider
from app.ai.runtime import AIConfig, current
from app.core.errors import AppError

logger = logging.getLogger(__name__)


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


class LLMGateway:
    """Thin OpenAI-compatible chat client (Qwen, DeepSeek, Kimi, GLM, Ollama, ...)."""

    def __init__(self, config: AIConfig | None = None) -> None:
        self.config = config or current()

    @property
    def configured(self) -> bool:
        return self.config.llm_configured

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        config = self.config
        if not config.llm_configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        payload: dict[str, Any] = {
            "model": config.llm_model,
            "messages": list(messages),
            "temperature": config.llm_temperature if temperature is None else temperature,
            "max_tokens": config.llm_max_tokens if max_tokens is None else max_tokens,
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
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise AppError(502, "llm_unreachable", f"LLM request failed: {exc}") from exc

        if response.status_code >= 400:
            raise AppError(
                502,
                "llm_error",
                "LLM returned an error",
                {"status": response.status_code, "body": response.text[:1000]},
            )

        data = response.json()
        try:
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise AppError(502, "llm_bad_response", "unexpected LLM response shape") from exc
        usage = data.get("usage") or {}
        return LLMResult(
            content=content,
            model=data.get("model", config.llm_model),
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
        )

    async def complete_with_tools(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
        tool_choice: str | dict[str, Any] = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ToolLLMResult:
        """OpenAI 兼容的 tool calling；``complete()`` 的行为保持不变。"""
        config = self.config
        if not config.llm_configured:
            raise AppError(503, "llm_not_configured", "No LLM API key is configured")

        payload: dict[str, Any] = {
            "model": config.llm_model,
            "messages": list(messages),
            "tools": list(tools),
            "tool_choice": tool_choice,
            "temperature": config.llm_temperature if temperature is None else temperature,
            "max_tokens": config.llm_max_tokens if max_tokens is None else max_tokens,
        }
        preset = get_llm_provider(config.llm_provider)
        if preset is not None:
            for key, value in preset.extra_body.items():
                payload.setdefault(key, value)

        url = f"{config.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {config.llm_api_key}"}
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise AppError(502, "llm_unreachable", f"LLM request failed: {exc}") from exc

        if response.status_code >= 400:
            raise AppError(
                502,
                "llm_error",
                "LLM returned an error",
                {"status": response.status_code, "body": response.text[:1000]},
            )

        data = response.json()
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
            model=data.get("model", config.llm_model),
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            tool_calls=calls,
        )

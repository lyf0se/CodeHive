"""工具定义、注册表与超长输出溢出落盘策略。"""

from __future__ import annotations

import contextvars
import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.ai.types import ImageBlock
from app.core.security import redact_secrets

DEFAULT_MAX_OUTPUT_CHARS = 8000

_ACTIVE_TOOL_CALL_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "active_tool_call_id", default=None
)


def get_active_output_sink() -> Callable[[str, str], None] | None:
    """获取当前工具调用的实时输出回调（由循环层经 ContextVar 注入）。"""
    from app.agent.loop import _ACTIVE_OUTPUT_SINK

    return _ACTIVE_OUTPUT_SINK.get()


def get_active_tool_call_id(ctx: Any | None) -> str | None:
    """获取当前协程正在执行的工具调用 ID（优先 ContextVar，兼容测试注入 state）。"""
    current_id = _ACTIVE_TOOL_CALL_ID.get()
    if current_id:
        return current_id
    state = getattr(ctx, "state", None)
    if isinstance(state, dict):
        raw = state.get("_active_tool_call_id")
        return str(raw) if raw else None
    return None


def consume_approved_dangerous_once(ctx: Any | None, allowed_tools: Sequence[str]) -> bool:
    """按 call.id 精准消费单次危险命令放行标记，兼容并发集合与旧单测字符串写法。"""
    state = getattr(ctx, "state", None)
    if not isinstance(state, dict):
        return False
    raw_approved = state.get("approved_dangerous_once")
    if not raw_approved:
        return False
    active_id = get_active_tool_call_id(ctx)
    if isinstance(raw_approved, set):
        if active_id:
            for name in allowed_tools:
                token = f"{active_id}:{name}"
                if token in raw_approved:
                    raw_approved.discard(token)
                    if not raw_approved:
                        state.pop("approved_dangerous_once", None)
                    return True
        else:
            for item in list(raw_approved):
                if item in allowed_tools or (
                    isinstance(item, str)
                    and any(item.endswith(f":{name}") for name in allowed_tools)
                ):
                    raw_approved.discard(item)
                    if not raw_approved:
                        state.pop("approved_dangerous_once", None)
                    return True
        return False
    if active_id:
        if raw_approved in {f"{active_id}:{name}" for name in allowed_tools}:
            state.pop("approved_dangerous_once", None)
            return True
    elif raw_approved in allowed_tools or (
        isinstance(raw_approved, str)
        and any(raw_approved.endswith(f":{name}") for name in allowed_tools)
    ):
        state.pop("approved_dangerous_once", None)
        return True
    return False


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """工具执行的标准内部返回体。"""

    content: str
    is_error: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    # 工具产出的图片内容块，由循环层写入 ToolResultBlock 并随多模态工具结果回传模型。
    images: tuple[ImageBlock, ...] = ()

    @classmethod
    def ok_json(
        cls,
        payload: dict[str, Any],
        *,
        details: dict[str, Any] | None = None,
        spill_dir: Path | None = None,
        max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    ) -> ToolExecutionResult:
        raw = redact_secrets(json.dumps(payload, ensure_ascii=False))
        final_text, extra = spill_or_truncate_output(raw, max_chars=max_chars, spill_dir=spill_dir)
        merged_details = dict(details or {})
        merged_details.update(extra)
        return cls(content=final_text, is_error=False, details=merged_details)

    @classmethod
    def error_json(
        cls,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> ToolExecutionResult:
        payload: dict[str, Any] = {"ok": False, "error": redact_secrets(message)}
        if extra:
            payload.update(extra)
        return cls(
            content=json.dumps(payload, ensure_ascii=False),
            is_error=True,
            details=dict(details or {}),
        )


def spill_or_truncate_output(
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    spill_dir: Path | None = None,
) -> tuple[str, dict[str, Any]]:
    """对超出阈值的大输出保留首尾摘要并写入溢出文件，避免暴力腰斩丢失末尾报错或破坏 JSON。"""
    cleaned = redact_secrets(text)
    limit = max(500, int(max_chars))
    if len(cleaned) <= limit:
        return cleaned, {}

    head_len = limit // 2
    tail_len = max(200, limit - head_len - 240)
    spill_rel = ""
    if spill_dir is not None:
        try:
            spill_dir.mkdir(parents=True, exist_ok=True)
            out_file = spill_dir / f"tool_{uuid.uuid4().hex[:12]}.txt"
            out_file.write_text(cleaned, encoding="utf-8")
            spill_rel = str(out_file)
        except OSError:
            spill_rel = ""

    summary = {
        "truncated": True,
        "total_chars": len(cleaned),
        "head": cleaned[:head_len],
        "tail": cleaned[-tail_len:],
    }
    if spill_rel:
        summary["spill_path"] = spill_rel
        summary["hint"] = "完整输出已落盘，如需查看中间段落请调用 read_file 分段读取 spill_path。"
    return json.dumps(summary, ensure_ascii=False), {
        "truncated": True,
        "total_chars": len(cleaned),
        "spill_path": spill_rel,
    }


ToolExecutor = Callable[[dict[str, Any], Any], Awaitable[ToolExecutionResult]]


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """单个可被模型调用的工具契约。"""

    name: str
    description: str
    parameters: dict[str, Any]
    execute: ToolExecutor
    read_only: bool = False
    label: str = ""

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> Any:
        """按 ``parameters`` 做 JSON Schema 校验与类型强转（编译结果按 Schema 缓存）。"""
        from .schema_validation import validate_arguments

        return validate_arguments(self.parameters, arguments)


class ToolRegistry:
    """运行期工具注册表，支持按名称解析、批量导出 Schema 与只读能力判定。"""

    def __init__(self, tools: Sequence[ToolDefinition] = ()) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def is_read_only(self, name: str) -> bool:
        tool = self._tools.get(name)
        return bool(tool and tool.read_only)

    def schemas(self, allowed_names: Sequence[str] | None = None) -> list[dict[str, Any]]:
        if allowed_names is None:
            return [t.to_openai_schema() for t in self._tools.values()]
        allowed = set(allowed_names)
        return [t.to_openai_schema() for t in self._tools.values() if t.name in allowed]

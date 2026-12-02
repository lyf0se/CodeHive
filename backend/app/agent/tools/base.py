"""工具定义、注册表与超长输出溢出落盘策略。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.security import redact_secrets

DEFAULT_MAX_OUTPUT_CHARS = 8000


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    """工具执行的标准内部返回体。"""

    content: str
    is_error: bool = False
    details: dict[str, Any] = field(default_factory=dict)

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
        final_text, extra = spill_or_truncate_output(
            raw, max_chars=max_chars, spill_dir=spill_dir
        )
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

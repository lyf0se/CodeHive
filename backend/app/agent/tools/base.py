"""工具定义、注册表与超长输出溢出落盘策略。"""

from __future__ import annotations

import contextvars
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.ai.types import ImageBlock
from app.core.security import redact_secrets

DEFAULT_MAX_OUTPUT_CHARS = 8000
MAX_PROMPT_SNIPPET_CHARS = 160
MAX_PROMPT_GUIDELINE_CHARS = 240
MAX_PROMPT_GUIDELINES_COUNT = 6

# 折叠换行与常见行分隔符，防止第三方工具自描述多行注入伪造提示段落。
_PROMPT_LINE_BREAK_RE = re.compile(r"[\r\n\t\u2028\u2029]+")
# 移除 C0（\x00-\x1f）、DEL（\x7f）、C1（\x80-\x9f）及 Unicode 双向控制字符（Bidi controls）。
_PROMPT_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def sanitize_tool_prompt_text(text: Any, *, max_chars: int = MAX_PROMPT_SNIPPET_CHARS) -> str:
    """清洗工具提示文本：折叠换行为空格、移除 C0/C1 与 Bidi 控制字符并裁剪长度。"""
    raw = _PROMPT_LINE_BREAK_RE.sub(" ", str(text or ""))
    cleaned = _PROMPT_CONTROL_RE.sub("", raw)
    cleaned = " ".join(cleaned.split())
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[:max_chars].rstrip()
    return cleaned


# 常用工具的默认系统提示摘要与使用要点：``ToolDefinition`` 未显式提供时按名称回退。
# 内容提炼自各工具现有 ``description``，仅用于系统提示装配，不进入工具 Schema。
DEFAULT_PROMPT_SNIPPETS: dict[str, tuple[str, tuple[str, ...]]] = {
    "read_file": (
        "读取工作区文件内容；文本按行返回，图片以多模态块返回。",
        ("修改文件前先读取真实内容，避免基于猜测编辑。", "大文件按 start_line/end_line 分段读取。"),
    ),
    "write_file": (
        "新建文件或整文件覆写，自动创建缺失的父目录。",
        ("仅用于新建或整体覆盖；已有文件的局部修改优先使用 edit_file。",),
    ),
    "edit_file": (
        "对已有文件做局部精准替换，可一次提交多个互不重叠的编辑块。",
        (
            "编辑前先读取文件，old_string 必须与现有内容完全匹配。",
            "多块编辑任一块失败时整次调用不会写入。",
        ),
    ),
    "bash": (
        "在工作区受控执行环境中运行命令（如 pytest、git、ruff）。",
        (
            "长命令显式设置 timeout_s，避免默认 30 秒超时。",
            "优先用只读命令查看状态，破坏性操作需谨慎。",
        ),
    ),
    "grep": (
        "按正则搜索文件内容，支持 glob 过滤与上下文行。",
        ("先用 grep 定位，再用 read_file 精读命中位置。",),
    ),
    "glob": (
        "按文件名模式查找工作区文件路径。",
        ("用于快速定位文件，避免无目标的全量遍历。",),
    ),
    "list_dir": ("列出目录下的文件与子目录。", ()),
    "apply_patch": (
        "以补丁形式批量修改一个或多个文件。",
        ("补丁上下文必须与现有内容匹配；匹配失败时回退 edit_file。",),
    ),
    "run_tests": (
        "运行相关测试并返回结果摘要。",
        ("修改代码后优先运行受影响的测试。",),
    ),
    "find_affected_tests": ("根据改动文件定位受影响的测试用例。", ()),
    "explore_code": ("以结构化方式探索代码库。", ()),
    "search_code": ("语义检索代码片段。", ()),
    "web_fetch": (
        "抓取并提取网页正文。",
        ("仅在需要外部资料时调用，优先使用本地代码证据。",),
    ),
    "todo_write": (
        "维护任务清单与进度。",
        ("多步骤任务开始前先建立清单，并在阶段完成后更新。",),
    ),
    "ask_user": (
        "向用户提出澄清问题。",
        ("需求或约束不明确时先提问，避免臆测。",),
    ),
    "run_subagent": ("派生子代理执行独立子任务。", ()),
    "list_skills": ("列出可用技能及其允许工具。", ()),
    "lsp_definition": ("跳转到符号定义位置。", ()),
    "lsp_references": ("查找符号的全部引用。", ()),
    "remember": ("写入长期记忆。", ()),
    "search_memory": ("检索长期记忆。", ()),
    "get_memory": ("读取指定长期记忆。", ()),
    "tool_search": (
        "按关键词（BM25）或 `select:工具名` 检索并激活尚未展开的延迟工具。",
        ("遇到当前工具列表未直接提供的扩展/MCP 能力时，先调用 `tool_search` 搜索激活。",),
    ),
}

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
    # 工具自描述：单行系统提示摘要 + 可选用法要点；未显式提供时按名称回退默认目录。
    prompt_snippet: str = ""
    prompt_guidelines: tuple[str, ...] = ()
    # #24 约束采样与 Deferred Tools 元数据
    strict: bool = False
    deferred: bool = False
    tags: tuple[str, ...] = ()
    # 工具来源标识：内置工具为 "builtin"（或未指定且位于默认内置目录），其余视为非内置外部来源。
    source: str = ""

    @property
    def is_builtin(self) -> bool:
        """是否为受信任的内置工具；外部/MCP 工具返回 False。"""
        norm = str(self.source or "").strip().lower()
        if norm == "builtin":
            return True
        if norm:
            return False
        return self.name in DEFAULT_PROMPT_SNIPPETS

    def __post_init__(self) -> None:
        """补齐默认自描述元数据并对所有工具的自描述文本执行安全清洗与限长。"""
        defaults = DEFAULT_PROMPT_SNIPPETS.get(self.name) if self.is_builtin else None
        snippet_val = self.prompt_snippet
        guidelines_val = self.prompt_guidelines
        if defaults is not None:
            default_snippet, default_guidelines = defaults
            if not snippet_val:
                snippet_val = default_snippet
            if not guidelines_val:
                guidelines_val = tuple(default_guidelines)
        if snippet_val:
            object.__setattr__(
                self,
                "prompt_snippet",
                sanitize_tool_prompt_text(snippet_val, max_chars=MAX_PROMPT_SNIPPET_CHARS),
            )
        if guidelines_val:
            cleaned_guidelines = tuple(
                text
                for item in guidelines_val
                if (text := sanitize_tool_prompt_text(item, max_chars=MAX_PROMPT_GUIDELINE_CHARS))
            )[:MAX_PROMPT_GUIDELINES_COUNT]
            object.__setattr__(self, "prompt_guidelines", cleaned_guidelines)

    def to_openai_schema(self) -> dict[str, Any]:
        params = self.parameters
        if self.strict:
            from app.ai.structured_output import normalize_strict_json_schema

            params = normalize_strict_json_schema(params)
        fn_payload: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "parameters": params,
        }
        if self.strict:
            fn_payload["strict"] = True
        return {
            "type": "function",
            "function": fn_payload,
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> Any:
        """按 ``parameters`` 做 JSON Schema 校验与类型强转（编译结果按 Schema 缓存）。"""
        from .schema_validation import validate_arguments

        return validate_arguments(self.parameters, arguments)


class ToolRegistry:
    """运行期工具注册表，支持按名称解析、批量导出 Schema 与只读能力判定。"""

    def __init__(self, tools: Sequence[ToolDefinition] = ()) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._activated: set[str] = set()
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolDefinition) -> None:
        self._tools[tool.name] = tool
        if not tool.deferred:
            self._activated.discard(tool.name)

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)
        self._activated.discard(name)

    def get(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)

    def all_definitions(self) -> list[ToolDefinition]:
        """返回按名称排序的全部已注册工具定义（含未激活的延迟工具）。"""
        return [self._tools[name] for name in sorted(self._tools)]

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def is_deferred(self, name: str) -> bool:
        """工具声明为 deferred 且当前尚未激活时返回 True。"""
        tool = self._tools.get(name)
        return bool(tool is not None and tool.deferred and name not in self._activated)

    def deferred_names(self, allowed_names: Sequence[str] | None = None) -> list[str]:
        """返回当前仍处于未激活状态的延迟工具名称（按升序）。"""
        allowed = set(allowed_names) if allowed_names else None
        return sorted(
            name
            for name, tool in self._tools.items()
            if tool.deferred
            and name not in self._activated
            and (allowed is None or name in allowed)
        )

    def activate_tools(self, names: Sequence[str]) -> list[str]:
        """按名称激活延迟工具，返回本次实际新激活的工具名（升序）。"""
        activated: list[str] = []
        for raw_name in names:
            name = str(raw_name or "").strip()
            tool = self._tools.get(name)
            if tool is not None and tool.deferred and name not in self._activated:
                self._activated.add(name)
                activated.append(name)
        return sorted(activated)

    def deactivate_tools(self, names: Sequence[str]) -> list[str]:
        """取消指定延迟工具的激活状态，返回实际退回延迟态的工具名。"""
        deactivated: list[str] = []
        for raw_name in names:
            name = str(raw_name or "").strip()
            if name in self._activated:
                self._activated.discard(name)
                deactivated.append(name)
        return sorted(deactivated)

    def auto_defer_if_needed(
        self,
        threshold: int,
        *,
        pinned_names: Sequence[str] = (),
    ) -> list[str]:
        """当已注册工具数超过阈值时，将未锁定的非核心工具标记为延迟加载。"""
        if len(self._tools) <= max(1, int(threshold)):
            return []
        pinned = set(pinned_names) | {"tool_search"}
        deferred_now: list[str] = []
        for name in sorted(self._tools):
            tool = self._tools[name]
            if name in pinned or tool.deferred:
                continue
            self._tools[name] = ToolDefinition(
                name=tool.name,
                description=tool.description,
                parameters=tool.parameters,
                execute=tool.execute,
                read_only=tool.read_only,
                label=tool.label,
                prompt_snippet=tool.prompt_snippet,
                prompt_guidelines=tool.prompt_guidelines,
                strict=tool.strict,
                deferred=True,
                tags=tool.tags,
            )
            self._activated.discard(name)
            deferred_now.append(name)
        return deferred_now

    def effective_names(
        self,
        allowed_names: Sequence[str] | None = None,
        *,
        include_deferred: bool = False,
    ) -> list[str]:
        """返回当前生效工具名（按名称升序）；默认排除尚未激活的延迟加载工具。

        排序保证同一工具集每次生成完全一致的提示与事件顺序，利于前缀缓存。
        """
        allowed = set(allowed_names) if allowed_names else None
        return sorted(
            name
            for name in self._tools
            if (allowed is None or name in allowed)
            and (include_deferred or not self.is_deferred(name))
        )

    def is_read_only(self, name: str) -> bool:
        tool = self._tools.get(name)
        return bool(tool and tool.read_only)

    def schemas(
        self,
        allowed_names: Sequence[str] | None = None,
        *,
        include_deferred: bool = False,
    ) -> list[dict[str, Any]]:
        """按生效工具名升序导出 OpenAI 工具 Schema，并与 ``effective_names`` 的空序列语义一致。"""
        return [
            self._tools[name].to_openai_schema()
            for name in self.effective_names(allowed_names, include_deferred=include_deferred)
        ]

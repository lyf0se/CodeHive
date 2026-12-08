"""Deferred Tools 延迟加载与 BM25 工具检索（#24）。

在大规模工具（如大量 MCP 服务器工具、扩展工具）场景下：
1. 未显式激活的 ``deferred=True`` 工具不进入初始模型 ``tools`` Schema 与完整系统提示列表，
   显著降低前缀 Token 占用并保护 Prompt Cache；
2. 仅保留轻量 ``tool_search`` 元工具（支持关键词 BM25 检索与 ``select:name1,name2`` 精确选择），
   按需激活目标工具并由循环层刷新工具 Schema、系统提示与 ``ToolsAddedEvent``。
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry

_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")
_ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]+")

MAX_TOOL_SEARCH_QUERY_CHARS = 300
MAX_TOOL_SEARCH_SELECT_ITEMS = 25
MAX_TOOL_SEARCH_TOKENS = 40
_MAX_MATCH_PROPS = 20


def _summarize_parameters(parameters: dict[str, Any] | None) -> dict[str, Any]:
    """提炼紧凑参数摘要，避免 tool_search 返回完整大 Schema 触发 8KB 截断破坏结构。"""
    params = parameters if isinstance(parameters, dict) else {}
    raw_props = params.get("properties")
    required_raw = params.get("required")
    required = (
        [str(item) for item in required_raw[:_MAX_MATCH_PROPS] if item]
        if isinstance(required_raw, list)
        else []
    )
    prop_summary: dict[str, Any] = {}
    if isinstance(raw_props, dict):
        for idx, (k, spec) in enumerate(raw_props.items()):
            if idx >= _MAX_MATCH_PROPS:
                break
            entry: dict[str, Any] = {}
            if isinstance(spec, dict):
                if spec.get("type") is not None:
                    entry["type"] = spec.get("type")
                desc = str(spec.get("description") or "").strip()
                if desc:
                    entry["description"] = desc[:120]
            prop_summary[str(k)] = entry
    return {
        "required": required,
        "properties": prop_summary,
        "total_properties": len(raw_props) if isinstance(raw_props, dict) else 0,
    }


def tokenize_tool_query(text: str) -> list[str]:
    """统一分词器：拆分 snake_case / camelCase 英文词干与中文双字切分。"""
    raw = str(text or "")
    expanded = _CAMEL_RE.sub(r"\1 \2", raw).replace("_", " ").replace("-", " ").replace(".", " ")
    tokens: list[str] = []
    for word in _ALNUM_TOKEN_RE.findall(expanded.lower()):
        if word:
            tokens.append(word)
    for span in _CJK_SPAN_RE.findall(raw):
        tokens.append(span)
        if len(span) == 1:
            tokens.append(span)
        else:
            for idx in range(len(span) - 1):
                tokens.append(span[idx : idx + 2])
    return tokens


def _tool_document_tokens(tool: ToolDefinition) -> list[str]:
    parts: list[str] = [
        tool.name,
        tool.name,
        tool.label,
        tool.description,
        tool.prompt_snippet,
        *tool.prompt_guidelines,
        *tool.tags,
    ]
    props = (tool.parameters or {}).get("properties")
    if isinstance(props, dict):
        for prop_name, prop_spec in props.items():
            parts.append(str(prop_name))
            if isinstance(prop_spec, dict) and prop_spec.get("description"):
                parts.append(str(prop_spec["description"]))
    return tokenize_tool_query(" ".join(p for p in parts if p))


class DeferredToolIndex:
    """零外部依赖的轻量 BM25 工具检索索引。"""

    def __init__(self, tools: Sequence[ToolDefinition]) -> None:
        self._tools = sorted(tools, key=lambda item: item.name)
        self._by_name = {tool.name: tool for tool in self._tools}
        self._docs: list[Counter[str]] = [Counter(_tool_document_tokens(t)) for t in self._tools]
        self._doc_lens: list[int] = [sum(doc.values()) for doc in self._docs]
        self._avgdl: float = (
            (sum(self._doc_lens) / len(self._doc_lens)) if self._doc_lens else 1.0
        ) or 1.0
        self._df: Counter[str] = Counter()
        for doc in self._docs:
            for term in doc:
                self._df[term] += 1

    def search(self, query: str, *, top_k: int = 5) -> list[tuple[ToolDefinition, float]]:
        """按 BM25 + 精确名称匹配检索最相关的工具，返回 ``(ToolDefinition, 分数)`` 列表。"""
        limit = max(1, min(int(top_k or 5), 25))
        cleaned = str(query or "").strip()[:MAX_TOOL_SEARCH_QUERY_CHARS]
        if not cleaned or not self._tools:
            return []

        lowered = cleaned.lower()
        if lowered.startswith("select:"):
            raw_names = cleaned[len("select:") :]
            wanted = [part.strip() for part in re.split(r"[\s,]+", raw_names) if part.strip()][
                :MAX_TOOL_SEARCH_SELECT_ITEMS
            ]
            selected: list[tuple[ToolDefinition, float]] = []
            seen: set[str] = set()
            for name in wanted:
                tool = self._by_name.get(name)
                if tool is None:
                    # 大小写不敏感兜底查找
                    name_low = name.lower()
                    tool = next((t for t in self._tools if t.name.lower() == name_low), None)
                if tool is not None and tool.name not in seen:
                    seen.add(tool.name)
                    selected.append((tool, 100.0))
            return selected[:limit]

        q_tokens = tokenize_tool_query(cleaned)[:MAX_TOOL_SEARCH_TOKENS]
        if not q_tokens:
            return []

        n_docs = len(self._tools)
        k1 = 1.5
        b = 0.75
        scored: list[tuple[ToolDefinition, float]] = []

        for idx, tool in enumerate(self._tools):
            doc = self._docs[idx]
            dl = self._doc_lens[idx]
            score = 0.0
            for term in q_tokens:
                tf = doc.get(term, 0)
                if tf <= 0:
                    continue
                df = self._df.get(term, 0)
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denom = tf + k1 * (1.0 - b + b * (dl / self._avgdl))
                score += idf * ((tf * (k1 + 1.0)) / denom)

            name_low = tool.name.lower()
            if name_low == lowered:
                score += 10.0
            elif lowered in name_low:
                score += 3.0

            if score > 0.0:
                scored.append((tool, round(score, 4)))

        scored.sort(key=lambda pair: (-pair[1], pair[0].name))
        return scored[:limit]


def create_tool_search_tool(
    registry: ToolRegistry,
    *,
    allowed_names: Sequence[str] | None = None,
) -> ToolDefinition:
    """构造用于按需检索并激活延迟加载工具的 ``tool_search`` 元工具。"""

    async def _exec_tool_search(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
        raw_query = str(args.get("query") or "").strip()
        if not raw_query:
            return ToolExecutionResult.error_json("query is required")
        query = raw_query[:MAX_TOOL_SEARCH_QUERY_CHARS]
        try:
            top_k = max(1, min(int(args.get("top_k") or 5), 15))
        except (TypeError, ValueError):
            top_k = 5
        activate = True if args.get("activate") is None else bool(args.get("activate"))

        allowed_set = set(allowed_names) if allowed_names else None
        candidates = [
            tool
            for tool in registry.all_definitions()
            if tool.deferred and (allowed_set is None or tool.name in allowed_set)
        ]
        if not candidates:
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "query": query,
                    "matches": [],
                    "activated": [],
                    "note": "当前没有可按需激活的延迟工具。",
                }
            )

        index = DeferredToolIndex(candidates)
        hits = index.search(query, top_k=top_k)
        hit_names = [tool.name for tool, _score in hits]
        newly_activated: list[str] = []
        if activate and hit_names:
            newly_activated = registry.activate_tools(hit_names)
            if (
                newly_activated
                and ctx is not None
                and isinstance(getattr(ctx, "state", None), dict)
            ):
                ctx.state["tools_changed_reason"] = "tool_search"

        return ToolExecutionResult.ok_json(
            {
                "ok": True,
                "query": query,
                "activated": newly_activated,
                "matches": [
                    {
                        "name": tool.name,
                        "score": score,
                        "active": not registry.is_deferred(tool.name),
                        "read_only": tool.read_only,
                        "tags": list(tool.tags[:6]),
                        "description": str(tool.description or "")[:240],
                        "parameters_summary": _summarize_parameters(tool.parameters),
                    }
                    for tool, score in hits
                ],
            }
        )

    return ToolDefinition(
        name="tool_search",
        label="检索并激活工具",
        read_only=True,
        deferred=False,
        source="builtin",
        description=(
            "按关键词（BM25）或 `select:tool_a,tool_b` 检索尚未激活的延迟加载工具并立即激活，"
            "使其可用于后续步骤。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "关键词（支持中英文）或 `select:name1,name2` 精确选择。",
                },
                "top_k": {
                    "type": "integer",
                    "description": "最多返回的匹配工具数量（默认 5，最大 15）。",
                },
                "activate": {
                    "type": "boolean",
                    "description": "是否同时激活命中的延迟工具（默认 true）。",
                },
            },
            "required": ["query"],
        },
        execute=_exec_tool_search,
    )

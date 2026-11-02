"""关系元数据读取：调用点、来源（extracted/inferred）与置信度。

解析阶段把 `line / col / origin / confidence / sites` 写进 `relations.meta`；
读接口统一从这里取值，避免每个调用方各写一份容错逻辑。
"""

from __future__ import annotations

from typing import Any


def relation_sites(meta: dict[str, Any] | None) -> list[dict[str, int]]:
    raw = (meta or {}).get("sites")
    sites: list[dict[str, int]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                line = int(item.get("line") or 0)
                col = int(item.get("col") or 0)
            except (TypeError, ValueError):
                continue
            if line > 0:
                sites.append({"line": line, "col": col})
    if sites:
        return sites
    try:
        line = int((meta or {}).get("line") or 0)
        col = int((meta or {}).get("col") or 0)
    except (TypeError, ValueError):
        return []
    return [{"line": line, "col": col}] if line > 0 else []


def relation_line(meta: dict[str, Any] | None) -> int | None:
    sites = relation_sites(meta)
    return sites[0]["line"] if sites else None


def relation_origin(meta: dict[str, Any] | None) -> str | None:
    value = (meta or {}).get("origin")
    return str(value) if value else None


def relation_confidence(meta: dict[str, Any] | None) -> float | None:
    value = (meta or {}).get("confidence")
    return float(value) if isinstance(value, (int, float)) else None

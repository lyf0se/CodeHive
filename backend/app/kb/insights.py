"""仓库级图情报：子系统、核心符号、入口点与导入环。

不引入图数据库或 networkx：在索引收尾时把文件/符号/关系读进内存，
用确定性的目录聚类 + 连通分量得到“子系统”，用度数得到 god nodes。
结果写进 ``IndexJob.stats["insights"]``，随快照不可变。

这里的所有函数都不访问数据库，方便单测和离线重算。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from typing import Any, Iterable, Sequence

MAX_COMMUNITIES = 12
MAX_COMMUNITY_EXAMPLES = 3
MAX_GOD_NODES = 20
MAX_ENTRY_POINTS = 20
MAX_CYCLES = 20
MAX_CYCLE_LEN = 6
MAX_CYCLE_NODES = 3000

_ROUTE_DECORATOR = re.compile(
    r"@(?:\w+\.)*(?:get|post|put|delete|patch|route|api_view|RequestMapping|GetMapping|PostMapping|PutMapping|DeleteMapping|PatchMapping)\b[^\n]*?[\"']([^\"']+)[\"']",
    re.IGNORECASE,
)

_NOISE_SYMBOL_NAMES = {
    "replace",
    "append",
    "extend",
    "format",
    "join",
    "split",
    "strip",
    "lower",
    "upper",
    "get",
    "keys",
    "values",
    "items",
    "update",
    "copy",
    "pop",
    "read",
    "write",
    "close",
    "startswith",
    "endswith",
    "dumps",
    "loads",
    "len",
    "str",
    "int",
    "float",
    "list",
    "dict",
    "set",
    "tuple",
    "print",
}


def _parts(path: str) -> tuple[str, ...]:
    return tuple(PurePosixPath(path.replace("\\", "/")).parts)


def _is_test_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = PurePosixPath(normalized).name
    return (
        "/tests/" in f"/{normalized}"
        or normalized.startswith("tests/")
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name.endswith("Test.java")
        or "/src/test/" in f"/{normalized}"
        or "/vendor/" in f"/{normalized}"
        or "/node_modules/" in f"/{normalized}"
    )


def _dir_label(paths: Sequence[str], depth: int = 2) -> str:
    counts: Counter[str] = Counter()
    for path in paths:
        parts = _parts(path)[:-1]
        label = ".".join(parts[:depth]) if parts else "root"
        counts[label or "root"] += 1
    return counts.most_common(1)[0][0] if counts else "root"


def _connected_components(nodes: Iterable[Any], adjacency: dict[Any, Counter]) -> list[list[Any]]:
    seen: set[Any] = set()
    components: list[list[Any]] = []
    for node in nodes:
        if node in seen:
            continue
        stack = [node]
        component: list[Any] = []
        seen.add(node)
        while stack:
            current = stack.pop()
            component.append(current)
            for nxt in adjacency.get(current, {}):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        components.append(component)
    return components


def _split_by_directory(file_ids: Sequence[Any], file_by_id: dict[Any, Any]) -> list[list[Any]]:
    if len(file_ids) <= 8:
        return [list(file_ids)]
    groups: dict[str, list[Any]] = defaultdict(list)
    for file_id in file_ids:
        parts = _parts(file_by_id[file_id].path)[:-1]
        groups[".".join(parts[:2]) or "root"].append(file_id)
    if len(groups) <= 1 or max(len(group) for group in groups.values()) > 0.75 * len(file_ids):
        groups = defaultdict(list)
        for file_id in file_ids:
            parts = _parts(file_by_id[file_id].path)[:-1]
            groups[".".join(parts[:3]) or "root"].append(file_id)
    return [group for group in groups.values() if group]


def _route_for(symbol: Any) -> str | None:
    meta = symbol.meta or {}
    decorators = meta.get("decorators")
    if isinstance(decorators, list):
        for decorator in decorators:
            match = _ROUTE_DECORATOR.search(str(decorator))
            if match:
                return match.group(1)
    signature = symbol.signature or ""
    match = _ROUTE_DECORATOR.search(signature)
    if match:
        return match.group(1)
    for marker in (
        "RequestMapping",
        "GetMapping",
        "PostMapping",
        "PutMapping",
        "DeleteMapping",
        "PatchMapping",
    ):
        index = signature.find("@" + marker)
        if index >= 0:
            tail = signature[index : index + 160]
            match = re.search(r"[\"']([^\"']+)[\"']", tail)
            if match:
                return match.group(1)
    return None


def compute_insights(
    files: Sequence[Any],
    imports: Sequence[Any],
    relations: Sequence[Any],
    symbols: Sequence[Any],
) -> dict[str, Any]:
    """计算可 JSON 序列化的仓库级情报。"""
    file_by_id = {file.id: file for file in files}
    symbol_by_id = {symbol.id: symbol for symbol in symbols}
    file_of_symbol = {symbol.id: symbol.file_id for symbol in symbols}

    adjacency: dict[Any, Counter] = defaultdict(Counter)
    directed: dict[Any, set[Any]] = defaultdict(set)

    def add_edge(source_file: Any, target_file: Any) -> None:
        if source_file is None or target_file is None or source_file == target_file:
            return
        if source_file not in file_by_id or target_file not in file_by_id:
            return
        adjacency[source_file][target_file] += 1
        adjacency[target_file][source_file] += 1
        directed[source_file].add(target_file)

    for item in imports:
        add_edge(item.file_id, item.target_file_id)
    for relation in relations:
        add_edge(
            file_of_symbol.get(relation.source_symbol_id),
            file_of_symbol.get(relation.target_symbol_id),
        )

    degree: Counter = Counter()
    incoming: Counter = Counter()
    for relation in relations:
        if relation.source_symbol_id in symbol_by_id:
            degree[relation.source_symbol_id] += 1
        if relation.target_symbol_id in symbol_by_id:
            degree[relation.target_symbol_id] += 1
            incoming[relation.target_symbol_id] += 1

    symbol_counts_by_file: Counter = Counter(symbol.file_id for symbol in symbols)

    communities: list[dict[str, Any]] = []
    for component in _connected_components(list(file_by_id), adjacency):
        for group in _split_by_directory(component, file_by_id):
            paths = [file_by_id[file_id].path for file_id in group if file_id in file_by_id]
            if not paths:
                continue
            candidates = [
                symbol
                for symbol in symbols
                if symbol.file_id in group
                and symbol.kind not in ("module", "package")
                and not _is_test_path(file_by_id[symbol.file_id].path)
            ]
            candidates.sort(key=lambda symbol: (-degree.get(symbol.id, 0), symbol.qualified_name))
            examples = [item.name for item in candidates[:MAX_COMMUNITY_EXAMPLES]]
            if not examples:
                examples = [
                    PurePosixPath(path).stem for path in sorted(paths)[:MAX_COMMUNITY_EXAMPLES]
                ]
            communities.append(
                {
                    "label": _dir_label(paths),
                    "files": len(paths),
                    "symbols": sum(symbol_counts_by_file[file_id] for file_id in group),
                    "examples": examples,
                }
            )
    # 同一路径前缀可能被连通分量切成多个小组；按 label 合并，避免
    # 12 个社区里出现四个「backend.alembic（1 文件）」这种噪声。
    merged: dict[str, dict[str, Any]] = {}
    for community in communities:
        label = str(community.get("label") or "root")
        if label not in merged:
            merged[label] = dict(community)
            continue
        target = merged[label]
        target["files"] += int(community.get("files") or 0)
        target["symbols"] += int(community.get("symbols") or 0)
        examples = list(target.get("examples") or [])
        examples.extend(community.get("examples") or [])
        target["examples"] = list(dict.fromkeys(examples))[:MAX_COMMUNITY_EXAMPLES]
    communities = list(merged.values())
    communities.sort(key=lambda item: (-item["files"], item["label"]))
    communities = communities[:MAX_COMMUNITIES]
    for index, community in enumerate(communities):
        community["id"] = index

    god_nodes: list[dict[str, Any]] = []
    for symbol in symbols:
        file = file_by_id.get(symbol.file_id)
        if file is None or symbol.kind in ("module", "package"):
            continue
        if symbol.name in _NOISE_SYMBOL_NAMES or _is_test_path(file.path):
            continue
        score = degree.get(symbol.id, 0)
        if score <= 0:
            continue
        god_nodes.append(
            {
                "name": symbol.name,
                "qualified_name": symbol.qualified_name,
                "path": file.path,
                "kind": symbol.kind,
                "line": symbol.start_line,
                "degree": score,
            }
        )
    god_nodes.sort(key=lambda item: (-item["degree"], item["qualified_name"]))
    god_nodes = god_nodes[:MAX_GOD_NODES]

    entry_points: list[dict[str, Any]] = []
    for symbol in symbols:
        file = file_by_id.get(symbol.file_id)
        if file is None or _is_test_path(file.path):
            continue
        if symbol.kind in ("module", "package", "field"):
            continue
        route = _route_for(symbol)
        if route is None and incoming.get(symbol.id, 0) > 0:
            continue
        entry_points.append(
            {
                "name": symbol.name,
                "qualified_name": symbol.qualified_name,
                "path": file.path,
                "kind": symbol.kind,
                "line": symbol.start_line,
                "route": route,
                "degree": degree.get(symbol.id, 0),
            }
        )
    entry_points.sort(
        key=lambda item: (item["route"] is None, -item["degree"], item["qualified_name"])
    )
    entry_points = entry_points[:MAX_ENTRY_POINTS]

    cycles: list[dict[str, Any]] = []
    if len(file_by_id) <= MAX_CYCLE_NODES:
        seen_cycles: set[frozenset[Any]] = set()

        def walk(start: Any, current: Any, path: list[Any], budget: list[int]) -> None:
            if len(cycles) >= MAX_CYCLES or budget[0] <= 0:
                return
            budget[0] -= 1
            for nxt in sorted(directed.get(current, ())):
                if nxt == start and len(path) >= 2:
                    key = frozenset(path)
                    if key not in seen_cycles:
                        seen_cycles.add(key)
                        cycles.append(
                            {
                                "files": [file_by_id[item].path for item in path]
                                + [file_by_id[start].path]
                            }
                        )
                    continue
                if nxt in path or len(path) >= MAX_CYCLE_LEN:
                    continue
                walk(start, nxt, [*path, nxt], budget)

        for start in list(file_by_id):
            if cycles:
                break
            walk(start, start, [start], [200])

    return {
        "version": 1,
        "communities": communities,
        "god_nodes": god_nodes,
        "entry_points": entry_points,
        "cycles": cycles,
        "stats": {
            "files": len(files),
            "symbols": len(symbols),
            "relations": len(relations),
            "imports": len(imports),
            "file_edges": sum(len(targets) for targets in directed.values()),
        },
    }


def render_repo_map(insights: dict[str, Any] | None, max_chars: int = 1200) -> str:
    """把情报压成给 Agent 的短提示；没有情报时返回空串。"""
    if not insights:
        return ""
    lines = ["## 仓库地图（来自当前索引）"]
    communities = insights.get("communities") or []
    if communities:
        lines.append("主要子系统：")
        for community in communities[:6]:
            examples = "、".join(community.get("examples") or []) or "—"
            lines.append(
                f"- {community.get('label')}（{community.get('files', 0)} 文件）：{examples}"
            )
    entry_points = insights.get("entry_points") or []
    if entry_points:
        entries = []
        for item in entry_points[:5]:
            route = f" {item['route']}" if item.get("route") else ""
            entries.append(f"{item.get('name')}{route}（{item.get('path')}:{item.get('line')}）")
        lines.append("入口点：" + "、".join(entries))
    god_nodes = insights.get("god_nodes") or []
    if god_nodes:
        names = [
            f"{item.get('name')}（{item.get('path')}，{item.get('degree', 0)} 条关系）"
            for item in god_nodes[:5]
        ]
        lines.append("核心符号：" + "、".join(names))
    text = "\n".join(lines)
    return text[:max_chars]

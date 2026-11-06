"""Harness v2 H1 · ImpactGraph（变更影响有界遍历 → ``EvidencePack.graph_paths``）。

本模块只做**只读**的符号图有界遍历，不接 LLM / embedding、不写工作区：

- 从 patch 的 changed symbols 出发，在活动索引（``index_job_id``）的
  ``Relation`` 表上做有界 BFS（depth ≤ ``max_depth``、节点数 ≤ ``max_nodes``）；
- 输出受影响符号、受影响测试、以及**未静默丢弃**的悬空边（target 缺失 / 跨索引）；
- 结果可扁平化为 ``EvidencePack.graph_paths``，供 H1 的 Tester / Reviewer 使用
  （docs/25 §4.5、§4.6 K 系列、§11.1 I4：代码上下文来自 EvidencePack 且带 path/line/hash）。

确定性与边界：

- 同一输入连续两次调用逐字段一致；BFS 的种子与每层邻居都按 ``symbol_id`` 字符串排序，
  因此即便命中 ``max_nodes`` 截断，被截掉的边界也是可复现的；
- 不接 ``prepare_chat`` / AgentRun 调用链（后续刀），本刀不声称 H1 Phase 完成。

数据模型说明：``Relation`` 的“关系种类”落在 ``Relation.type`` 列（现有
``RelationType`` 枚举为 ``calls/imports/extends/implements/overrides``，测试可写任意字符串），
本模块用 ``relation_kind`` 承载该值。
"""

from __future__ import annotations

import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import EvidencePack
from app.models.index import Relation, RepoFile, Symbol

Direction = Literal["incoming", "outgoing", "both"]

#: 命中这些文件名 / 目录模式即视为测试文件（Path 已归一化为 ``/``）。
_TEST_FILE_PREFIXES: tuple[str, ...] = ("test_",)
_TEST_FILE_SUFFIXES: tuple[str, ...] = ("_test.py", "_test.go", "_test.rs")
_TEST_DIR_SEGMENTS: tuple[str, ...] = ("test", "tests", "__tests__")


@dataclass(frozen=True)
class ImpactNode:
    """一个受影响符号节点（相对 changed symbols 的图距离 ≥ 1）。"""

    symbol_id: str
    qualified_name: str
    path: str
    start_line: int
    distance: int
    relation_kind: str


@dataclass(frozen=True)
class ImpactResult:
    """一次有界影响遍历的确定性结果。"""

    changed: tuple[str, ...]
    nodes: tuple[ImpactNode, ...]
    affected_tests: tuple[ImpactNode, ...]
    unresolved_edges: tuple[dict, ...]
    truncated: bool
    max_depth: int


def is_test_path(path: str) -> bool:
    """按常见测试文件 / 目录模式判断路径（大小写不敏感，兼容 ``\\`` 分隔符）。"""

    normalized = (path or "").replace("\\", "/").strip().lower()
    if not normalized:
        return False
    segments = [segment for segment in normalized.split("/") if segment]
    filename = segments[-1] if segments else normalized
    if filename.startswith(_TEST_FILE_PREFIXES) and filename.endswith(".py"):
        return True
    if filename.endswith(_TEST_FILE_SUFFIXES):
        return True
    if filename.endswith("test.java") or (
        filename.startswith("test") and filename.endswith(".java")
    ):
        return True
    dir_segments = segments[:-1]
    return any(segment in _TEST_DIR_SEGMENTS for segment in dir_segments)


def _record_unresolved(
    relation: Relation,
    symbol_map: dict[uuid.UUID, tuple[Symbol, str]],
    index_job_id: uuid.UUID,
    unresolved: dict[str, dict],
) -> None:
    """把一条悬空边登记进 ``unresolved``（按 relation.id 去重，含 from/to/kind/reason）。"""

    key = str(relation.id)
    if key in unresolved:
        return
    source_id = relation.source_symbol_id
    target_id = relation.target_symbol_id
    from_id = str(source_id)

    def _add(to_value: str, reason: str) -> None:
        unresolved[key] = {
            "from": from_id,
            "to": to_value,
            "kind": relation.type,
            "reason": reason,
        }

    if target_id is None:
        _add(relation.target_name, "unresolved_target")
        return

    target_entry = symbol_map.get(target_id)
    if target_entry is None:
        _add(str(target_id), "target_symbol_missing")
        return
    if target_entry[0].index_job_id != index_job_id:
        _add(str(target_id), "target_cross_index_job")
        return

    source_entry = symbol_map.get(source_id)
    if source_entry is None:
        _add(str(target_id), "source_symbol_missing")
        return
    if source_entry[0].index_job_id != index_job_id:
        _add(str(target_id), "source_cross_index_job")


async def build_impact_graph(
    session: AsyncSession,
    *,
    index_job_id: uuid.UUID,
    changed_symbol_ids: Sequence[str],
    max_depth: int = 2,
    max_nodes: int = 50,
    test_relation_kinds: Sequence[str] = ("test",),
    direction: Direction = "incoming",
) -> ImpactResult:
    """从 changed symbols 出发做有界 BFS，返回受影响节点 / 测试 / 悬空边。

    参数：
    - ``direction``：``incoming`` 找“指向 changed 的调用者”（默认），``outgoing`` 找被调用者，
      ``both`` 双向；无论方向如何，**从访问节点出发的悬空出边都会被登记**，不会被静默丢弃。
    - ``max_depth`` / ``max_nodes``：硬边界，命中 ``max_nodes`` 时置 ``truncated=True`` 并停止。
    """

    effective_depth = max(0, int(max_depth))
    effective_nodes = max(0, int(max_nodes))
    changed = tuple(str(symbol_id) for symbol_id in changed_symbol_ids)

    changed_uuids: dict[str, uuid.UUID] = {}
    for symbol_id in changed:
        try:
            changed_uuids[symbol_id] = uuid.UUID(symbol_id)
        except (ValueError, AttributeError, TypeError):
            # 非 UUID 的 changed id 无法在图里定位，保留在 changed 中但不展开。
            continue

    visited: set[str] = set(changed)
    queue: deque[tuple[uuid.UUID, int]] = deque()
    for symbol_id in sorted(changed):
        uid = changed_uuids.get(symbol_id)
        if uid is not None:
            queue.append((uid, 0))

    nodes: dict[str, ImpactNode] = {}
    unresolved: dict[str, dict] = {}
    truncated = False

    while queue:
        current, level = queue.popleft()
        if level >= effective_depth:
            continue
        if len(nodes) >= effective_nodes:
            truncated = True
            break

        relations = (
            (
                await session.execute(
                    select(Relation).where(
                        Relation.index_job_id == index_job_id,
                        or_(
                            Relation.source_symbol_id == current,
                            Relation.target_symbol_id == current,
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        if not relations:
            continue

        # 固定读取顺序，保证 BFS 邻居扩展顺序确定。
        relations = sorted(
            relations,
            key=lambda rel: (
                str(rel.source_symbol_id),
                str(rel.target_symbol_id or ""),
                rel.type,
                str(rel.id),
            ),
        )

        referenced: set[uuid.UUID] = set()
        for relation in relations:
            referenced.add(relation.source_symbol_id)
            if relation.target_symbol_id is not None:
                referenced.add(relation.target_symbol_id)

        symbol_map: dict[uuid.UUID, tuple[Symbol, str]] = {}
        if referenced:
            rows = (
                await session.execute(
                    select(Symbol, RepoFile.path)
                    .join(RepoFile, RepoFile.id == Symbol.file_id)
                    .where(Symbol.id.in_(referenced))
                )
            ).all()
            for symbol, path in rows:
                symbol_map[symbol.id] = (symbol, path or "")

        for relation in relations:
            _record_unresolved(relation, symbol_map, index_job_id, unresolved)

        candidates: list[tuple[str, Symbol, str, str]] = []
        for relation in relations:
            neighbor_id: uuid.UUID | None = None
            if direction == "incoming":
                if relation.target_symbol_id == current:
                    neighbor_id = relation.source_symbol_id
            elif direction == "outgoing":
                if relation.source_symbol_id == current:
                    neighbor_id = relation.target_symbol_id
            else:  # both
                if relation.source_symbol_id == current:
                    neighbor_id = relation.target_symbol_id
                elif relation.target_symbol_id == current:
                    neighbor_id = relation.source_symbol_id
            if neighbor_id is None or neighbor_id == current:
                continue

            entry = symbol_map.get(neighbor_id)
            if entry is None:
                continue  # 已在 unresolved 登记
            neighbor, neighbor_path = entry
            if neighbor.index_job_id != index_job_id:
                continue  # 跨索引，已在 unresolved 登记
            neighbor_key = str(neighbor.id)
            if neighbor_key in visited:
                continue
            candidates.append((neighbor_key, neighbor, neighbor_path, relation.type))

        # 同一层内按 symbol_id 排序，截断边界确定可复现。
        candidates.sort(key=lambda item: (item[0], item[3]))
        for neighbor_key, neighbor, neighbor_path, relation_kind in candidates:
            if neighbor_key in visited:
                continue
            if len(nodes) >= effective_nodes:
                truncated = True
                break
            visited.add(neighbor_key)
            nodes[neighbor_key] = ImpactNode(
                symbol_id=neighbor_key,
                qualified_name=neighbor.qualified_name,
                path=neighbor_path,
                start_line=neighbor.start_line,
                distance=level + 1,
                relation_kind=relation_kind,
            )
            queue.append((neighbor.id, level + 1))
        if truncated:
            break

    ordered_nodes = tuple(
        sorted(
            nodes.values(),
            key=lambda node: (node.distance, node.qualified_name, node.symbol_id),
        )
    )
    test_kinds = set(test_relation_kinds)
    affected_tests = tuple(
        node
        for node in ordered_nodes
        if node.relation_kind in test_kinds or is_test_path(node.path)
    )
    unresolved_edges = tuple(
        sorted(
            unresolved.values(),
            key=lambda edge: (
                edge["from"],
                edge["to"],
                edge["kind"],
                edge["reason"],
            ),
        )
    )

    return ImpactResult(
        changed=changed,
        nodes=ordered_nodes,
        affected_tests=affected_tests,
        unresolved_edges=unresolved_edges,
        truncated=truncated,
        max_depth=effective_depth,
    )


def impact_to_graph_paths(result: ImpactResult) -> list[dict[str, str]]:
    """把 ``ImpactResult.nodes`` 扁平化为 ``EvidencePack.graph_paths`` 形状。

    每条记录对应一个受影响节点：``from`` 为受影响符号 id（可回查 ``Symbol`` 表）、
    ``to`` 为其 qualified_name、``kind`` 为进入该节点的关系类型、``path``/``line``
    为定义位置。全部取值均为字符串，满足 ``list[dict[str, str]]`` 契约。
    """

    return [
        {
            "from": node.symbol_id,
            "to": node.qualified_name,
            "kind": node.relation_kind,
            "path": node.path,
            "line": str(node.start_line),
        }
        for node in result.nodes
    ]


def attach_impact_to_pack(pack: EvidencePack, result: ImpactResult) -> EvidencePack:
    """返回替换了 ``graph_paths`` 的**新** pack，不修改传入的 pack。

    ``build_evidence_pack`` 当前没有 ``graph_paths`` 形参（见 knowledge.py），
    因此这里直接在 H0 ``EvidencePack`` 契约上用 ``model_copy`` 完成，不触碰 knowledge.py。
    """

    return pack.model_copy(update={"graph_paths": impact_to_graph_paths(result)})

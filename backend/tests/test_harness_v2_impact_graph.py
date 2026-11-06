"""H1 · ImpactGraph（有界影响遍历 → EvidencePack.graph_paths）的真实 PG 用例。

每个用例构造一套唯一 ``index_job_id`` 的小符号图，结束后删除该 job（FK CASCADE
连带 files/symbols/relations），再交给 ``workspace`` 夹具删除 workspace，避免污染开发库。
DB 不可用时由 ``database_ready`` 触发 skip（与 ``test_harness_v2_ledger_repository.py`` 一致）。

测试图（箭头 ``source -> target`` 表示 source 调用 / 依赖 target）::

    A -> B          （A 是 B 的调用者）
    B -> C          （B 是 C 的调用者，字面 A -> B -> C 调用链）
    C -> A          （C 是 A 的调用者，故相对 B 距离 2）
    test_A -> A     （测试文件 tests/test_a.py，路径判定为受影响测试）
    test_kind -> B  （关系 kind = "test"，按关系类型判定为受影响测试）
    B -> missing_symbol  （target_symbol_id 为空：悬空边，必须保留）

从 changed={B} 出发、默认 incoming：A 与 test_kind 距离 1；C 与 test_A 距离 2。
"""

from __future__ import annotations

import uuid
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.harness.contracts import EvidencePack
from app.harness.impact_graph import (
    ImpactNode,
    ImpactResult,
    attach_impact_to_pack,
    build_impact_graph,
    impact_to_graph_paths,
    is_test_path,
)
from app.harness.knowledge import build_evidence_pack
from app.models.index import IndexJob, Relation, RepoFile, Symbol

pytestmark = pytest.mark.asyncio(loop_scope="session")
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SNAPSHOT = "snapshot-impact-1"

# 符号规格：短名 -> (qualified_name, 文件短名, start_line)
_SYMBOL_SPECS: dict[str, tuple[str, str, int]] = {
    "A": ("app.a.a_fn", "a", 10),
    "B": ("app.b.b_fn", "b", 20),
    "C": ("app.c.c_fn", "c", 30),
    "test_A": ("tests.test_a.test_a", "test_a", 5),
    "test_kind": ("app.verifier.verify", "verifier", 3),
}
_FILE_PATHS: dict[str, str] = {
    "a": "app/a.py",
    "b": "app/b.py",
    "c": "app/c.py",
    "test_a": "tests/test_a.py",
    "verifier": "app/verifier.py",
}


@pytest_asyncio.fixture(loop_scope="session")
async def impact_graph(db_session, workspace):
    """插入小型符号图并以唯一 ``index_job_id`` 清理。"""
    job = IndexJob(workspace_id=workspace.id)
    db_session.add(job)
    await db_session.flush()

    files: dict[str, RepoFile] = {}
    for key, path in _FILE_PATHS.items():
        repo_file = RepoFile(
            index_job_id=job.id, workspace_id=workspace.id, path=path
        )
        db_session.add(repo_file)
        files[key] = repo_file
    await db_session.flush()

    symbols: dict[str, Symbol] = {}
    for short_name, (qualified_name, file_key, start_line) in _SYMBOL_SPECS.items():
        symbol = Symbol(
            index_job_id=job.id,
            file_id=files[file_key].id,
            name=qualified_name.rsplit(".", 1)[-1],
            qualified_name=qualified_name,
            kind="function",
            language="python",
            start_line=start_line,
            end_line=start_line + 5,
        )
        db_session.add(symbol)
        symbols[short_name] = symbol
    await db_session.flush()

    # (source, target or None, kind)
    edge_specs: list[tuple[str, str | None, str]] = [
        ("A", "B", "calls"),
        ("B", "C", "calls"),  # 字面 A -> B -> C 调用链
        ("C", "A", "calls"),
        ("test_A", "A", "calls"),
        ("test_kind", "B", "test"),
        ("B", None, "calls"),
    ]
    source_file_keys = {
        "A": "a",
        "B": "b",
        "C": "c",
        "test_A": "test_a",
        "test_kind": "verifier",
    }
    for source, target, kind in edge_specs:
        relation = Relation(
            index_job_id=job.id,
            source_symbol_id=symbols[source].id,
            target_symbol_id=symbols[target].id if target is not None else None,
            target_name=(
                symbols[target].qualified_name if target is not None else "missing_symbol"
            ),
            type=kind,
            resolution_status="resolved" if target is not None else "unresolved",
            source_file_id=files[source_file_keys[source]].id,
        )
        db_session.add(relation)

    await db_session.commit()
    try:
        yield SimpleNamespace(
            job=job,
            symbols=symbols,
            ids={short: str(symbol.id) for short, symbol in symbols.items()},
        )
    finally:
        await db_session.execute(delete(IndexJob).where(IndexJob.id == job.id))
        await db_session.commit()


def _make_hit(path: str = "app/b.py") -> SimpleNamespace:
    return SimpleNamespace(
        chunk_id=f"chunk-{path}:1",
        path=path,
        start_line=1,
        end_line=10,
        content_hash="sha256:file",
        score=0.9,
        sources=["symbol"],
        content="def b_fn(): ...",
    )


async def test_bfs_distances_and_order(db_session, impact_graph) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
    )

    assert isinstance(result, ImpactResult)
    assert result.changed == (impact_graph.ids["B"],)
    assert result.max_depth == 2
    assert result.truncated is False

    by_id = {node.symbol_id: node for node in result.nodes}
    assert by_id[impact_graph.ids["A"]].distance == 1
    assert by_id[impact_graph.ids["test_kind"]].distance == 1
    assert by_id[impact_graph.ids["C"]].distance == 2
    assert by_id[impact_graph.ids["test_A"]].distance == 2

    # 距离升序，同距离按 qualified_name 排序。
    assert [node.qualified_name for node in result.nodes] == [
        "app.a.a_fn",
        "app.verifier.verify",
        "app.c.c_fn",
        "tests.test_a.test_a",
    ]
    assert [(node.distance, node.qualified_name) for node in result.nodes] == sorted(
        (node.distance, node.qualified_name) for node in result.nodes
    )

    # test_A 靠路径判定、test_kind 靠 relation_kind="test" 判定，均进入 affected_tests。
    affected_ids = {node.symbol_id for node in result.affected_tests}
    assert affected_ids == {impact_graph.ids["test_A"], impact_graph.ids["test_kind"]}
    assert by_id[impact_graph.ids["A"]] not in result.affected_tests


async def test_max_depth_excludes_deeper_nodes(db_session, impact_graph) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
        max_depth=1,
    )

    assert result.max_depth == 1
    ids = {node.symbol_id for node in result.nodes}
    assert ids == {impact_graph.ids["A"], impact_graph.ids["test_kind"]}
    assert impact_graph.ids["C"] not in ids
    assert impact_graph.ids["test_A"] not in ids
    assert all(node.distance == 1 for node in result.nodes)


async def test_max_nodes_sets_truncated(db_session, impact_graph) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
        max_nodes=1,
    )

    assert result.truncated is True
    assert len(result.nodes) == 1
    # 截断边界确定：距离 1 的最小 symbol_id 先入。
    assert result.nodes[0].distance == 1


async def test_outgoing_direction_follows_callees(db_session, impact_graph) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
        direction="outgoing",
    )

    by_id = {node.symbol_id: node for node in result.nodes}
    # B -> C 是被调用者，距离 1；B 的调用者 A 不在 outgoing 的 1 跳内（经 C -> A 才到距离 2）。
    assert by_id[impact_graph.ids["C"]].distance == 1
    assert by_id[impact_graph.ids["A"]].distance == 2


async def test_unresolved_edges_are_preserved_not_dropped(
    db_session, impact_graph
) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
    )

    assert result.unresolved_edges  # 非空：B -> missing_symbol
    for edge in result.unresolved_edges:
        assert set(edge) == {"from", "to", "kind", "reason"}
        assert all(isinstance(value, str) for value in edge.values())
    assert any(edge["to"] == "missing_symbol" for edge in result.unresolved_edges)
    missing_edge = next(
        edge for edge in result.unresolved_edges if edge["to"] == "missing_symbol"
    )
    assert missing_edge["from"] == impact_graph.ids["B"]
    assert missing_edge["kind"] == "calls"
    assert missing_edge["reason"] == "unresolved_target"


async def test_deterministic_across_two_calls(db_session, impact_graph) -> None:
    kwargs = dict(
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
    )
    first = await build_impact_graph(db_session, **kwargs)
    second = await build_impact_graph(db_session, **kwargs)
    assert first == second
    assert first.nodes == second.nodes
    assert first.affected_tests == second.affected_tests
    assert first.unresolved_edges == second.unresolved_edges


async def test_impact_to_graph_paths_shape(db_session, impact_graph) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
    )
    paths = impact_to_graph_paths(result)

    assert isinstance(paths, list)
    assert len(paths) == len(result.nodes)
    for path in paths:
        assert set(path) == {"from", "to", "kind", "path", "line"}
        assert all(isinstance(value, str) for value in path.values())
    assert paths  # 非空
    assert {path["path"] for path in paths} <= {
        "app/a.py",
        "app/verifier.py",
        "app/c.py",
        "tests/test_a.py",
    }


async def test_attach_impact_to_pack_does_not_mutate_original(
    db_session, impact_graph
) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=impact_graph.job.id,
        changed_symbol_ids=[impact_graph.ids["B"]],
    )
    pack = build_evidence_pack(
        "pack-impact-1", "query-impact-1", SNAPSHOT, [_make_hit()], created_at=NOW
    )
    assert pack.graph_paths == []

    new_pack = attach_impact_to_pack(pack, result)

    assert isinstance(new_pack, EvidencePack)
    assert new_pack is not pack
    assert pack.graph_paths == []  # 原 pack 未被修改
    assert new_pack.graph_paths == impact_to_graph_paths(result)
    assert new_pack.snapshot_id == pack.snapshot_id
    assert new_pack.items == pack.items


async def test_empty_changed_symbols_returns_empty_result(db_session) -> None:
    result = await build_impact_graph(
        db_session,
        index_job_id=uuid.uuid4(),
        changed_symbol_ids=[],
    )

    assert result.changed == ()
    assert result.nodes == ()
    assert result.affected_tests == ()
    assert result.unresolved_edges == ()
    assert result.truncated is False


async def test_is_test_path_patterns() -> None:
    assert is_test_path("tests/test_api.py") is True
    assert is_test_path("backend/tests/helpers.py") is True
    assert is_test_path("app/service_test.py") is True
    assert is_test_path("src/test/java/Foo.java") is True
    assert is_test_path("app/service.py") is False
    assert is_test_path("") is False


async def test_impact_node_is_frozen() -> None:
    node = ImpactNode(
        symbol_id="s1",
        qualified_name="app.a.a_fn",
        path="app/a.py",
        start_line=10,
        distance=1,
        relation_kind="calls",
    )
    with pytest.raises(FrozenInstanceError):
        node.distance = 2  # type: ignore[misc]

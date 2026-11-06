"""Harness v2 H4 #3 · v1 四臂**管级可比性** harness 契约测试。

层级：

- 纯本地（无 DB）：四臂在占位注册表下各自完成、节点数 1/2/4/3、``spec_hash``
  两两不同、``compare_arms`` 全绿 / 单臂失败 / 编译失败三种结论；
- 默认注册表（真实 handler 适配层，无索引降级、无 LLM）也能跑通；
- 真实 PG（``db_session``，本地无库时 skip）：同 case 重复记录幂等（1 行、不
  覆盖），**I12 隔离**——旧表 ``benchmark_runs`` 行数前后不变，且本模块静态上
  不 import 旧表模型。

测试用唯一 case 前缀，finally 删除本用例插入的 v2 行，不污染开发库。
"""

from __future__ import annotations

import ast
import csv
import importlib.util
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.harness import benchmark_arms
from app.harness.benchmark_arms import (
    ARMS,
    compare_arms,
    run_all_arms,
    run_arm_benchmark,
)
from app.harness.benchmark_v2 import BenchmarkV2Store
from app.harness.graph_compiler import GraphCompilationError
from app.harness.node_providers import (
    NodeProviderRegistry,
    NodeProviderSpec,
    default_in_memory_registry,
)
from app.models.benchmarks_v2 import BenchmarkRunV2

FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "harness_v2"
    / "run_v1_presets.json"
)

#: 与 presets.py 的四臂图一致（single/direct/fixed/supervisor）。
EXPECTED_NODE_COUNTS = {"single": 1, "direct": 2, "fixed": 4, "supervisor": 3}

_CASE_GOAL = "plumbing comparability case"


def _placeholder_registry() -> NodeProviderRegistry:
    """确定性占位注册表：不跑子进程、不触网，只验证调度与记录链路。"""

    return default_in_memory_registry()


def _registry_with_failing_role(role: str) -> NodeProviderRegistry:
    """注册表：指定 role 的 handler 抛异常，其余 role 正常完成。

    只有 ``fixed`` 图包含 ``tester``，因此可精确制造「四臂中单臂失败」。
    """

    registry = NodeProviderRegistry()
    for candidate in ("planner", "coder", "tester", "reviewer", "coordinator"):

        async def handler(
            node: Any,
            inputs: dict[str, Any],
            *,
            _role: str = candidate,
            _fail: str = role,
        ) -> dict[str, Any]:
            del node, inputs
            if _role == _fail:
                raise RuntimeError(f"injected failure for role {_fail!r}")
            return {"summary": f"{_role} ok", "result": {}}

        registry.register(
            NodeProviderSpec(
                role=candidate,
                input_schema="TurnInput",
                output_schema="TurnOutput",
                handler=handler,
                requires_evidence=candidate not in ("planner", "coordinator"),
            )
        )
    return registry


async def _run_arm(arm: str, **kwargs: Any) -> dict[str, Any]:
    return await run_arm_benchmark(
        arm,
        case_id=f"case-{arm}",
        goal=_CASE_GOAL,
        run_id=f"run-{arm}",
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
        **kwargs,
    )


# ---------------------------------------------------------------- 四臂结构指标


def test_arms_match_v1_benchmark_fixture() -> None:
    """ARMS 以 run_v1_presets.json 的 ``v1_benchmark_arm`` 为准（漂移即失败）。"""

    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    expected = tuple(
        preset["name"]
        for preset in payload["presets"]
        if preset.get("v1_benchmark_arm") is True
    )
    assert expected == ARMS
    assert payload["benchmark_isolation"].startswith("v1 results must never be mixed")


@pytest.mark.parametrize(("arm", "expected_nodes"), list(EXPECTED_NODE_COUNTS.items()))
async def test_each_arm_completes_with_expected_node_count(
    arm: str, expected_nodes: int
) -> None:
    result = await _run_arm(arm)

    assert result["arm"] == arm
    assert result["compiled"] is True
    assert result["status"] == "completed"
    assert result["failure_kind"] is None
    assert result["node_count"] == expected_nodes
    assert len(result["node_statuses"]) == expected_nodes
    assert set(result["node_statuses"].values()) == {"completed"}
    assert result["preset"] == arm
    assert result["harness_version"] == "v2"
    assert result["duration_ms"] >= 0
    assert len(result["spec_hash"]) == 64
    assert result["recorded"] is False
    assert result["run_uid"].startswith(f"v2-{arm}-case-{arm}-")


async def test_spec_hashes_are_distinct_across_arms() -> None:
    results = await run_all_arms(
        case_id="case-hashes",
        goal=_CASE_GOAL,
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
    )

    hashes = [results[arm]["spec_hash"] for arm in ARMS]
    assert len(set(hashes)) == len(ARMS)
    assert all(len(digest) == 64 for digest in hashes)


async def test_all_arms_report_v2_and_non_negative_duration() -> None:
    results = await run_all_arms(
        case_id="case-structural",
        goal=_CASE_GOAL,
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
    )

    assert list(results) == list(ARMS)
    for arm in ARMS:
        assert results[arm]["harness_version"] == "v2"
        assert results[arm]["duration_ms"] >= 0
        assert results[arm]["compiled"] is True
        assert results[arm]["status"] == "completed"


async def test_default_registry_uses_real_handler_adapters() -> None:
    """registry=None 时走 build_real_registry：无索引降级、tester 无副作用命令。"""

    result = await run_arm_benchmark(
        "fixed",
        case_id="case-real-default",
        goal=_CASE_GOAL,
        run_id="run-real-default",
        workspace_id="workspace-arms",
    )

    assert result["status"] == "completed"
    assert set(result["node_statuses"].values()) == {"completed"}
    assert result["harness_version"] == "v2"


# ------------------------------------------- Round 9：真实检索指标可复现
#
# 指标口径归 ``benchmarks/runner.py``，本刀新增的 ``benchmarks/retrieval_v2.py``
# 只换数据来源（进程内 hybrid_search + 已有索引）与落盘位置（v2 分表），
# 打分/聚合直接复用 runner。这里验证两件事：
#   1. 同一输入重复打分/聚合，结果逐字段一致（纯函数可复现）；
#   2. 真实跑落盘的 summary JSON 与 detail CSV 重算结果一致（读回比对）。


def _load_retrieval_v2() -> Any:
    """按路径加载脚本，避免把 ``benchmarks/`` 变成安装包。"""

    path = Path(__file__).resolve().parents[2] / "benchmarks" / "retrieval_v2.py"
    assert path.is_file(), f"missing benchmark script: {path}"
    spec = importlib.util.spec_from_file_location("retrieval_v2_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RETRIEVAL_ITEM = {
    "id": "case-repro-001",
    "query": "deterministic scoring case",
    "language": "python",
    "workspace": ".",
    "gold_files": ["app/a.py", "app/c.py"],
    "gold_symbols": ["pkg.C"],
}

_RETRIEVAL_HITS = [
    {"path": "app/b.py", "symbol_name": "B"},
    {"path": "app/a.py", "symbol_name": "A"},
    {"path": "app/c.py", "symbol_name": "C"},
]


def test_retrieval_metrics_are_deterministic_across_repeated_scoring() -> None:
    module = _load_retrieval_v2()

    first = module.score_item(_RETRIEVAL_ITEM, _RETRIEVAL_HITS)
    second = module.score_item(_RETRIEVAL_ITEM, _RETRIEVAL_HITS)

    assert first == second
    assert first["top1"] is False  # 第一名 app/b.py 不是 gold
    assert first["first_gold_rank"] == 2  # 第一个 gold 在 app/a.py
    assert first["reciprocal_rank"] == 0.5  # MRR = 1/2
    assert first["recall_at_5"] == 1.0  # 两个 gold 都在 top5
    assert first["recall_at_10"] == 1.0
    assert first["symbol_rank"] == 3  # pkg.C 在第三名

    row_first = module.build_detail_row(
        _RETRIEVAL_ITEM, workspace="demo/repo", hits=_RETRIEVAL_HITS, latency_ms=12.3
    )
    row_second = module.build_detail_row(
        _RETRIEVAL_ITEM, workspace="demo/repo", hits=_RETRIEVAL_HITS, latency_ms=12.3
    )
    assert row_first == row_second
    assert row_first["top1"] == 0
    assert row_first["recall_at_5"] == "1.0000"
    assert row_first["reciprocal_rank"] == "0.5000"

    assert module.aggregate_rows([row_first]) == module.aggregate_rows([row_second])


def test_persisted_retrieval_summary_matches_detail_recompute() -> None:
    """真实运行的 summary 与 detail CSV 重算一致（落盘结果读回比对）。"""

    root = Path(__file__).resolve().parents[2]
    run_dir = root / "benchmarks" / "results" / "2026-11-06-A-hybrid-v2-round9"
    summary_path = run_dir / "retrieval_v2_summary.json"
    detail_path = run_dir / "retrieval_v2_detail.csv"
    if not (summary_path.is_file() and detail_path.is_file()):
        pytest.skip("real Round 9 retrieval artifacts are not present in this checkout")

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    with detail_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == payload["items"] == 30
    assert payload["mode"] == "hybrid"
    assert payload["rerank"] is False

    module = _load_retrieval_v2()
    recomputed = module.aggregate_rows(rows)
    assert round(recomputed["recall_at_5"], 4) == payload["recall_at_5"]
    assert round(recomputed["recall_at_10"], 4) == payload["recall_at_10"]
    assert round(recomputed["mrr"], 4) == payload["mrr"]
    assert round(recomputed["top1"], 4) == payload["top1"]
    assert round(recomputed["hit_at_5"], 4) == payload["hit_at_5"]
    assert round(recomputed["hit_at_10"], 4) == payload["hit_at_10"]
    assert recomputed["items"] == payload["items"]
    assert recomputed["errors"] == payload["errors"] == 0


# ---------------------------------------------------------------- compare_arms


async def test_compare_arms_all_green() -> None:
    results = await run_all_arms(
        case_id="case-compare-green",
        goal=_CASE_GOAL,
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
    )

    report = compare_arms(results)

    assert report["arms"] == list(ARMS)
    assert report["comparable"] is True
    assert report["checks"] == {
        "same_harness_version": True,
        "all_compiled": True,
        "all_settled": True,
        "distinct_spec_hashes": True,
    }
    assert len(report["table"]) == len(ARMS)
    assert [row["arm"] for row in report["table"]] == list(ARMS)
    assert {row["node_count"] for row in report["table"]} == {1, 2, 3, 4}
    assert report["reasons"] == []


async def test_one_failed_arm_breaks_comparability() -> None:
    """tester 失败只影响 fixed 臂：all_settled=False，给出可读原因。"""

    results = await run_all_arms(
        case_id="case-compare-failed",
        goal=_CASE_GOAL,
        workspace_id="workspace-arms",
        registry=_registry_with_failing_role("tester"),
    )

    assert results["fixed"]["status"] == "failed"
    assert results["fixed"]["node_statuses"]["tester"] == "failed"
    # reviewer 依赖 tester 与 coder，tester 失败后由引擎标 blocked（无 NodeResult）。
    assert results["fixed"]["node_statuses"]["reviewer"] == "blocked"
    for arm in ("single", "direct", "supervisor"):
        assert results[arm]["status"] == "completed"

    report = compare_arms(results)

    assert report["comparable"] is False
    assert report["checks"] == {
        "same_harness_version": True,
        "all_compiled": True,
        "all_settled": False,
        "distinct_spec_hashes": True,
    }
    assert report["reasons"]
    assert any("fixed" in reason for reason in report["reasons"])


async def test_compile_failure_is_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    """编译失败降级为结构化结果，四臂全不可比但不抛异常。"""

    def explode(spec: Any) -> Any:
        del spec
        raise GraphCompilationError("graph_invalid: injected compile failure")

    monkeypatch.setattr(benchmark_arms, "compile_spec", explode)

    results = await run_all_arms(
        case_id="case-compile-failed",
        goal=_CASE_GOAL,
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
    )

    for arm in ARMS:
        assert results[arm]["compiled"] is False
        assert results[arm]["status"] == "failed"
        assert results[arm]["failure_kind"] == "compile_error"
        assert results[arm]["node_count"] == 0
        assert results[arm]["node_statuses"] == {}
        assert results[arm]["recorded"] is False
        assert results[arm]["harness_version"] == "v2"

    report = compare_arms(results)
    assert report["comparable"] is False
    assert report["checks"]["all_compiled"] is False
    assert any("did not compile" in reason for reason in report["reasons"])


def test_compare_arms_rejects_incomplete_arm_set() -> None:
    green = {
        arm: {
            "arm": arm,
            "compiled": True,
            "status": "completed",
            "node_count": EXPECTED_NODE_COUNTS[arm],
            "duration_ms": 1.0,
            "preset": arm,
            "spec_hash": arm[0] * 64,
            "harness_version": "v2",
        }
        for arm in ARMS[:3]
    }

    report = compare_arms(green)

    assert report["comparable"] is False
    assert report["checks"]["distinct_spec_hashes"] is False
    assert any("expected all four" in reason for reason in report["reasons"])


def test_compare_arms_empty_input_is_not_comparable() -> None:
    report = compare_arms({})

    assert report["arms"] == []
    assert report["comparable"] is False
    assert report["table"] == []
    assert all(value is False for value in report["checks"].values())
    assert report["reasons"] == ["no arm results were provided"]


# ------------------------------------------------------- I12：旧表零写（静态）


def test_module_does_not_import_legacy_benchmark_model() -> None:
    """静态证据：本模块不 import ``app.models.benchmark``（旧表零写的结构前提）。"""

    source = Path(benchmark_arms.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)

    assert "app.models.benchmark" not in imported
    assert "app.models.benchmark.BenchmarkRun" not in source


# ---------------------------------------------------- 真实 PG：幂等 + I12 隔离


@pytest_asyncio.fixture(loop_scope="session")
async def pg_case_token(db_session):
    """每个用例唯一的 case 前缀，结束时删除本用例插入的所有 v2 行。"""

    token = uuid.uuid4().hex
    try:
        yield token
    finally:
        try:
            await db_session.execute(
                delete(BenchmarkRunV2).where(
                    BenchmarkRunV2.case_id.like(f"{token}%")
                )
            )
            await db_session.commit()
        except Exception:  # noqa: BLE001 - 清理失败不掩盖测试结论
            await db_session.rollback()


@pytest.mark.asyncio(loop_scope="session")
async def test_record_is_idempotent_and_legacy_table_unchanged(
    db_session, pg_case_token
) -> None:
    case_id = f"{pg_case_token}-idem"
    store = BenchmarkV2Store(db_session)
    before_legacy = await store.count_legacy_runs()

    first = await run_arm_benchmark(
        "fixed",
        case_id=case_id,
        goal="repeatable case",
        run_id="run-first",
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
        store=store,
        session=db_session,
    )
    await db_session.flush()
    # 第二次用不同 run_id：run_id 不进入 RunSpec，必须命中同一 run_uid。
    second = await run_arm_benchmark(
        "fixed",
        case_id=case_id,
        goal="repeatable case",
        run_id="run-second",
        workspace_id="workspace-arms",
        registry=_placeholder_registry(),
        store=store,
        session=db_session,
    )
    await db_session.flush()

    assert first["recorded"] is True
    assert second["recorded"] is True
    assert first["run_uid"] == second["run_uid"]
    assert first["spec_hash"] == second["spec_hash"]
    assert first["status"] == "completed" == second["status"]

    rows = (
        await db_session.scalars(
            select(BenchmarkRunV2).where(BenchmarkRunV2.case_id == case_id)
        )
    ).all()
    assert len(rows) == 1  # 同 run_uid 不新增行

    row = rows[0]
    assert row.harness_version == "v2"
    assert row.arm == "fixed"
    assert row.preset == "fixed"
    assert row.spec_hash == first["spec_hash"]
    assert row.mrr is None  # 无真实索引/LLM：不伪造质量指标
    assert row.top1 is None
    assert row.metrics["node_count"] == 4.0
    assert row.metrics["quality_metrics_available"] == 0.0
    assert row.metrics["node_statuses"] == first["node_statuses"]

    after_legacy = await store.count_legacy_runs()
    assert after_legacy == before_legacy  # I12：旧表行数不变

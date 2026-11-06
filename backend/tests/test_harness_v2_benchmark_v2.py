"""Harness v2 H7 第二刀 · ``benchmark_runs_v2`` 分表 + v2 记录器契约测试。

层级（与 ``tests/test_harness_v2_run_tables.py`` 同风格）：

- 静态契约断言（无 DB）：``benchmark_runs_v2`` 元数据列名/列序、唯一约束名、
  可空性、跨方言类型白名单、索引；
- **旧表冻结断言**：``benchmark_runs``（``models/benchmark.py``）的列集合
  与本刀前完全一致（元数据级「无 diff」可执行证据；文件级无 diff 由
  ``git status`` 在 docs/51 §4 自证）；
- 迁移文件静态校验：importlib 加载 + ``walk_revisions()`` 链断言（与 head
  脱钩）+ AST 逐列比对 ORM metadata；
- sqlite 真实建表：只建 ``benchmark_runs_v2``，插行往返、默认值、唯一约束；
- 纯函数用例：``derive_run_uid`` 确定性与防碰撞；
- 真实 PG（``db_session``）：``record_v2_run`` 字段齐全、幂等（同 run_uid
  二次 → 1 行、返回既有）、``list_v2_runs`` 过滤、**I12 隔离断言**
  （``count(benchmark_runs)`` 前后快照一致——旧表本刀零写的可执行证据）。

真实 PG 用例用唯一 id 并在 finally 里删行，不污染开发库。
"""

from __future__ import annotations

import ast
import importlib.util
import uuid
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    String,
    UniqueConstraint,
    Uuid,
    create_engine,
    delete,
    func,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.db import SessionLocal
from app.harness.benchmark_v2 import HARNESS_VERSION_V2, BenchmarkV2Store, derive_run_uid
from app.harness.graph_compiler import spec_hash
from app.harness.presets import build_run_spec, map_agent_mode
from app.models.benchmark import BenchmarkRun
from app.models.benchmarks_v2 import BenchmarkRunV2

NEW_REVISION = "c9d4e7a2b8f5"
PREVIOUS_REVISION = "e5b0c9d2a7f1"
REVISION_FILENAME = f"{NEW_REVISION}_add_benchmark_runs_v2.py"
BACKEND_DIR = Path(__file__).resolve().parents[1]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"

TABLE = BenchmarkRunV2.__table__
TABLE_NAME = "benchmark_runs_v2"

# ---------------------------------------------------------------- 静态契约断言

EXPECTED_COLUMNS: tuple[str, ...] = (
    "id",
    "run_uid",
    "harness_version",
    "agent_mode",
    "preset",
    "spec_id",
    "spec_hash",
    "snapshot_id",
    "policy_id",
    "case_id",
    "arm",
    "mrr",
    "top1",
    "latency_ms",
    "metrics",
    "notes",
    "created_at",
)

EXPECTED_NULLABLE: dict[str, bool] = {
    "id": False,
    "run_uid": False,
    "harness_version": False,
    "agent_mode": False,
    "preset": False,
    "spec_id": False,
    "spec_hash": False,
    "snapshot_id": True,
    "policy_id": True,
    "case_id": False,
    "arm": False,
    "mrr": True,
    "top1": True,
    "latency_ms": True,
    "metrics": False,
    "notes": True,
    "created_at": False,
}

EXPECTED_TYPES: dict[str, tuple[type, int | None]] = {
    "id": (Uuid, None),
    "run_uid": (String, None),
    "harness_version": (String, 8),
    "agent_mode": (String, 16),
    "preset": (String, 16),
    "spec_id": (String, None),
    "spec_hash": (String, 64),
    "snapshot_id": (String, None),
    "policy_id": (String, None),
    "case_id": (String, None),
    "arm": (String, None),
    "mrr": (Float, None),
    "top1": (Float, None),
    "latency_ms": (Float, None),
    "metrics": (JSON, None),
    "notes": (String, None),
    "created_at": (DateTime, None),
}

EXPECTED_UNIQUE = (("run_uid",), "uq_benchmark_runs_v2_run_uid")

EXPECTED_INDEXES: dict[str, tuple[tuple[str, ...], bool]] = {
    "ix_benchmark_runs_v2_arm": (("arm", "created_at"), False),
    "ix_benchmark_runs_v2_version": (("harness_version", "created_at"), False),
}

#: 旧表 ``benchmark_runs`` 的冻结列序（本刀前的现状，改动即失败）。
LEGACY_COLUMNS: tuple[str, ...] = (
    "id",
    "suite",
    "version",
    "run_label",
    "model",
    "prompt_version",
    "index_job_id",
    "metrics",
    "created_at",
)


def test_declared_columns_match_contract() -> None:
    actual = tuple(column.name for column in TABLE.columns)
    assert actual == EXPECTED_COLUMNS, f"{TABLE_NAME} columns drifted: {actual}"


def test_unique_constraints_are_named_and_complete() -> None:
    uniques = {
        tuple(sorted(column.name for column in constraint.columns)): constraint.name
        for constraint in TABLE.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert uniques == {tuple(sorted(EXPECTED_UNIQUE[0])): EXPECTED_UNIQUE[1]}


def test_every_column_nullability_matches_contract() -> None:
    assert set(EXPECTED_NULLABLE) == set(TABLE.columns.keys())
    for column_name, nullable in EXPECTED_NULLABLE.items():
        assert TABLE.columns[column_name].nullable is nullable, (
            f"{TABLE_NAME}.{column_name} nullable={TABLE.columns[column_name].nullable}"
        )


def test_only_cross_dialect_column_types_are_used() -> None:
    # 精确类型比较而非 isinstance：JSONB 是 JSON 的子类，isinstance 会漏放 PG 专有类型。
    portable_types = (Uuid, String, Float, JSON, DateTime)
    for column in TABLE.columns:
        assert type(column.type) in portable_types, (
            f"{TABLE_NAME}.{column.name} uses non-portable type {column.type!r}"
        )


def test_column_types_lengths_and_timezone_match_contract() -> None:
    for column_name, (expected_type, expected_length) in EXPECTED_TYPES.items():
        column_type = TABLE.columns[column_name].type
        assert type(column_type) is expected_type, (
            f"{TABLE_NAME}.{column_name} type={type(column_type).__name__}"
        )
        assert getattr(column_type, "length", None) == expected_length, (
            f"{TABLE_NAME}.{column_name} length drifted"
        )
        if expected_type is DateTime:
            assert column_type.timezone is True, (
                f"{TABLE_NAME}.{column_name} must be timezone-aware"
            )


def test_indexes_match_contract() -> None:
    actual = {
        index.name: (tuple(column.name for column in index.columns), bool(index.unique))
        for index in TABLE.indexes
    }
    assert actual == EXPECTED_INDEXES


def test_models_package_exports_benchmark_run_v2() -> None:
    import app.models as models

    assert "BenchmarkRunV2" in models.__all__
    assert getattr(models, "BenchmarkRunV2", None) is BenchmarkRunV2


def test_legacy_benchmark_table_is_untouched() -> None:
    """旧表 ``benchmark_runs`` 元数据级冻结（models/benchmark.py 无 diff 的证据）。

    列集合与 docs/25 §9.2「旧 benchmark CSV 与 benchmark_runs 保持不动」一致；
    旧表没有 ``harness_version`` 列——I12 的表级隔离靠**分表**承载，而不是
    往旧表加列。文件级无 diff 由 ``git status --short`` 在 docs/51 §4 自证。
    """
    legacy_columns = tuple(column.name for column in BenchmarkRun.__table__.columns)
    assert legacy_columns == LEGACY_COLUMNS
    assert "harness_version" not in legacy_columns
    # 旧表不得新增任何唯一约束 / 索引。
    assert not [
        constraint
        for constraint in BenchmarkRun.__table__.constraints
        if isinstance(constraint, UniqueConstraint)
    ]
    assert not BenchmarkRun.__table__.indexes


# ------------------------------------------------------------ 迁移文件静态校验


def _load_revision_module() -> Any:
    revision_path = VERSIONS_DIR / REVISION_FILENAME
    assert revision_path.is_file(), revision_path
    spec = importlib.util.spec_from_file_location("h2_benchmark_v2_revision", revision_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parse_revision_tree() -> ast.Module:
    return ast.parse((VERSIONS_DIR / REVISION_FILENAME).read_text(encoding="utf-8"))


def _function_calls(tree: ast.Module, function_name: str) -> list[ast.Call]:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            calls: list[ast.Call] = []
            for statement in node.body:
                if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                    calls.append(statement.value)
            return calls
    raise AssertionError(f"{function_name}() not found in revision file")


def _call_name(call: ast.Call) -> str:
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return getattr(call.func, "id", "")


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _migration_table_spec() -> tuple[list[tuple[Any, ...]], dict[Any, str]]:
    columns: list[tuple[Any, ...]] = []
    uniques: dict[Any, str] = {}
    seen_tables: list[str] = []
    for call in _function_calls(_parse_revision_tree(), "upgrade"):
        if _call_name(call) != "create_table":
            continue
        table_name = call.args[0].value
        seen_tables.append(table_name)
        for argument in call.args[1:]:
            call_name = _call_name(argument)
            if call_name == "Column":
                column_name = argument.args[0].value
                type_call = argument.args[1]
                type_name = type_call.func.attr
                length = None
                for type_keyword in type_call.keywords:
                    if type_keyword.arg == "length":
                        length = type_keyword.value.value
                nullable_node = _keyword(argument, "nullable")
                assert nullable_node is not None, f"{table_name}.{column_name} needs nullable"
                server_default: str | None = None
                default_node = _keyword(argument, "server_default")
                if default_node is not None:
                    assert _call_name(default_node) == "text"
                    server_default = default_node.args[0].value
                columns.append(
                    (
                        column_name,
                        type_name,
                        length,
                        nullable_node.value,
                        server_default,
                    )
                )
            elif call_name == "UniqueConstraint":
                constraint_name = _keyword(argument, "name")
                assert constraint_name is not None
                key = tuple(sorted(node.value for node in argument.args))
                uniques[key] = constraint_name.value
    assert seen_tables == [TABLE_NAME], seen_tables
    return columns, uniques


def _migration_index_specs() -> dict[str, tuple[str, tuple[str, ...], bool]]:
    specs: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    for call in _function_calls(_parse_revision_tree(), "upgrade"):
        if _call_name(call) != "create_index":
            continue
        index_name = call.args[0].value
        table_name = call.args[1].value
        columns = tuple(element.value for element in call.args[2].elts)
        unique_node = _keyword(call, "unique")
        assert unique_node is not None
        specs[index_name] = (table_name, columns, unique_node.value)
    return specs


def _server_default_text(column: Any) -> str | None:
    """把 ORM 的 server_default 归一成迁移文件里 ``sa.text(...)`` 的字面量。"""
    if column.server_default is None:
        return None
    argument = column.server_default.arg
    literal = getattr(argument, "text", None)
    if literal is not None:
        return literal
    from sqlalchemy.dialects import postgresql

    return str(argument.compile(dialect=postgresql.dialect()))


def _metadata_table_spec() -> tuple[list[tuple[Any, ...]], dict[Any, str]]:
    columns: list[tuple[Any, ...]] = []
    for column in TABLE.columns:
        columns.append(
            (
                column.name,
                type(column.type).__name__,
                getattr(column.type, "length", None),
                column.nullable,
                _server_default_text(column),
            )
        )
    uniques = {
        tuple(sorted(column.name for column in constraint.columns)): constraint.name
        for constraint in TABLE.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    return columns, uniques


def test_migration_revision_is_chained_and_callable() -> None:
    module = _load_revision_module()
    assert module.revision == NEW_REVISION
    assert module.down_revision == PREVIOUS_REVISION
    assert module.branch_labels is None
    assert callable(module.upgrade)
    assert callable(module.downgrade)

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    script = ScriptDirectory.from_config(config)
    # 与「谁是 head」脱钩：断言新 rev 存在于迁移链且父节点正确。
    revisions = {revision.revision: revision for revision in script.walk_revisions()}
    assert NEW_REVISION in revisions
    assert revisions[NEW_REVISION].down_revision == PREVIOUS_REVISION
    revision = script.get_revision(NEW_REVISION)
    assert revision is not None
    assert revision.down_revision == PREVIOUS_REVISION


def test_migration_matches_orm_metadata_column_by_column() -> None:
    assert _migration_table_spec() == _metadata_table_spec()


def test_migration_indexes_match_orm_metadata() -> None:
    metadata_indexes: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    for index in TABLE.indexes:
        metadata_indexes[index.name] = (
            TABLE_NAME,
            tuple(column.name for column in index.columns),
            bool(index.unique),
        )
    assert _migration_index_specs() == metadata_indexes


def test_migration_downgrade_reverses_upgrade() -> None:
    tree = _parse_revision_tree()
    upgrade_sequence = [
        (_call_name(call), call.args[0].value) for call in _function_calls(tree, "upgrade")
    ]
    downgrade_sequence = [
        (_call_name(call), call.args[0].value) for call in _function_calls(tree, "downgrade")
    ]
    expected_downgrade = [
        (kind.replace("create_", "drop_"), name) for kind, name in reversed(upgrade_sequence)
    ]
    assert downgrade_sequence == expected_downgrade


def test_migration_source_mentions_every_column() -> None:
    source = (VERSIONS_DIR / REVISION_FILENAME).read_text(encoding="utf-8")
    assert f"'{TABLE_NAME}'" in source
    for column_name in EXPECTED_COLUMNS:
        assert f"'{column_name}'" in source, f"{TABLE_NAME}.{column_name} missing"


# ------------------------------------------------------------- 纯函数：run_uid


def test_derive_run_uid_is_deterministic() -> None:
    first = derive_run_uid("single", "case-a", "a" * 64)
    second = derive_run_uid("single", "case-a", "a" * 64)
    assert first == second
    assert first.startswith("v2-single-case-a-")
    assert first.endswith("a" * 64)


def test_derive_run_uid_changes_with_case_and_hash() -> None:
    base = derive_run_uid("single", "case-a", "a" * 64)
    assert derive_run_uid("single", "case-b", "a" * 64) != base
    assert derive_run_uid("single", "case-a", "b" * 64) != base
    assert derive_run_uid("direct", "case-a", "a" * 64) != base


def test_derive_run_uid_normalizes_arm_alias() -> None:
    # docs/26 §2.2：fixed 的 v1 别名是 multi —— 同一臂不同写法派生同一 run_uid。
    assert derive_run_uid("multi", "case-a", "a" * 64) == derive_run_uid(
        "fixed", "case-a", "a" * 64
    )
    assert derive_run_uid(" SINGLE ", "case-a", "a" * 64) == derive_run_uid(
        "single", "case-a", "a" * 64
    )


def test_derive_run_uid_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="unknown agent_mode"):
        derive_run_uid("chaos", "case-a", "a" * 64)


# -------------------------------------------------------------- sqlite 真实往返


@pytest.fixture()
def sqlite_engine():
    """纯本地内存库：只建 benchmark_runs_v2，不触碰其他表。"""
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        TABLE.create(bind=connection)
    yield engine
    engine.dispose()


def _single_spec(spec_id: str):
    mapping = map_agent_mode("single")
    return build_run_spec(
        mapping, spec_id=spec_id, run_id=f"run-{spec_id}", goal="benchmark case"
    )


def _fixed_spec(spec_id: str):
    mapping = map_agent_mode("fixed")
    return build_run_spec(
        mapping, spec_id=spec_id, run_id=f"run-{spec_id}", goal="benchmark case"
    )


def test_rows_roundtrip_through_sqlite(sqlite_engine) -> None:
    metrics = {"mrr": 0.75, "top1": 1.0, "latency_ms": 123.5, "coverage": 0.9}
    with Session(bind=sqlite_engine, expire_on_commit=False) as session:
        session.add(
            BenchmarkRunV2(
                run_uid="v2-single-case-1-" + "a" * 64,
                harness_version="v2",
                agent_mode="single",
                preset="single",
                spec_id="spec-b2-1",
                spec_hash="a" * 64,
                snapshot_id="snapshot",
                policy_id="policy-read-only",
                case_id="case-1",
                arm="single",
                mrr=0.75,
                top1=1.0,
                latency_ms=123.5,
                metrics=metrics,
                notes="sqlite roundtrip",
            )
        )
        session.commit()

    with Session(bind=sqlite_engine) as session:
        row = session.scalar(
            select(BenchmarkRunV2).where(BenchmarkRunV2.spec_id == "spec-b2-1")
        )
        assert row is not None
        assert isinstance(row.id, uuid.UUID)
        assert row.run_uid == "v2-single-case-1-" + "a" * 64
        assert row.harness_version == "v2"
        assert row.agent_mode == "single"
        assert row.preset == "single"
        assert row.spec_hash == "a" * 64
        assert row.snapshot_id == "snapshot"
        assert row.policy_id == "policy-read-only"
        assert row.case_id == "case-1"
        assert row.arm == "single"
        assert row.mrr == 0.75
        assert row.top1 == 1.0
        assert row.latency_ms == 123.5
        assert row.metrics == metrics
        assert row.notes == "sqlite roundtrip"
        assert row.created_at is not None


def test_column_defaults_apply_on_insert(sqlite_engine) -> None:
    with Session(bind=sqlite_engine) as session:
        session.add(
            BenchmarkRunV2(
                run_uid="v2-single-defaults-" + "b" * 64,
                agent_mode="single",
                preset="single",
                spec_id="spec-b2-defaults",
                spec_hash="b" * 64,
                case_id="defaults",
                arm="single",
            )
        )
        session.commit()

    with Session(bind=sqlite_engine) as session:
        row = session.scalar(
            select(BenchmarkRunV2).where(BenchmarkRunV2.spec_id == "spec-b2-defaults")
        )
        assert row is not None
        assert row.harness_version == "v2"
        assert row.snapshot_id is None
        assert row.policy_id is None
        assert row.mrr is None
        assert row.top1 is None
        assert row.latency_ms is None
        assert row.metrics == {}
        assert row.notes is None
        assert row.created_at is not None


def test_unique_run_uid_rejects_duplicates(sqlite_engine) -> None:
    run_uid = "v2-single-dup-" + "c" * 64
    with Session(bind=sqlite_engine) as session:
        session.add(
            BenchmarkRunV2(
                run_uid=run_uid,
                agent_mode="single",
                preset="single",
                spec_id="spec-b2-dup",
                spec_hash="c" * 64,
                case_id="dup",
                arm="single",
            )
        )
        session.commit()

    with Session(bind=sqlite_engine) as session:
        session.add(
            BenchmarkRunV2(
                run_uid=run_uid,
                agent_mode="single",
                preset="single",
                spec_id="spec-b2-dup",
                spec_hash="c" * 64,
                case_id="dup",
                arm="single",
            )
        )
        with pytest.raises(IntegrityError) as excinfo:
            session.commit()
        session.rollback()
        assert "run_uid" in str(excinfo.value)
        assert len(session.scalars(select(BenchmarkRunV2)).all()) == 1


# ----------------------------------------------------------------- 真实 PG 用例


@pytest_asyncio.fixture(loop_scope="session")
async def pg_case_token(db_session):
    """每个用例唯一的 case 前缀，结束时删掉本用例插入的所有 v2 行。"""
    token = uuid.uuid4().hex
    try:
        yield token
    finally:
        try:
            await db_session.execute(
                delete(BenchmarkRunV2).where(BenchmarkRunV2.case_id.like(f"{token}%"))
            )
            await db_session.commit()
        except Exception:  # noqa: BLE001 - 清理失败不掩盖测试结论
            await db_session.rollback()


@pytest.mark.asyncio(loop_scope="session")
async def test_record_v2_run_writes_complete_row(db_session, pg_case_token) -> None:
    case_id = f"{pg_case_token}-full"
    spec = _single_spec(f"spec-{case_id}")
    metrics = {"mrr": 0.875, "top1": 1.0, "latency_ms": 42.5, "coverage": 0.9}

    store = BenchmarkV2Store(db_session)
    row = await store.record_v2_run(
        agent_mode="single",
        case_id=case_id,
        spec=spec,
        spec_id=spec.spec_id,
        metrics=metrics,
        policy_id="policy-read-only",
        notes="pg roundtrip",
    )
    await db_session.flush()
    # 记录器本身不 commit（事务边界由调用方控制）；本用例要让独立 Session 读到，
    # 在这里提交，行由 pg_case_token 夹具的 finally 删行兜底清理。
    await db_session.commit()

    assert row["run_uid"] == derive_run_uid("single", case_id, spec_hash(spec))
    assert row["harness_version"] == "v2"
    assert row["agent_mode"] == "single"
    assert row["preset"] == "single"
    assert row["spec_id"] == spec.spec_id
    assert row["spec_hash"] == spec_hash(spec)
    # snapshot_id 缺省回落 spec.snapshot_id（map_agent_mode 的默认 "snapshot"）。
    assert row["snapshot_id"] == spec.snapshot_id
    assert row["policy_id"] == "policy-read-only"
    assert row["case_id"] == case_id
    assert row["arm"] == "single"
    assert row["mrr"] == 0.875
    assert row["top1"] == 1.0
    assert row["latency_ms"] == 42.5
    assert row["metrics"] == metrics  # metrics 原样入行，不裁剪
    assert row["notes"] == "pg roundtrip"
    assert row["created_at"] is not None

    # 换一个 Session 读取，强制从库里反序列化，避免 identity map 直接命中内存对象。
    async with SessionLocal() as reader:
        stored = (
            await reader.scalars(
                select(BenchmarkRunV2).where(BenchmarkRunV2.run_uid == row["run_uid"])
            )
        ).one()
        assert stored.harness_version == "v2"
        assert stored.spec_hash == spec_hash(spec)
        assert stored.metrics == metrics


@pytest.mark.asyncio(loop_scope="session")
async def test_record_v2_run_is_idempotent(db_session, pg_case_token) -> None:
    case_id = f"{pg_case_token}-idem"
    spec = _single_spec(f"spec-{case_id}")
    store = BenchmarkV2Store(db_session)

    first = await store.record_v2_run(
        agent_mode="single",
        case_id=case_id,
        spec=spec,
        spec_id=spec.spec_id,
        metrics={"mrr": 0.5, "top1": 0.5, "latency_ms": 10.0},
    )
    await db_session.flush()

    # 同 run_uid 二次（metrics 不同也不覆盖）：返回既有行。
    second = await store.record_v2_run(
        agent_mode="single",
        case_id=case_id,
        spec=spec,
        spec_id=spec.spec_id,
        metrics={"mrr": 0.9, "top1": 0.9, "latency_ms": 99.0},
    )
    await db_session.flush()

    assert second["run_uid"] == first["run_uid"]
    assert second["id"] == first["id"]
    assert second["mrr"] == 0.5  # 既有行未被覆盖
    assert second["metrics"] == {"mrr": 0.5, "top1": 0.5, "latency_ms": 10.0}

    total = await db_session.scalar(
        select(func.count())
        .select_from(BenchmarkRunV2)
        .where(BenchmarkRunV2.run_uid == first["run_uid"])
    )
    assert total == 1


@pytest.mark.asyncio(loop_scope="session")
async def test_record_v2_run_rejects_mode_spec_mismatch(db_session, pg_case_token) -> None:
    case_id = f"{pg_case_token}-mismatch"
    spec = _fixed_spec(f"spec-{case_id}")  # fixed 图，但 arm 报 single
    store = BenchmarkV2Store(db_session)
    with pytest.raises(ValueError, match="agent_mode/spec preset mismatch"):
        await store.record_v2_run(
            agent_mode="single",
            case_id=case_id,
            spec=spec,
            spec_id=spec.spec_id,
            metrics={},
        )


@pytest.mark.asyncio(loop_scope="session")
async def test_list_v2_runs_filters_by_arm(db_session, pg_case_token) -> None:
    store = BenchmarkV2Store(db_session)
    single_spec = _single_spec(f"spec-{pg_case_token}-l1")
    fixed_spec = _fixed_spec(f"spec-{pg_case_token}-l2")

    single_row = await store.record_v2_run(
        agent_mode="single",
        case_id=f"{pg_case_token}-l1",
        spec=single_spec,
        spec_id=single_spec.spec_id,
        metrics={"mrr": 0.1},
    )
    fixed_row = await store.record_v2_run(
        agent_mode="fixed",
        case_id=f"{pg_case_token}-l2",
        spec=fixed_spec,
        spec_id=fixed_spec.spec_id,
        metrics={"mrr": 0.2},
    )
    await db_session.flush()

    single_rows = await store.list_v2_runs(arm="single")
    assert single_row["run_uid"] in {row["run_uid"] for row in single_rows}
    assert fixed_row["run_uid"] not in {row["run_uid"] for row in single_rows}
    assert all(row["arm"] == "single" for row in single_rows)

    # v1 别名 multi 与 fixed 等价（docs/26 §2.2）。
    fixed_rows = await store.list_v2_runs(arm="multi")
    assert fixed_row["run_uid"] in {row["run_uid"] for row in fixed_rows}
    assert all(row["arm"] == "fixed" for row in fixed_rows)

    unfiltered = await store.list_v2_runs()
    uids = {row["run_uid"] for row in unfiltered}
    assert single_row["run_uid"] in uids
    assert fixed_row["run_uid"] in uids


@pytest.mark.asyncio(loop_scope="session")
async def test_legacy_benchmark_runs_count_is_unchanged(db_session, pg_case_token) -> None:
    """I12 的可执行证据：记录 N 条 v2 前后，旧表 ``benchmark_runs`` 行数不变。

    旧表本刀零写：v2 记录只进 ``benchmark_runs_v2``；旧表没有
    ``harness_version`` 列，无法从行内自证未变，因此用只读 ``count``
    前后快照断言（``count_legacy_runs`` 是整个模块唯一触碰旧表的语句，
    且为 SELECT count(*)）。
    """
    store = BenchmarkV2Store(db_session)
    before = await store.count_legacy_runs()

    arms = ("single", "fixed", "direct")
    recorded: list[dict[str, Any]] = []
    for index, mode in enumerate(arms):
        case_id = f"{pg_case_token}-iso{index}"
        spec = build_run_spec(
            map_agent_mode(mode),
            spec_id=f"spec-{case_id}",
            run_id=f"run-{case_id}",
            goal="benchmark case",
        )
        row = await store.record_v2_run(
            agent_mode=mode,
            case_id=case_id,
            spec=spec,
            spec_id=spec.spec_id,
            metrics={"mrr": float(index) / 10, "top1": 0.0},
        )
        recorded.append(row)
    await db_session.flush()

    after = await store.count_legacy_runs()
    assert after == before  # 旧表行数不变（I12：不混算、不写入）
    assert len(recorded) == 3
    assert all(row["harness_version"] == HARNESS_VERSION_V2 for row in recorded)
    assert await store.verify_isolation() is True


@pytest.mark.asyncio(loop_scope="session")
async def test_verify_isolation_detects_non_v2_rows(db_session, pg_case_token) -> None:
    """verify_isolation 的反例：v2 表内出现非 v2 的 harness_version 即 False。"""
    token_case = f"{pg_case_token}-bad"
    store = BenchmarkV2Store(db_session)
    assert await store.verify_isolation() is True

    db_session.add(
        BenchmarkRunV2(
            run_uid=f"v2-single-{token_case}-" + "d" * 64,
            harness_version="vX",  # 人为污染行
            agent_mode="single",
            preset="single",
            spec_id=f"spec-{token_case}",
            spec_hash="d" * 64,
            case_id=token_case,
            arm="single",
        )
    )
    await db_session.flush()
    assert await store.verify_isolation() is False

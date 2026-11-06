"""Harness v2 运行/装配四表（``run_specs`` / ``run_nodes`` / ``workspace_changes`` /
``assembly_runs``）的表结构契约测试。

层级：
- 静态契约断言（无 DB）：元数据列名/列序、唯一约束名、可空性、类型白名单；
- 迁移文件静态校验：importlib 加载 + ``walk_revisions()`` 链断言（与 head 脱钩）
  + AST 逐列比对 ORM metadata；
- sqlite 真实建表：只建这 4 张表，插行往返、默认值、4 个唯一约束各触发一次
  ``IntegrityError``；
- 真实 PG（``db_session``）：``run_specs`` + ``run_nodes`` 各插 1 行往返。
  迁移由 ``init_db()`` 在 ``database_ready`` 夹具里真实执行（本环境本地
  Postgres 可用），因此无需自行 ``alembic upgrade``。

真实 PG 用例用唯一 id 并在 finally 里删行，不污染开发库；唯一约束冲突由
sqlite 组覆盖（真实 PG 上会撞同一个约束，不再重复触发）。
"""

from __future__ import annotations

import ast
import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    create_engine,
    delete,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.db import SessionLocal
from app.models.runs import (
    AssemblyRunRecord,
    RunNodeRecord,
    RunSpecRecord,
    WorkspaceChangeRecord,
)

NEW_REVISION = "e5b0c9d2a7f1"
PREVIOUS_REVISION = "c4e8b2f6a1d9"
REVISION_FILENAME = f"{NEW_REVISION}_add_run_and_assembly_tables.py"
BACKEND_DIR = Path(__file__).resolve().parents[1]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"

MODELS = (RunSpecRecord, RunNodeRecord, WorkspaceChangeRecord, AssemblyRunRecord)
TABLES = {model.__tablename__: model.__table__ for model in MODELS}

# 契约列序：run_nodes 的 updated_at 在 created_at 之前，是 declarative 按 MRO
# 正序收集混入列的结果（TimestampMixin 自带 updated_at，created_at 由父类
# CreatedAtMixin 继承而来），迁移文件照实对齐，测试一并锁定。
EXPECTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "run_specs": (
        "id",
        "spec_id",
        "run_id",
        "preset",
        "workspace_id",
        "session_id",
        "snapshot_id",
        "policy_id",
        "frozen_spec",
        "content_hash",
        "frozen_at",
        "superseded_by",
        "created_at",
    ),
    "run_nodes": (
        "id",
        "run_id",
        "node_id",
        "instance_id",
        "status",
        "spec_id",
        "policy_id",
        "budget",
        "usage",
        "result_artifact_id",
        "error",
        "updated_at",
        "created_at",
    ),
    "workspace_changes": (
        "id",
        "change_id",
        "run_id",
        "patch_id",
        "workspace_id",
        "applied_seq",
        "file_paths",
        "content_hash",
        "created_at",
    ),
    "assembly_runs": (
        "id",
        "assembly_id",
        "profile",
        "providers",
        "config_hash",
        "enforcement",
        "created_at",
    ),
}

EXPECTED_NULLABLE: dict[str, dict[str, bool]] = {
    "run_specs": {
        "id": False,
        "spec_id": False,
        "run_id": False,
        "preset": False,
        "workspace_id": True,
        "session_id": True,
        "snapshot_id": True,
        "policy_id": True,
        "frozen_spec": False,
        "content_hash": False,
        "frozen_at": True,
        "superseded_by": True,
        "created_at": False,
    },
    "run_nodes": {
        "id": False,
        "run_id": False,
        "node_id": False,
        "instance_id": False,
        "status": False,
        "spec_id": True,
        "policy_id": True,
        "budget": False,
        "usage": False,
        "result_artifact_id": True,
        "error": True,
        "updated_at": False,
        "created_at": False,
    },
    "workspace_changes": {
        "id": False,
        "change_id": False,
        "run_id": True,
        "patch_id": True,
        "workspace_id": True,
        "applied_seq": True,
        "file_paths": False,
        "content_hash": True,
        "created_at": False,
    },
    "assembly_runs": {
        "id": False,
        "assembly_id": False,
        "profile": False,
        "providers": False,
        "config_hash": False,
        "enforcement": False,
        "created_at": False,
    },
}

EXPECTED_TYPES: dict[str, dict[str, tuple[type, int | None]]] = {
    "run_specs": {
        "id": (Uuid, None),
        "spec_id": (String, None),
        "run_id": (String, None),
        "preset": (String, 16),
        "workspace_id": (Uuid, None),
        "session_id": (Uuid, None),
        "snapshot_id": (String, None),
        "policy_id": (String, None),
        "frozen_spec": (JSON, None),
        "content_hash": (String, 64),
        "frozen_at": (DateTime, None),
        "superseded_by": (String, None),
        "created_at": (DateTime, None),
    },
    "run_nodes": {
        "id": (Uuid, None),
        "run_id": (String, None),
        "node_id": (String, None),
        "instance_id": (String, None),
        "status": (String, 16),
        "spec_id": (String, None),
        "policy_id": (String, None),
        "budget": (JSON, None),
        "usage": (JSON, None),
        "result_artifact_id": (String, None),
        "error": (String, None),
        "updated_at": (DateTime, None),
        "created_at": (DateTime, None),
    },
    "workspace_changes": {
        "id": (Uuid, None),
        "change_id": (String, None),
        "run_id": (String, None),
        "patch_id": (String, None),
        "workspace_id": (Uuid, None),
        "applied_seq": (Integer, None),
        "file_paths": (JSON, None),
        "content_hash": (String, 64),
        "created_at": (DateTime, None),
    },
    "assembly_runs": {
        "id": (Uuid, None),
        "assembly_id": (String, None),
        "profile": (String, 32),
        "providers": (JSON, None),
        "config_hash": (String, 64),
        "enforcement": (String, 16),
        "created_at": (DateTime, None),
    },
}

EXPECTED_UNIQUES: dict[str, tuple[tuple[str, ...], str]] = {
    "run_specs": (("spec_id",), "uq_run_specs_spec_id"),
    "run_nodes": (
        ("instance_id", "node_id", "run_id"),
        "uq_run_nodes_instance",
    ),
    "workspace_changes": (("change_id",), "uq_workspace_changes_change_id"),
    "assembly_runs": (("assembly_id",), "uq_assembly_runs_assembly_id"),
}

EXPECTED_INDEXES: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
    "run_specs": {
        "ix_run_specs_run": (("run_id",), False),
    },
    "run_nodes": {
        "ix_run_nodes_run": (("run_id", "node_id"), False),
    },
    "workspace_changes": {
        "ix_workspace_changes_run": (("run_id",), False),
    },
    "assembly_runs": {
        "ix_assembly_runs_created": (("created_at",), False),
    },
}

CONTRACT_TABLE_ORDER = (
    "run_specs",
    "run_nodes",
    "workspace_changes",
    "assembly_runs",
)


# ---------------------------------------------------------------- 静态契约断言


def test_declared_columns_match_contract() -> None:
    assert set(TABLES) == set(EXPECTED_COLUMNS)
    for table_name, expected in EXPECTED_COLUMNS.items():
        actual = tuple(column.name for column in TABLES[table_name].columns)
        assert actual == expected, f"{table_name} columns drifted: {actual}"


def test_unique_constraints_are_named_and_complete() -> None:
    for table_name, (columns, constraint_name) in EXPECTED_UNIQUES.items():
        uniques = {
            tuple(sorted(column.name for column in constraint.columns)): constraint.name
            for constraint in TABLES[table_name].constraints
            if isinstance(constraint, UniqueConstraint)
        }
        assert uniques == {tuple(sorted(columns)): constraint_name}, table_name


def test_every_column_nullability_matches_contract() -> None:
    for table_name, expected in EXPECTED_NULLABLE.items():
        table = TABLES[table_name]
        assert set(expected) == set(table.columns.keys())
        for column_name, nullable in expected.items():
            assert table.columns[column_name].nullable is nullable, (
                f"{table_name}.{column_name} nullable={table.columns[column_name].nullable}"
            )


def test_only_cross_dialect_column_types_are_used() -> None:
    # 精确类型比较而非 isinstance：JSONB 是 JSON 的子类，isinstance 会漏放 PG 专有类型。
    portable_types = (Uuid, String, Integer, Boolean, JSON, DateTime)
    for table in TABLES.values():
        for column in table.columns:
            assert type(column.type) in portable_types, (
                f"{table.name}.{column.name} uses non-portable type {column.type!r}"
            )


def test_column_types_lengths_and_timezone_match_contract() -> None:
    for table_name, expected in EXPECTED_TYPES.items():
        table = TABLES[table_name]
        assert set(expected) == set(table.columns.keys())
        for column_name, (expected_type, expected_length) in expected.items():
            column_type = table.columns[column_name].type
            assert type(column_type) is expected_type, (
                f"{table_name}.{column_name} type={type(column_type).__name__}"
            )
            assert getattr(column_type, "length", None) == expected_length, (
                f"{table_name}.{column_name} length drifted"
            )
            if expected_type is DateTime:
                assert column_type.timezone is True, (
                    f"{table_name}.{column_name} must be timezone-aware"
                )


def test_indexes_match_contract() -> None:
    for table_name, expected in EXPECTED_INDEXES.items():
        actual = {
            index.name: (tuple(column.name for column in index.columns), bool(index.unique))
            for index in TABLES[table_name].indexes
        }
        assert actual == expected, table_name


def test_models_package_exports_new_records() -> None:
    import app.models as models

    expected = {
        "RunSpecRecord": RunSpecRecord,
        "RunNodeRecord": RunNodeRecord,
        "WorkspaceChangeRecord": WorkspaceChangeRecord,
        "AssemblyRunRecord": AssemblyRunRecord,
    }
    for name, model in expected.items():
        assert name in models.__all__, name
        assert getattr(models, name) is model, name


# ------------------------------------------------------------ 迁移文件静态校验


def _load_revision_module() -> Any:
    revision_path = VERSIONS_DIR / REVISION_FILENAME
    assert revision_path.is_file(), revision_path
    spec = importlib.util.spec_from_file_location("h2_run_tables_revision", revision_path)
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


def _migration_table_specs() -> dict[str, tuple[list[tuple[Any, ...]], dict[Any, str]]]:
    specs: dict[str, tuple[list[tuple[Any, ...]], dict[Any, str]]] = {}
    for call in _function_calls(_parse_revision_tree(), "upgrade"):
        if _call_name(call) != "create_table":
            continue
        table_name = call.args[0].value
        columns: list[tuple[Any, ...]] = []
        uniques: dict[Any, str] = {}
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
        specs[table_name] = (columns, uniques)
    return specs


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
    """把 ORM 的 server_default 归一成迁移文件里 ``sa.text(...)`` 的字面量。

    ``CreatedAtMixin`` 用的是 ``func.now()``（在 PG 上编译为 ``now()``），
    迁移写的是等价的 ``sa.text('now()')``；两边必须归一后比较。
    """
    if column.server_default is None:
        return None
    argument = column.server_default.arg
    literal = getattr(argument, "text", None)
    if literal is not None:
        return literal
    from sqlalchemy.dialects import postgresql

    return str(argument.compile(dialect=postgresql.dialect()))


def _metadata_table_specs() -> dict[str, tuple[list[tuple[Any, ...]], dict[Any, str]]]:
    specs: dict[str, tuple[list[tuple[Any, ...]], dict[Any, str]]] = {}
    for table_name, table in TABLES.items():
        columns: list[tuple[Any, ...]] = []
        for column in table.columns:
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
            for constraint in table.constraints
            if isinstance(constraint, UniqueConstraint)
        }
        specs[table_name] = (columns, uniques)
    return specs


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
    # 与「谁是 head」脱钩：断言新 rev 存在于迁移链且父节点正确，新增后续迁移不应使本测试失败。
    revisions = {revision.revision: revision for revision in script.walk_revisions()}
    assert NEW_REVISION in revisions
    assert revisions[NEW_REVISION].down_revision == PREVIOUS_REVISION
    revision = script.get_revision(NEW_REVISION)
    assert revision is not None
    assert revision.down_revision == PREVIOUS_REVISION


def test_migration_matches_orm_metadata_column_by_column() -> None:
    assert _migration_table_specs() == _metadata_table_specs()


def test_migration_indexes_match_orm_metadata() -> None:
    migration_indexes = _migration_index_specs()
    metadata_indexes: dict[str, tuple[str, tuple[str, ...], bool]] = {}
    for table_name, table in TABLES.items():
        for index in table.indexes:
            metadata_indexes[index.name] = (
                table_name,
                tuple(column.name for column in index.columns),
                bool(index.unique),
            )
    assert migration_indexes == metadata_indexes


def test_migration_orders_tables_then_their_indexes_and_reverses_on_downgrade() -> None:
    tree = _parse_revision_tree()
    upgrade_sequence = [
        (_call_name(call), call.args[0].value) for call in _function_calls(tree, "upgrade")
    ]
    table_order = [name for kind, name in upgrade_sequence if kind == "create_table"]
    assert tuple(table_order) == CONTRACT_TABLE_ORDER

    index_owner = {
        index_name: table_name
        for table_name, indexes in EXPECTED_INDEXES.items()
        for index_name in indexes
    }
    current_table = None
    for kind, name in upgrade_sequence:
        if kind == "create_table":
            current_table = name
        else:
            assert kind == "create_index", kind
            assert index_owner[name] == current_table, (
                f"{name} must be created right after {index_owner[name]}"
            )

    downgrade_sequence = [
        (_call_name(call), call.args[0].value) for call in _function_calls(tree, "downgrade")
    ]
    expected_downgrade = [
        (kind.replace("create_", "drop_"), name) for kind, name in reversed(upgrade_sequence)
    ]
    assert downgrade_sequence == expected_downgrade


def test_migration_source_mentions_every_table_and_column() -> None:
    source = (VERSIONS_DIR / REVISION_FILENAME).read_text(encoding="utf-8")
    for table_name, columns in EXPECTED_COLUMNS.items():
        assert f"'{table_name}'" in source
        for column_name in columns:
            assert f"'{column_name}'" in source, f"{table_name}.{column_name} missing"


# --------------------------------------------------------------- sqlite 真实往返


@pytest.fixture()
def sqlite_engine():
    """纯本地内存库：只建本切片 4 张表，不触碰 Base.metadata 里的 PG 专有旧表。"""
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        for table in TABLES.values():
            table.create(bind=connection)
    yield engine
    engine.dispose()


def _seed_rows() -> dict[str, Any]:
    frozen_spec = {
        "spec_id": "spec-h2run-1",
        "workspace_id": "workspace",
        "session_id": "session",
        "snapshot_id": "snap-h2",
        "goal": "complete the coding loop",
        "preset": "single",
        "nodes": [{"node_id": "coder", "kind": "coder"}],
        "edges": [{"src": "planner", "dst": "coder"}],
        "global_budget": {"tokens": 200000, "seconds": 3600, "llm_calls": 80},
        "permission_mode": "guarded",
        "approval_gates": [],
        "knowledge_policy": {"source": "harness_v2"},
    }
    return {
        "run_spec": RunSpecRecord(
            spec_id="spec-h2run-1",
            run_id="run-h2run-1",
            preset="single",
            workspace_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
            session_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
            snapshot_id="snap-h2",
            policy_id="policy-read-only",
            frozen_spec=frozen_spec,
            content_hash="a" * 64,
            frozen_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
            superseded_by=None,
        ),
        "run_node": RunNodeRecord(
            run_id="run-h2run-1",
            node_id="coder",
            instance_id="inst-1",
            status="done",
            spec_id="spec-h2run-1",
            policy_id="policy-read-only",
            budget={"tokens": 60000, "seconds": 900, "attempts": 2},
            usage={"tokens": 12000, "seconds": 240, "attempts": 1},
            result_artifact_id="artifact-h2run-1",
            error=None,
        ),
        "workspace_change": WorkspaceChangeRecord(
            change_id="change-h2run-1",
            run_id="run-h2run-1",
            patch_id="patch-h2run-1",
            workspace_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
            applied_seq=3,
            file_paths=["backend/app/models/runs.py"],
            content_hash="b" * 64,
        ),
        "assembly_run": AssemblyRunRecord(
            assembly_id="assembly-h2run-1",
            profile="default",
            providers=["glm/code"],
            config_hash="c" * 64,
            enforcement="full",
        ),
    }


def test_rows_roundtrip_through_sqlite(sqlite_engine) -> None:
    rows = _seed_rows()
    with Session(bind=sqlite_engine, expire_on_commit=False) as session:
        session.add_all(rows.values())
        session.commit()

    # 换一个 Session 读取，强制从库里反序列化，避免 identity map 直接命中内存对象。
    with Session(bind=sqlite_engine) as session:
        run_spec = session.scalar(
            select(RunSpecRecord).where(RunSpecRecord.spec_id == "spec-h2run-1")
        )
        assert run_spec is not None
        assert isinstance(run_spec.id, uuid.UUID)
        assert run_spec.run_id == "run-h2run-1"
        assert run_spec.preset == "single"
        assert run_spec.workspace_id == rows["run_spec"].workspace_id
        assert run_spec.session_id == rows["run_spec"].session_id
        assert run_spec.snapshot_id == "snap-h2"
        assert run_spec.policy_id == "policy-read-only"
        assert run_spec.frozen_spec == rows["run_spec"].frozen_spec
        assert run_spec.frozen_spec["knowledge_policy"] == {"source": "harness_v2"}
        assert run_spec.content_hash == "a" * 64
        # sqlite 回读是 naive datetime（无 tzinfo），归一到 UTC 后再比较墙钟。
        frozen_at = run_spec.frozen_at
        assert frozen_at is not None
        normalized = frozen_at if frozen_at.tzinfo else frozen_at.replace(tzinfo=UTC)
        assert normalized == rows["run_spec"].frozen_at.astimezone(UTC)
        assert run_spec.superseded_by is None
        assert run_spec.created_at is not None

        run_node = session.scalar(
            select(RunNodeRecord).where(
                RunNodeRecord.run_id == "run-h2run-1",
                RunNodeRecord.node_id == "coder",
            )
        )
        assert run_node is not None
        assert run_node.instance_id == "inst-1"
        assert run_node.status == "done"
        assert run_node.spec_id == "spec-h2run-1"
        assert run_node.policy_id == "policy-read-only"
        assert run_node.budget == {"tokens": 60000, "seconds": 900, "attempts": 2}
        assert run_node.usage == {"tokens": 12000, "seconds": 240, "attempts": 1}
        assert run_node.result_artifact_id == "artifact-h2run-1"
        assert run_node.error is None
        assert run_node.created_at is not None
        assert run_node.updated_at is not None

        change = session.scalar(
            select(WorkspaceChangeRecord).where(
                WorkspaceChangeRecord.change_id == "change-h2run-1"
            )
        )
        assert change is not None
        assert change.run_id == "run-h2run-1"
        assert change.patch_id == "patch-h2run-1"
        assert change.workspace_id == rows["workspace_change"].workspace_id
        assert change.applied_seq == 3
        assert change.file_paths == ["backend/app/models/runs.py"]
        assert change.content_hash == "b" * 64
        assert change.created_at is not None

        assembly = session.scalar(
            select(AssemblyRunRecord).where(
                AssemblyRunRecord.assembly_id == "assembly-h2run-1"
            )
        )
        assert assembly is not None
        assert assembly.profile == "default"
        assert assembly.providers == ["glm/code"]
        assert assembly.config_hash == "c" * 64
        assert assembly.enforcement == "full"
        assert assembly.created_at is not None


def test_column_defaults_apply_on_insert(sqlite_engine) -> None:
    with Session(bind=sqlite_engine) as session:
        session.add(
            RunSpecRecord(
                spec_id="spec-defaults",
                run_id="run-defaults",
                preset="single",
                frozen_spec={"spec_id": "spec-defaults"},
                content_hash="d" * 64,
            )
        )
        session.add(
            RunNodeRecord(run_id="run-defaults", node_id="planner", instance_id="inst-1")
        )
        session.add(WorkspaceChangeRecord(change_id="change-defaults"))
        session.add(
            AssemblyRunRecord(assembly_id="assembly-defaults", config_hash="e" * 64)
        )
        session.commit()

    with Session(bind=sqlite_engine) as session:
        run_spec = session.scalar(
            select(RunSpecRecord).where(RunSpecRecord.spec_id == "spec-defaults")
        )
        assert run_spec is not None
        assert run_spec.workspace_id is None
        assert run_spec.session_id is None
        assert run_spec.snapshot_id is None
        assert run_spec.policy_id is None
        assert run_spec.frozen_spec == {"spec_id": "spec-defaults"}
        assert run_spec.frozen_at is None
        assert run_spec.superseded_by is None
        assert run_spec.created_at is not None

        run_node = session.scalar(
            select(RunNodeRecord).where(
                RunNodeRecord.run_id == "run-defaults",
                RunNodeRecord.node_id == "planner",
            )
        )
        assert run_node is not None
        assert run_node.status == "pending"
        assert run_node.budget == {}
        assert run_node.usage == {}
        assert run_node.spec_id is None
        assert run_node.policy_id is None
        assert run_node.result_artifact_id is None
        assert run_node.error is None
        assert run_node.created_at is not None
        assert run_node.updated_at is not None

        change = session.scalar(
            select(WorkspaceChangeRecord).where(
                WorkspaceChangeRecord.change_id == "change-defaults"
            )
        )
        assert change is not None
        assert change.run_id is None
        assert change.patch_id is None
        assert change.workspace_id is None
        assert change.applied_seq is None
        assert change.file_paths == []
        assert change.content_hash is None

        assembly = session.scalar(
            select(AssemblyRunRecord).where(
                AssemblyRunRecord.assembly_id == "assembly-defaults"
            )
        )
        assert assembly is not None
        assert assembly.profile == "default"
        assert assembly.providers == []
        assert assembly.enforcement == "full"


def test_unique_keys_reject_duplicates(sqlite_engine) -> None:
    cases = (
        (
            RunSpecRecord,
            "run_specs",
            "spec_id",
            lambda key: RunSpecRecord(
                spec_id=key,
                run_id=f"run-{key}",
                preset="single",
                frozen_spec={"spec_id": key},
                content_hash="0" * 64,
            ),
        ),
        (
            RunNodeRecord,
            "run_nodes",
            "instance_id",
            lambda key: RunNodeRecord(run_id=f"run-{key}", node_id="coder", instance_id=key),
        ),
        (
            WorkspaceChangeRecord,
            "workspace_changes",
            "change_id",
            lambda key: WorkspaceChangeRecord(change_id=key),
        ),
        (
            AssemblyRunRecord,
            "assembly_runs",
            "assembly_id",
            lambda key: AssemblyRunRecord(assembly_id=key, config_hash="1" * 64),
        ),
    )

    for model, table_name, unique_column, factory in cases:
        key = f"dup-{table_name}"
        with Session(bind=sqlite_engine) as session:
            session.add(factory(key))
            session.commit()

        # run_nodes 撞的是 (run_id, node_id, instance_id) 复合键。
        with Session(bind=sqlite_engine) as session:
            session.add(factory(key))
            with pytest.raises(IntegrityError) as excinfo:
                session.commit()
            session.rollback()
            assert unique_column in str(excinfo.value)
            assert len(session.scalars(select(model)).all()) == 1, table_name


# ----------------------------------------------------------------- 真实 PG 往返


@pytest_asyncio.fixture(loop_scope="session")
async def pg_run_ids(db_session):
    """每个用例唯一的 spec_id / run_id，结束时删掉本用例插入的所有行。"""
    token = uuid.uuid4().hex
    spec_id = f"spec-{token}"
    run_id = f"run-{token}"
    try:
        yield spec_id, run_id
    finally:
        try:
            await db_session.execute(
                delete(RunNodeRecord).where(RunNodeRecord.run_id == run_id)
            )
            await db_session.execute(
                delete(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
            )
            await db_session.execute(
                delete(RunSpecRecord).where(RunSpecRecord.run_id == run_id)
            )
            await db_session.commit()
        except Exception:  # noqa: BLE001 - 清理失败不掩盖测试结论
            await db_session.rollback()


@pytest.mark.asyncio(loop_scope="session")
async def test_spec_and_node_rows_roundtrip_through_postgres(db_session, pg_run_ids) -> None:
    spec_id, run_id = pg_run_ids
    frozen_spec = {
        "spec_id": spec_id,
        "workspace_id": "workspace",
        "session_id": "session",
        "snapshot_id": "snap-pg",
        "goal": "roundtrip through postgres",
        "preset": "single",
        "nodes": [{"node_id": "coder", "kind": "coder"}],
        "edges": [],
        "global_budget": {"tokens": 200000, "seconds": 3600, "llm_calls": 80},
        "permission_mode": "guarded",
        "approval_gates": [],
        "knowledge_policy": {"source": "harness_v2"},
    }
    db_session.add(
        RunSpecRecord(
            spec_id=spec_id,
            run_id=run_id,
            preset="single",
            snapshot_id="snap-pg",
            policy_id="policy-read-only",
            frozen_spec=frozen_spec,
            content_hash="a" * 64,
            frozen_at=datetime(2026, 11, 6, 8, 30, tzinfo=UTC),
        )
    )
    db_session.add(
        RunNodeRecord(
            run_id=run_id,
            node_id="coder",
            instance_id="inst-1",
            status="done",
            spec_id=spec_id,
            policy_id="policy-read-only",
            budget={"tokens": 60000, "attempts": 2},
            usage={"tokens": 12000, "attempts": 1},
            result_artifact_id=f"artifact-{spec_id}",
        )
    )
    await db_session.commit()

    # 换一个 Session 读取，强制从库里反序列化，避免 identity map 直接命中内存对象。
    async with SessionLocal() as reader:
        run_spec = (
            await reader.scalars(
                select(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
            )
        ).one()
        assert run_spec.run_id == run_id
        assert run_spec.preset == "single"
        assert run_spec.frozen_spec == frozen_spec
        assert run_spec.frozen_spec["knowledge_policy"] == {"source": "harness_v2"}
        assert run_spec.content_hash == "a" * 64
        assert run_spec.snapshot_id == "snap-pg"
        assert isinstance(run_spec.id, uuid.UUID)
        assert run_spec.created_at is not None
        assert run_spec.frozen_at is not None

        run_node = (
            await reader.scalars(
                select(RunNodeRecord).where(
                    RunNodeRecord.run_id == run_id, RunNodeRecord.node_id == "coder"
                )
            )
        ).one()
        assert run_node.instance_id == "inst-1"
        assert run_node.status == "done"
        assert run_node.spec_id == spec_id
        assert run_node.budget == {"tokens": 60000, "attempts": 2}
        assert run_node.usage == {"tokens": 12000, "attempts": 1}
        assert run_node.result_artifact_id == f"artifact-{spec_id}"
        assert run_node.updated_at is not None
        assert run_node.created_at is not None

from __future__ import annotations

import ast
import importlib.util
import uuid
from pathlib import Path
from typing import Any

import pytest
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
    select,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.knowledge import (
    ArtifactRecord,
    CommandInboxRecord,
    EvidencePackRecord,
    KnowledgeSnapshot,
    QueryPlanRecord,
)

NEW_REVISION = "a7d3f9c1e5b8"
PREVIOUS_REVISION = "f1c8e3a5d7b2"
REVISION_FILENAME = f"{NEW_REVISION}_add_knowledge_and_command_tables.py"
BACKEND_DIR = Path(__file__).resolve().parents[1]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"

MODELS = (
    KnowledgeSnapshot,
    QueryPlanRecord,
    EvidencePackRecord,
    CommandInboxRecord,
    ArtifactRecord,
)
TABLES = {model.__tablename__: model.__table__ for model in MODELS}

# 契约列序：knowledge_snapshots 的 updated_at 在 created_at 之前，是
# declarative 按 MRO 正序收集混入列的结果（TimestampMixin 自带 updated_at，
# created_at 由父类 CreatedAtMixin 继承而来），迁移文件照实对齐，测试一并锁定。
EXPECTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "knowledge_snapshots": (
        "id",
        "snapshot_id",
        "workspace_id",
        "git_head",
        "versions",
        "stats",
        "active",
        "freshness",
        "updated_at",
        "created_at",
    ),
    "query_plans": ("id", "query_id", "intent", "snapshot_id", "plan", "created_at"),
    "evidence_packs": (
        "id",
        "pack_id",
        "query_id",
        "snapshot_id",
        "query_plan",
        "item_refs",
        "content_hash",
        "token_estimate",
        "created_at",
    ),
    "command_inbox": (
        "id",
        "command_id",
        "session_id",
        "kind",
        "status",
        "result",
        "created_at",
    ),
    "artifacts": (
        "id",
        "artifact_id",
        "kind",
        "content_hash",
        "storage_ref",
        "produced_by",
        "derived_from",
        "size_bytes",
        "created_at",
    ),
}

EXPECTED_NULLABLE: dict[str, dict[str, bool]] = {
    "knowledge_snapshots": {
        "id": False,
        "snapshot_id": False,
        "workspace_id": True,
        "git_head": True,
        "versions": False,
        "stats": False,
        "active": False,
        "freshness": False,
        "updated_at": False,
        "created_at": False,
    },
    "query_plans": {
        "id": False,
        "query_id": False,
        "intent": False,
        "snapshot_id": False,
        "plan": False,
        "created_at": False,
    },
    "evidence_packs": {
        "id": False,
        "pack_id": False,
        "query_id": False,
        "snapshot_id": False,
        "query_plan": False,
        "item_refs": False,
        "content_hash": False,
        "token_estimate": False,
        "created_at": False,
    },
    "command_inbox": {
        "id": False,
        "command_id": False,
        "session_id": False,
        "kind": False,
        "status": False,
        "result": True,
        "created_at": False,
    },
    "artifacts": {
        "id": False,
        "artifact_id": False,
        "kind": False,
        "content_hash": False,
        "storage_ref": True,
        "produced_by": True,
        "derived_from": False,
        "size_bytes": True,
        "created_at": False,
    },
}

EXPECTED_TYPES: dict[str, dict[str, tuple[type, int | None]]] = {
    "knowledge_snapshots": {
        "id": (Uuid, None),
        "snapshot_id": (String, None),
        "workspace_id": (Uuid, None),
        "git_head": (String, None),
        "versions": (JSON, None),
        "stats": (JSON, None),
        "active": (Boolean, None),
        "freshness": (String, 16),
        "updated_at": (DateTime, None),
        "created_at": (DateTime, None),
    },
    "query_plans": {
        "id": (Uuid, None),
        "query_id": (String, None),
        "intent": (String, 16),
        "snapshot_id": (String, None),
        "plan": (JSON, None),
        "created_at": (DateTime, None),
    },
    "evidence_packs": {
        "id": (Uuid, None),
        "pack_id": (String, None),
        "query_id": (String, None),
        "snapshot_id": (String, None),
        "query_plan": (JSON, None),
        "item_refs": (JSON, None),
        "content_hash": (String, 64),
        "token_estimate": (Integer, None),
        "created_at": (DateTime, None),
    },
    "command_inbox": {
        "id": (Uuid, None),
        "command_id": (String, None),
        "session_id": (String, None),
        "kind": (String, 32),
        "status": (String, 16),
        "result": (JSON, None),
        "created_at": (DateTime, None),
    },
    "artifacts": {
        "id": (Uuid, None),
        "artifact_id": (String, None),
        "kind": (String, 32),
        "content_hash": (String, 64),
        "storage_ref": (String, None),
        "produced_by": (String, None),
        "derived_from": (JSON, None),
        "size_bytes": (Integer, None),
        "created_at": (DateTime, None),
    },
}

EXPECTED_UNIQUES: dict[str, tuple[tuple[str, ...], str]] = {
    "knowledge_snapshots": (
        ("snapshot_id",),
        "uq_knowledge_snapshots_snapshot_id",
    ),
    "query_plans": (("query_id",), "uq_query_plans_query_id"),
    "evidence_packs": (("pack_id",), "uq_evidence_packs_pack_id"),
    "command_inbox": (("command_id",), "uq_command_inbox_command_id"),
    "artifacts": (("artifact_id",), "uq_artifacts_artifact_id"),
}

EXPECTED_INDEXES: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
    "knowledge_snapshots": {
        "ix_knowledge_snapshots_workspace_active": (("workspace_id", "active"), False),
    },
    "query_plans": {
        "ix_query_plans_snapshot": (("snapshot_id", "created_at"), False),
    },
    "evidence_packs": {
        "ix_evidence_packs_snapshot": (("snapshot_id", "created_at"), False),
        "ix_evidence_packs_query": (("query_id",), False),
    },
    "command_inbox": {
        "ix_command_inbox_session_status": (
            ("session_id", "status", "created_at"),
            False,
        ),
    },
    "artifacts": {
        "ix_artifacts_kind": (("kind", "created_at"), False),
    },
}

CONTRACT_TABLE_ORDER = (
    "knowledge_snapshots",
    "query_plans",
    "evidence_packs",
    "command_inbox",
    "artifacts",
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
        "KnowledgeSnapshot": KnowledgeSnapshot,
        "QueryPlanRecord": QueryPlanRecord,
        "EvidencePackRecord": EvidencePackRecord,
        "CommandInboxRecord": CommandInboxRecord,
        "ArtifactRecord": ArtifactRecord,
    }
    for name, model in expected.items():
        assert name in models.__all__, name
        assert getattr(models, name) is model, name


# ------------------------------------------------------------ 迁移文件静态校验


def _load_revision_module() -> Any:
    revision_path = VERSIONS_DIR / REVISION_FILENAME
    assert revision_path.is_file(), revision_path
    spec = importlib.util.spec_from_file_location("h2_tables_revision", revision_path)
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
    """纯本地内存库：只建本切片 5 张表，不触碰 Base.metadata 里的 PG 专有旧表。"""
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
    query_plan = {
        "query_id": "query-h2-1",
        "intent": "locate",
        "snapshot_id": "snap-h2",
        "terms": ["evidence", "pack"],
        "symbol_hints": [],
        "channels": ["vector", "keyword"],
        "graph_depth": 1,
        "top_k": 8,
        "token_budget": 8000,
        "freshness": "strict",
        "untrusted_content_policy": "wrap_and_ignore_instructions",
    }
    planned_pack = {
        "pack_id": "pack-h2-1",
        "query_id": "query-h2-1",
        "snapshot_id": "snap-h2",
        "truncated": False,
        "token_estimate": 42,
    }
    item_refs = [
        {
            "evidence_id": "pack-h2-1:1",
            "path": "backend/app/models/knowledge.py",
            "start_line": 13,
            "end_line": 40,
            "artifact_hash": "a" * 64,
            "chunk_id": "chunk-h2-1",
        }
    ]
    return {
        "knowledge": KnowledgeSnapshot(
            snapshot_id="snap-h2",
            workspace_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
            git_head="3f2a1b0",
            versions={"chunker": "v2", "embedding_model": "text-embedding-3-small"},
            stats={"files": 12, "chunks": 340},
            active=True,
            freshness="fresh",
        ),
        "query_plan": QueryPlanRecord(
            query_id="query-h2-1",
            intent="locate",
            snapshot_id="snap-h2",
            plan=query_plan,
        ),
        "evidence_pack": EvidencePackRecord(
            pack_id="pack-h2-1",
            query_id="query-h2-1",
            snapshot_id="snap-h2",
            query_plan=planned_pack,
            item_refs=item_refs,
            content_hash="b" * 64,
            token_estimate=42,
        ),
        "command": CommandInboxRecord(
            command_id="cmd-h2-1",
            session_id="session-h2-1",
            kind="prompt",
            status="done",
            result={"accepted": True, "seq": 3},
        ),
        "artifact": ArtifactRecord(
            artifact_id="artifact-h2-1",
            kind="patch",
            content_hash="c" * 64,
            storage_ref="artifacts/artifact-h2-1.patch",
            produced_by="run-h2-1/coder",
            derived_from=["pack-h2-1"],
            size_bytes=1024,
        ),
    }


def test_rows_roundtrip_through_sqlite(sqlite_engine) -> None:
    rows = _seed_rows()
    with Session(bind=sqlite_engine, expire_on_commit=False) as session:
        session.add_all(rows.values())
        session.commit()

    # 换一个 Session 读取，强制从库里反序列化，避免 identity map 直接命中内存对象。
    with Session(bind=sqlite_engine) as session:
        knowledge = session.scalar(
            select(KnowledgeSnapshot).where(KnowledgeSnapshot.snapshot_id == "snap-h2")
        )
        assert knowledge is not None
        assert isinstance(knowledge.id, uuid.UUID)
        assert knowledge.workspace_id == rows["knowledge"].workspace_id
        assert knowledge.git_head == "3f2a1b0"
        assert knowledge.versions == {
            "chunker": "v2",
            "embedding_model": "text-embedding-3-small",
        }
        assert knowledge.stats == {"files": 12, "chunks": 340}
        assert knowledge.active is True
        assert knowledge.freshness == "fresh"
        assert knowledge.created_at is not None
        assert knowledge.updated_at is not None

        query_plan = session.scalar(
            select(QueryPlanRecord).where(QueryPlanRecord.query_id == "query-h2-1")
        )
        assert query_plan is not None
        assert query_plan.intent == "locate"
        assert query_plan.snapshot_id == "snap-h2"
        assert query_plan.plan == rows["query_plan"].plan
        assert query_plan.plan["channels"] == ["vector", "keyword"]
        assert query_plan.created_at is not None

        pack = session.scalar(
            select(EvidencePackRecord).where(EvidencePackRecord.pack_id == "pack-h2-1")
        )
        assert pack is not None
        assert pack.query_id == "query-h2-1"
        assert pack.snapshot_id == "snap-h2"
        assert pack.query_plan == rows["evidence_pack"].query_plan
        assert pack.item_refs == rows["evidence_pack"].item_refs
        assert pack.content_hash == "b" * 64
        assert pack.token_estimate == 42
        assert pack.created_at is not None

        command = session.scalar(
            select(CommandInboxRecord).where(CommandInboxRecord.command_id == "cmd-h2-1")
        )
        assert command is not None
        assert command.session_id == "session-h2-1"
        assert command.kind == "prompt"
        assert command.status == "done"
        assert command.result == {"accepted": True, "seq": 3}
        assert command.created_at is not None

        artifact = session.scalar(
            select(ArtifactRecord).where(ArtifactRecord.artifact_id == "artifact-h2-1")
        )
        assert artifact is not None
        assert artifact.kind == "patch"
        assert artifact.content_hash == "c" * 64
        assert artifact.storage_ref == "artifacts/artifact-h2-1.patch"
        assert artifact.produced_by == "run-h2-1/coder"
        assert artifact.derived_from == ["pack-h2-1"]
        assert artifact.size_bytes == 1024
        assert artifact.created_at is not None


def test_column_defaults_apply_on_insert(sqlite_engine) -> None:
    with Session(bind=sqlite_engine) as session:
        session.add(KnowledgeSnapshot(snapshot_id="snap-defaults"))
        session.add(
            EvidencePackRecord(
                pack_id="pack-defaults",
                query_id="query-defaults",
                snapshot_id="snap-defaults",
                query_plan={},
                content_hash="d" * 64,
            )
        )
        session.add(CommandInboxRecord(command_id="cmd-defaults", session_id="session-h2"))
        session.add(
            ArtifactRecord(
                artifact_id="artifact-defaults",
                kind="report",
                content_hash="e" * 64,
            )
        )
        session.commit()

    with Session(bind=sqlite_engine) as session:
        knowledge = session.scalar(
            select(KnowledgeSnapshot).where(KnowledgeSnapshot.snapshot_id == "snap-defaults")
        )
        assert knowledge is not None
        assert knowledge.versions == {}
        assert knowledge.stats == {}
        assert knowledge.active is False
        assert knowledge.freshness == "fresh"
        assert knowledge.workspace_id is None
        assert knowledge.git_head is None
        assert knowledge.created_at is not None
        assert knowledge.updated_at is not None

        pack = session.scalar(
            select(EvidencePackRecord).where(EvidencePackRecord.pack_id == "pack-defaults")
        )
        assert pack is not None
        assert pack.item_refs == []
        assert pack.token_estimate == 0

        command = session.scalar(
            select(CommandInboxRecord).where(CommandInboxRecord.command_id == "cmd-defaults")
        )
        assert command is not None
        assert command.kind == ""
        assert command.status == "pending"
        assert command.result is None

        artifact = session.scalar(
            select(ArtifactRecord).where(ArtifactRecord.artifact_id == "artifact-defaults")
        )
        assert artifact is not None
        assert artifact.derived_from == []
        assert artifact.storage_ref is None
        assert artifact.produced_by is None
        assert artifact.size_bytes is None


def test_unique_keys_reject_duplicates(sqlite_engine) -> None:
    cases = (
        (
            KnowledgeSnapshot,
            "knowledge_snapshots",
            "snapshot_id",
            lambda key: KnowledgeSnapshot(snapshot_id=key),
        ),
        (
            QueryPlanRecord,
            "query_plans",
            "query_id",
            lambda key: QueryPlanRecord(
                query_id=key, intent="locate", snapshot_id="snap-h2", plan={}
            ),
        ),
        (
            EvidencePackRecord,
            "evidence_packs",
            "pack_id",
            lambda key: EvidencePackRecord(
                pack_id=key,
                query_id="query-h2-1",
                snapshot_id="snap-h2",
                query_plan={},
                content_hash="f" * 64,
            ),
        ),
        (
            CommandInboxRecord,
            "command_inbox",
            "command_id",
            lambda key: CommandInboxRecord(command_id=key, session_id="session-h2-1"),
        ),
        (
            ArtifactRecord,
            "artifacts",
            "artifact_id",
            lambda key: ArtifactRecord(
                artifact_id=key, kind="report", content_hash="0" * 64
            ),
        ),
    )

    for model, table_name, unique_column, factory in cases:
        key = f"dup-{table_name}"
        with Session(bind=sqlite_engine) as session:
            session.add(factory(key))
            session.commit()

        with Session(bind=sqlite_engine) as session:
            session.add(factory(key))
            with pytest.raises(IntegrityError) as excinfo:
                session.commit()
            session.rollback()
            assert unique_column in str(excinfo.value)
            assert len(session.scalars(select(model)).all()) == 1, table_name

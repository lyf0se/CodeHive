from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path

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
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.harness.contracts import LedgerEvent
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

NEW_REVISION = "f1c8e3a5d7b2"
PREVIOUS_REVISION = "34d0bccf9585"
BACKEND_DIR = Path(__file__).resolve().parents[1]
VERSIONS_DIR = BACKEND_DIR / "alembic" / "versions"
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)

# H0 契约的全部字段；若契约加字段，本断言会先失败，提示补齐往返校验。
H0_FIELDS = (
    "event_id",
    "stream_id",
    "stream_kind",
    "seq",
    "type",
    "actor",
    "workspace_id",
    "snapshot_id",
    "policy_id",
    "model_visible",
    "payload",
    "causation_id",
    "correlation_id",
    "created_at",
)


@pytest.fixture()
def sqlite_engine():
    """纯本地内存库：只建本切片两张表，不触碰 Base.metadata 里的 PG 专有旧表。"""
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        LedgerEventRecord.__table__.create(bind=connection)
        ProjectionSnapshotRecord.__table__.create(bind=connection)
    yield engine
    engine.dispose()


def make_event_record(
    seq: int, *, event_id: str, stream_id: str = "session-h2"
) -> LedgerEventRecord:
    return LedgerEventRecord(
        event_id=event_id,
        stream_id=stream_id,
        stream_kind="session",
        seq=seq,
        type="user/message",
        actor="user",
        workspace_id="workspace-h2",
        model_visible=True,
        payload={"text": f"message {seq}"},
        created_at=NOW.replace(tzinfo=None),
        schema_version=1,
    )


def test_tables_declare_expected_columns_constraints_and_indexes() -> None:
    events = LedgerEventRecord.__table__
    snapshots = ProjectionSnapshotRecord.__table__

    assert {column.name for column in events.columns} == {
        "id",
        "event_id",
        "stream_id",
        "stream_kind",
        "seq",
        "type",
        "actor",
        "workspace_id",
        "snapshot_id",
        "policy_id",
        "causation_id",
        "correlation_id",
        "model_visible",
        "payload",
        "created_at",
        "schema_version",
    }
    assert {column.name for column in snapshots.columns} == {
        "id",
        "stream_id",
        "target",
        "last_seq",
        "schema_version",
        "snapshot",
        "created_at",
        "updated_at",
    }

    event_uniques = {
        tuple(sorted(column.name for column in constraint.columns)): constraint.name
        for constraint in events.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert event_uniques[("seq", "stream_id")] == "uq_ledger_events_stream_seq"
    assert event_uniques[("event_id",)] == "uq_ledger_events_event_id"
    snapshot_uniques = {
        tuple(sorted(column.name for column in constraint.columns)): constraint.name
        for constraint in snapshots.constraints
        if isinstance(constraint, UniqueConstraint)
    }
    assert (
        snapshot_uniques[("stream_id", "target")]
        == "uq_projection_snapshots_stream_target"
    )

    # 两表只能使用跨方言通用类型，禁止 JSONB / VECTOR / ARRAY。
    # 用精确类型比较而非 isinstance：JSONB 是 JSON 的子类，isinstance 会漏放 PG 专有类型。
    portable_types = (Uuid, String, Integer, Boolean, JSON, DateTime)
    for column in (*events.columns, *snapshots.columns):
        assert type(column.type) in portable_types, (
            f"{column.name} uses non-portable type {column.type!r}"
        )


def test_h0_ledger_event_roundtrips_through_orm_record(sqlite_engine) -> None:
    assert set(H0_FIELDS) == set(LedgerEvent.model_fields)
    event = LedgerEvent.model_validate(
        {
            "event_id": "evt-h2-001",
            "stream_id": "session-h2",
            "stream_kind": "session",
            "seq": 7,
            "type": "user/message",
            "actor": "user",
            "workspace_id": "workspace-h2",
            "snapshot_id": "snapshot-h2",
            "policy_id": "policy-read-only",
            "model_visible": True,
            "payload": {
                "text": "hello",
                "meta": {"tags": ["a", "b"], "n": 3, "ok": True},
                "items": [1, 2, {"k": "v"}],
            },
            "causation_id": "cmd-001",
            "correlation_id": "corr-001",
            "created_at": NOW.isoformat(),
        }
    )
    dumped = event.model_dump(mode="json")
    record = LedgerEventRecord(
        **{field: dumped[field] for field in H0_FIELDS if field != "created_at"}
    )
    record.created_at = datetime.fromisoformat(dumped["created_at"])

    with Session(bind=sqlite_engine) as session:
        session.add(record)
        session.commit()
        row = session.scalar(
            select(LedgerEventRecord).where(
                LedgerEventRecord.event_id == dumped["event_id"]
            )
        )

    assert row is not None
    assert isinstance(row.id, uuid.UUID)
    assert row.schema_version == 1
    for field in H0_FIELDS:
        if field == "created_at":
            continue
        assert getattr(row, field) == dumped[field], field
    # sqlite 的 DATETIME 不保留 tzinfo；补回 UTC 后与契约时间一致。
    assert row.created_at.replace(tzinfo=UTC) == datetime.fromisoformat(
        dumped["created_at"]
    )

    rebuilt = LedgerEvent.model_validate(
        {
            **{
                field: getattr(row, field)
                for field in H0_FIELDS
                if field != "created_at"
            },
            "created_at": row.created_at.replace(tzinfo=UTC),
        }
    )
    assert rebuilt == event


def test_duplicate_stream_seq_is_rejected(sqlite_engine) -> None:
    with Session(bind=sqlite_engine) as session:
        session.add(make_event_record(1, event_id="evt-a"))
        session.commit()
        session.add(make_event_record(1, event_id="evt-b"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        rows = session.scalars(select(LedgerEventRecord)).all()
        assert [row.seq for row in rows] == [1]

        # uq_ledger_events_event_id：event_id 全局唯一，seq 不同也拒绝重复。
        session.add(make_event_record(2, event_id="evt-a"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        rows = session.scalars(select(LedgerEventRecord)).all()
        assert len(rows) == 1


def test_projection_snapshot_unique_and_json_roundtrip(sqlite_engine) -> None:
    snapshot = {
        "messages": [{"event_id": "evt-1", "payload": {"text": "hi"}}],
        "last_seq": 3,
        "model_visible_events": 2,
        "nested": {"flags": [True, False, None], "score": 0.5},
    }
    stamp = NOW.replace(tzinfo=None)
    with Session(bind=sqlite_engine) as session:
        session.add(
            ProjectionSnapshotRecord(
                stream_id="session-h2",
                target="chat",
                last_seq=3,
                schema_version=1,
                snapshot=snapshot,
                created_at=stamp,
                updated_at=stamp,
            )
        )
        session.commit()
        row = session.scalar(
            select(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.target == "chat"
            )
        )
        assert row is not None
        assert row.snapshot == snapshot
        assert row.last_seq == 3
        assert row.schema_version == 1
        assert row.created_at is not None
        assert row.updated_at is not None

        session.add(
            ProjectionSnapshotRecord(
                stream_id="session-h2",
                target="chat",
                last_seq=4,
                schema_version=1,
                snapshot={"messages": []},
                created_at=stamp,
                updated_at=stamp,
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()
        rows = session.scalars(select(ProjectionSnapshotRecord)).all()
        assert len(rows) == 1


def test_alembic_revision_chain_and_callables() -> None:
    revision_path = VERSIONS_DIR / f"{NEW_REVISION}_add_ledger_persistence.py"
    assert revision_path.is_file()

    spec = importlib.util.spec_from_file_location("h2_ledger_revision", revision_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == NEW_REVISION
    assert isinstance(module.revision, str) and module.revision
    assert module.down_revision == PREVIOUS_REVISION
    assert callable(module.upgrade)
    assert callable(module.downgrade)

    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    script = ScriptDirectory.from_config(config)
    # 与「谁是 head」脱钩：断言新 rev 存在于迁移链且父节点正确，新增后续迁移不应使本测试失败。
    revisions = {revision.revision: revision for revision in script.walk_revisions()}
    assert NEW_REVISION in revisions
    assert revisions[NEW_REVISION].down_revision == PREVIOUS_REVISION
    head = script.get_revision(NEW_REVISION)
    assert head is not None
    assert head.down_revision == PREVIOUS_REVISION

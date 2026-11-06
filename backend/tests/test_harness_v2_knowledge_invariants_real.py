"""H1 知识库不变量 K1–K7 的「真实组件级」补测。

与 ``test_harness_v2_knowledge_invariants.py``（纯函数 / 纯内存策略级，26 用例）
互补：本文件把 K1 / K3 / K4 / K7 接到真实组件，K2 / K5 / K6 至少各一条使用真实
对象（``build_evidence_pack`` 真构造、真实文件 sha256、真实 ``tmp_path`` 判定），
不再用 ``model_construct`` 绕过契约校验。

- K1 真实：真实 ``knowledge_snapshots`` 表插入 active / 非 active 两行，按 DB 行
  驱动 ``SnapshotRegistry``，断言 strict 拒绝跨代（``SnapshotRegistry`` 本身是纯内存
  状态机，没有 DB loader；因此「从 DB 装载」= 从真实 DB 读出 active 行再注入）。
- K3 真实：真实 ``kb.citations.verify_references``（真实 ``RepoFile`` 行）与
  ``verify_answer_refs`` 对同一 answer 断言 unverified 可见性一致。
- K4 真实：真实 ``index_service.run_index_job``（root 缺失触发失败分支）后，
  ``Workspace.active_index_job_id`` 不被切换、旧快照文件仍可用。
- K7 真实：``build_evidence_ledger_entry`` 的事件经真实 ``LedgerStore.append`` 写入
  ``ledger_events``，``window`` 读回后逐字段相等。

真实 DB 用例沿用 ``test_harness_v2_ledger_repository.py`` 的 session loop 约定
（``loop_scope="session"``），结束时清理自己写入的行，不污染开发库。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from app.harness.knowledge import build_evidence_pack, build_query_plan
from app.harness.knowledge_invariants import (
    PATCH_OVERLAY_TARGET,
    SnapshotRegistry,
    SourceFingerprint,
    build_evidence_ledger_entry,
    detect_source_drift,
    ensure_test_target,
    guard_evidence_pack,
    validate_model_ready,
    validate_test_target,
    verify_answer,
)
from app.harness.ledger_store import LedgerStore
from app.kb.citations import verify_references
from app.models.enums import IndexStatus
from app.models.index import IndexJob, RepoFile
from app.models.knowledge import KnowledgeSnapshot
from app.models.ledger import LedgerEventRecord
from app.models.workspace import Workspace
from app.services.index_service import run_index_job

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SNAPSHOT = "snapshot-1"
WORKSPACE = "ws-1"


# ---------------------------------------------------------------------------
# 共享夹具 / 构造器
# ---------------------------------------------------------------------------


def make_hit(
    path: str = "backend/auth/service.py",
    start_line: int = 12,
    end_line: int = 40,
    *,
    content: str = "def login(): ...",
    artifact_hash: str = "sha256:file",
    sources: list[str] | None = None,
    score: float = 0.9,
) -> SimpleNamespace:
    """与既有无害夹具一致的检索 hit。"""
    return SimpleNamespace(
        chunk_id=f"chunk-{path}:{start_line}",
        path=path,
        start_line=start_line,
        end_line=end_line,
        content_hash=artifact_hash,
        score=score,
        sources=sources or ["vector"],
        content=content,
    )


def build_plan(
    query_id: str = "query-1",
    snapshot_id: str = SNAPSHOT,
    freshness: str = "strict",
):
    return build_query_plan(
        query_id, "locate", snapshot_id, "find login bug", freshness=freshness
    )


def build_pack(query_id: str = "query-1", snapshot_id: str = SNAPSHOT):
    return build_evidence_pack(
        "pack-1", query_id, snapshot_id, [make_hit()], created_at=NOW
    )


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _create_workspace(db_session, root_path: str) -> Workspace:
    workspace = Workspace(name=f"kreal-{uuid.uuid4().hex[:8]}", root_path=root_path)
    db_session.add(workspace)
    await db_session.commit()
    await db_session.refresh(workspace)
    return workspace


async def _create_job(db_session, workspace: Workspace, status: str) -> IndexJob:
    job = IndexJob(workspace_id=workspace.id, status=status, stats={})
    db_session.add(job)
    await db_session.commit()
    await db_session.refresh(job)
    return job


@pytest_asyncio.fixture(loop_scope="session")
async def db_cleanup(db_session):
    """记录并清理本文件写入的 workspace / knowledge_snapshots 行。"""
    state = SimpleNamespace(workspaces=[], snapshots=[])
    try:
        yield state
    finally:
        await db_session.rollback()
        if state.snapshots:
            await db_session.execute(
                delete(KnowledgeSnapshot).where(
                    KnowledgeSnapshot.snapshot_id.in_(state.snapshots)
                )
            )
        for workspace_id in state.workspaces:
            await db_session.execute(delete(Workspace).where(Workspace.id == workspace_id))
        await db_session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def ledger_stream(db_session):
    """每个用例唯一 stream_id，结束时删除该 stream 的事件。"""
    value = f"stream-kreal-{uuid.uuid4().hex}"
    try:
        yield value
    finally:
        await db_session.rollback()
        await db_session.execute(
            delete(LedgerEventRecord).where(LedgerEventRecord.stream_id == value)
        )
        await db_session.commit()


# ---------------------------------------------------------------------------
# K1 真实：真实 knowledge_snapshots 表行驱动 SnapshotRegistry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="session")
async def test_K1_real_db_snapshot_rows_drive_strict_cross_generation_rejection(
    db_session, db_cleanup
) -> None:
    """真实 DB 插入 active/非 active 两代，active 快照从 DB 行读取后注入 registry。

    ``SnapshotRegistry`` 是纯内存状态机、无 DB loader；「从 DB 装载」的落地方式
    就是从真实 ``knowledge_snapshots`` 表读出 active 行，再用其 snapshot_id 构造
    registry，然后用另一行（非 active）驱动的 QueryPlan 验证 strict 拒绝跨代。
    """
    workspace_id = uuid.uuid4()
    active_id = f"snap-active-{uuid.uuid4().hex}"
    stale_id = f"snap-stale-{uuid.uuid4().hex}"
    db_session.add_all(
        [
            KnowledgeSnapshot(
                snapshot_id=stale_id,
                workspace_id=workspace_id,
                active=False,
                versions={"indexer": "v1"},
                stats={},
            ),
            KnowledgeSnapshot(
                snapshot_id=active_id,
                workspace_id=workspace_id,
                active=True,
                versions={"indexer": "v2"},
                stats={},
            ),
        ]
    )
    await db_session.commit()
    db_cleanup.snapshots.extend([active_id, stale_id])

    rows = (
        await db_session.execute(
            select(KnowledgeSnapshot).where(
                KnowledgeSnapshot.workspace_id == workspace_id
            )
        )
    ).scalars().all()
    active_rows = [row for row in rows if row.active]
    assert [row.snapshot_id for row in active_rows] == [active_id]

    registry = SnapshotRegistry(active_rows[0].snapshot_id)

    stale_plan = registry.guard_query(build_plan(snapshot_id=stale_id))
    assert stale_plan.allowed is False
    assert stale_plan.cross_generation is True
    assert stale_plan.active_snapshot_id == active_id
    assert any("cross-generation" in warning for warning in stale_plan.warnings)

    fresh_plan = registry.guard_query(build_plan(snapshot_id=active_id))
    assert fresh_plan.allowed is True
    assert fresh_plan.cross_generation is False


# ---------------------------------------------------------------------------
# K2 真实：真实 EvidencePack 构造（不用 model_construct）
# ---------------------------------------------------------------------------


def test_K2_real_built_pack_is_model_ready_with_real_content_hash() -> None:
    text = "def login():\n    return True\n"
    hit = make_hit(content=text, artifact_hash="sha256:artifact-real")
    pack = build_evidence_pack(
        "pack-real", "query-real", SNAPSHOT, [hit], created_at=NOW
    )
    item = pack.items[0]
    # 真实构造器算出的 content_hash 就是内容 sha256，artifact_hash 来自 hit。
    assert item.content_hash == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert item.citation.artifact_hash == "sha256:artifact-real"

    result = validate_model_ready(pack)
    assert result.ok is True
    assert result.rejected == ()
    assert len(result.ready_items) == 1

    # 真实构造器在缺 path 时直接拒绝，坏 item 不会进入模型上下文。
    with pytest.raises(ValueError):
        build_evidence_pack(
            "pack-bad",
            "query-real",
            SNAPSHOT,
            [make_hit(path="", content=text)],
            created_at=NOW,
        )


# ---------------------------------------------------------------------------
# K3 真实：kb.citations.verify_references + verify_answer_refs 一致性
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="session")
async def test_K3_real_verify_references_matches_verify_answer_refs(
    db_session, db_cleanup, tmp_path
) -> None:
    workspace = await _create_workspace(db_session, str(tmp_path))
    db_cleanup.workspaces.append(workspace.id)
    job = await _create_job(db_session, workspace, IndexStatus.COMPLETED.value)
    db_session.add(
        RepoFile(
            index_job_id=job.id,
            workspace_id=workspace.id,
            path="backend/auth/service.py",
            language="python",
            size_bytes=10,
            line_count=100,
            content_hash="h" * 64,
            indexed=True,
        )
    )
    await db_session.commit()

    pack = build_pack()  # citation: backend/auth/service.py:12-40
    answer = (
        "见 backend/auth/service.py:20，另见 missing.java:1 "
        "与 backend/auth/service.py:300"
    )

    db_check = await verify_references(db_session, job.id, answer)
    pack_check = verify_answer(answer, pack)

    expected_unverified = {"missing.java:1", "backend/auth/service.py:300"}
    assert set(db_check.unverified) == expected_unverified
    assert set(pack_check.unverified) == expected_unverified
    assert [ref.path for ref in db_check.valid] == ["backend/auth/service.py"]
    assert len(pack_check.verified) == 1
    assert pack_check.verified[0].path == "backend/auth/service.py"


# ---------------------------------------------------------------------------
# K4 真实：run_index_job 失败分支不切换 Workspace.active_index_job_id
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="session")
async def test_K4_real_index_failure_keeps_active_snapshot(
    db_session, db_cleanup, tmp_path
) -> None:
    # root 缺失 -> run_index_job 的 _index_workspace 第一行即抛 RuntimeError，
    # 走「索引失败」except 分支；这条分支正是 K4 要验证的真实行为。
    missing_root = tmp_path / "workspace-gone"
    workspace = await _create_workspace(db_session, str(missing_root))
    db_cleanup.workspaces.append(workspace.id)

    old_job = await _create_job(db_session, workspace, IndexStatus.COMPLETED.value)
    db_session.add(
        RepoFile(
            index_job_id=old_job.id,
            workspace_id=workspace.id,
            path="backend/auth/service.py",
            language="python",
            size_bytes=10,
            line_count=100,
            content_hash="h" * 64,
            indexed=True,
        )
    )
    workspace.active_index_job_id = old_job.id
    workspace.status = "ready"
    await db_session.commit()

    new_job = await _create_job(db_session, workspace, IndexStatus.PENDING.value)
    await db_session.commit()  # 关闭 refresh 打开的只读事务，避免与 run_index_job 的会话交叉

    # 先取出主键：expire_all() 后属性会过期，异步上下文里再惰性加载会 MissingGreenlet。
    workspace_id = workspace.id
    old_job_id = old_job.id
    new_job_id = new_job.id

    await run_index_job(new_job_id)

    db_session.expire_all()
    reloaded_workspace = await db_session.get(Workspace, workspace_id)
    failed_job = await db_session.get(IndexJob, new_job_id)
    assert reloaded_workspace is not None
    assert failed_job is not None

    assert failed_job.status == IndexStatus.FAILED.value
    assert "workspace root is missing" in (failed_job.error_message or "")
    # 关键断言：失败不切换活动快照，旧快照仍是 active_index_job_id。
    assert reloaded_workspace.active_index_job_id == old_job_id
    assert reloaded_workspace.status == "ready"

    # 旧快照的文件行仍然可读，旧快照继续可用。
    old_files = (
        await db_session.execute(
            select(RepoFile).where(RepoFile.index_job_id == old_job_id)
        )
    ).scalars().all()
    assert [row.path for row in old_files] == ["backend/auth/service.py"]


# ---------------------------------------------------------------------------
# K5 真实：真实文件内容 + 真实 sha256 计算驱动漂移检测
# ---------------------------------------------------------------------------


def test_K5_real_file_hash_drift_emits_knowledge_stale(tmp_path) -> None:
    source = tmp_path / "service.py"
    source.write_text("def login():\n    return 1\n", encoding="utf-8")
    relative = "service.py"

    before = SourceFingerprint(
        snapshot_id=SNAPSHOT, git_head="head-a", file_hashes={relative: _sha256_file(source)}
    )
    unchanged = SourceFingerprint(
        snapshot_id=SNAPSHOT, git_head="head-a", file_hashes={relative: _sha256_file(source)}
    )
    assert detect_source_drift(before, unchanged) is None

    source.write_text("def login():\n    return 2\n", encoding="utf-8")
    after = SourceFingerprint(
        snapshot_id=SNAPSHOT, git_head="head-a", file_hashes={relative: _sha256_file(source)}
    )
    assert before.file_hashes[relative] != after.file_hashes[relative]

    event = detect_source_drift(
        before, after, event_id="evt-real-stale", workspace_id=WORKSPACE
    )
    assert event is not None
    assert event.type == "knowledge/stale"
    assert event.payload["changed_files"] == [relative]
    assert event.payload["git_head_changed"] is False
    assert event.payload["drift_count"] == 1

    guard = guard_evidence_pack(
        build_pack(), before, after, event_id="evt-real-stale-2", workspace_id=WORKSPACE
    )
    assert guard.allowed is False
    assert guard.pack is None


# ---------------------------------------------------------------------------
# K6 真实：真实 tmp_path 目录 / 文件作为被测目标一律拒绝
# ---------------------------------------------------------------------------


def test_K6_real_tmp_path_targets_are_rejected(tmp_path) -> None:
    real_subdir = tmp_path / "workspace_src"
    real_subdir.mkdir()
    real_file = real_subdir / "app.py"
    real_file.write_text("x = 1\n", encoding="utf-8")

    assert validate_test_target(PATCH_OVERLAY_TARGET).allowed is True

    for target in (str(tmp_path), str(real_subdir), str(real_file)):
        decision = validate_test_target(target)
        assert decision.allowed is False
        with pytest.raises(ValueError, match="invalid test target"):
            ensure_test_target(target)

    rooted = validate_test_target(str(real_subdir), workspace_root=str(tmp_path))
    assert rooted.allowed is False
    assert "workspace_root" in rooted.reason


# ---------------------------------------------------------------------------
# K7 真实：build_evidence_ledger_entry 事件经真实 LedgerStore.append 落库往返
# ---------------------------------------------------------------------------


@pytest.mark.asyncio(loop_scope="session")
async def test_K7_real_ledger_append_roundtrips_envelope(db_session, ledger_stream) -> None:
    plan = build_plan()
    pack = build_pack()
    event = build_evidence_ledger_entry(
        pack,
        plan,
        model="gpt-x",
        index_version="index-v2",
        event_id=f"evt-k7-{uuid.uuid4().hex}",
        stream_id=ledger_stream,
        workspace_id=WORKSPACE,
        seq=1,
        created_at=NOW,
    )

    store = LedgerStore(db_session)
    stored = await store.append(event)
    await db_session.commit()
    assert stored.seq == 1

    window = await store.window(ledger_stream)
    assert len(window) == 1
    restored = window[0]

    original_json = event.model_dump(mode="json")
    restored_json = restored.model_dump(mode="json")
    for field in type(event).model_fields:
        if field == "created_at":
            continue
        assert restored_json[field] == original_json[field], field
    assert restored.created_at.astimezone(UTC) == event.created_at.astimezone(UTC)

    assert restored.payload["pack_id"] == pack.pack_id
    assert restored.payload["query_id"] == pack.query_id
    assert restored.payload["snapshot_id"] == pack.snapshot_id
    assert restored.payload["model"] == "gpt-x"
    assert restored.payload["index_version"] == "index-v2"
    assert restored.payload["content_hashes"] == [
        item.content_hash for item in pack.items
    ]

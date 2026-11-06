"""H1 知识库不变量切片 K1–K7 的聚焦用例。

纯本地、无 skip、无 mock 掉核心逻辑：复用 H1 ``knowledge.py`` 的
``build_query_plan`` / ``build_evidence_pack`` 构造合法 H0 契约对象，再逐条验证
``knowledge_invariants.py`` 的纯函数 / 纯内存状态机行为。
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.harness.contracts import (
    Actor,
    CitationRef,
    EvidenceItem,
    EvidencePack,
    LedgerEvent,
    QueryPlan,
    StreamKind,
)
from app.harness.knowledge import build_evidence_pack, build_query_plan
from app.harness.knowledge_invariants import (
    PATCH_OVERLAY_TARGET,
    AnswerVerification,
    EvidenceGuardResult,
    ModelReadyResult,
    QueryGuardResult,
    SnapshotRegistry,
    SourceFingerprint,
    TestTargetDecision,
    build_evidence_ledger_entry,
    compare_fingerprints,
    detect_source_drift,
    ensure_model_ready,
    ensure_test_target,
    guard_evidence_pack,
    validate_model_ready,
    validate_test_target,
    verify_answer,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SNAPSHOT = "snapshot-1"
WORKSPACE = "ws-1"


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
    """与 test_harness_v2_knowledge.py 一致的 SimpleNamespace 检索 hit 夹具。"""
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
) -> QueryPlan:
    return build_query_plan(
        query_id, "locate", snapshot_id, "find login bug", freshness=freshness
    )


def build_pack(query_id: str = "query-1", snapshot_id: str = SNAPSHOT) -> EvidencePack:
    return build_evidence_pack(
        "pack-1", query_id, snapshot_id, [make_hit()], created_at=NOW
    )


# ---------------------------------------------------------------------------
# K1：一个查询只绑定一个活动 snapshot_id；跨代召回显式标记并拒绝 strict
# ---------------------------------------------------------------------------


def test_K1_strict_rejects_non_active_snapshot_and_marks_cross_generation() -> None:
    registry = SnapshotRegistry(SNAPSHOT)
    assert registry.publish("snapshot-2") == "snapshot-2"
    assert registry.active_snapshot_id == "snapshot-2"

    stale_plan = build_plan(snapshot_id=SNAPSHOT)  # 绑定到旧代
    result = registry.guard_query(stale_plan)
    assert isinstance(result, QueryGuardResult)
    assert result.allowed is False
    assert result.cross_generation is True  # 显式标记跨代
    assert any("cross-generation" in w for w in result.warnings)
    assert result.plan_snapshot_id == SNAPSHOT
    assert result.active_snapshot_id == "snapshot-2"

    active_result = registry.guard_query(build_plan(snapshot_id="snapshot-2"))
    assert active_result.allowed is True
    assert active_result.cross_generation is False


def test_K1_strict_rejects_cross_generation_recall_best_effort_marks_it() -> None:
    registry = SnapshotRegistry(SNAPSHOT)
    registry.publish("snapshot-2")

    strict = registry.guard_query(
        build_plan(snapshot_id="snapshot-2"),
        recall_snapshot_ids=[SNAPSHOT, "snapshot-2"],  # 跨代召回
    )
    assert strict.allowed is False
    assert strict.cross_generation is True

    best_effort = registry.guard_query(
        build_plan(snapshot_id="snapshot-2", freshness="best_effort"),
        recall_snapshot_ids=[SNAPSHOT, "snapshot-2"],
    )
    assert best_effort.allowed is True  # best_effort 放行
    assert best_effort.cross_generation is True  # 但仍显式标记
    assert best_effort.warnings


# ---------------------------------------------------------------------------
# K4：索引失败不切换活动快照；旧快照继续可用并显式标记
# ---------------------------------------------------------------------------


def test_K4_index_failure_keeps_old_snapshot_available_and_marks_stale() -> None:
    registry = SnapshotRegistry(SNAPSHOT)
    registry.stage("snapshot-2")  # 开始索引新一代，尚未成功
    assert registry.active_snapshot_id == SNAPSHOT

    returned = registry.index_failed("snapshot-2")
    assert returned == SNAPSHOT  # 不切换
    assert registry.active_snapshot_id == SNAPSHOT
    assert registry.index_healthy is False
    assert registry.stale is True
    assert "snapshot-2" in registry.failed_snapshot_ids

    served = registry.guard_query(build_plan(snapshot_id=SNAPSHOT))
    assert served.allowed is True  # 旧快照继续可用
    assert served.index_degraded is True  # 显式标记 degraded / stale
    assert any("stale" in w for w in served.warnings)

    # 未发布的新代在 strict 下仍被拒绝
    assert registry.guard_query(build_plan(snapshot_id="snapshot-2")).allowed is False


# ---------------------------------------------------------------------------
# K2：缺 path / line / hash / provenance 任一项都不能进入模型上下文
# ---------------------------------------------------------------------------


def _citation(**overrides: object) -> CitationRef:
    base: dict[str, object] = {
        "path": "backend/auth/service.py",
        "start_line": 12,
        "end_line": 40,
        "snapshot_id": SNAPSHOT,
        "artifact_hash": "sha256:file",
        "symbol_id": None,
        "chunk_id": None,
        "resolution_status": "resolved",
    }
    base.update(overrides)
    return CitationRef.model_construct(**base)


def _item(**overrides: object) -> EvidenceItem:
    base: dict[str, object] = {
        "evidence_id": "pack-1:1",
        "citation": _citation(),
        "text": "def login(): ...",
        "content_hash": "sha256:content",
        "source_channel": "vector",
        "rank": 1,
        "score": 0.9,
        "provenance": {"path": "backend/auth/service.py", "channel": "vector"},
        "freshness": "fresh",
        "warnings": [],
    }
    base.update(overrides)
    return EvidenceItem.model_construct(**base)


def _pack_with(item: EvidenceItem) -> EvidencePack:
    return EvidencePack.model_construct(
        pack_id="pack-1",
        query_id="query-1",
        snapshot_id=SNAPSHOT,
        items=[item],
        graph_paths=[],
        truncated=False,
        token_estimate=1,
        unverified_refs=[],
        injection_warnings=[],
        created_at=NOW,
    )


def test_K2_compliant_pack_is_model_ready() -> None:
    result = validate_model_ready(build_pack())
    assert isinstance(result, ModelReadyResult)
    assert result.ok is True
    assert len(result.ready_items) == 1
    assert result.rejected == ()
    assert ensure_model_ready(build_pack()).ok is True


@pytest.mark.parametrize(
    ("field", "patch"),
    [
        ("path", {"citation": _citation(path="")}),
        ("start_line", {"citation": _citation(start_line=0)}),
        ("end_line", {"citation": _citation(end_line=0)}),
        ("artifact_hash", {"citation": _citation(artifact_hash="")}),
        ("content_hash", {"content_hash": ""}),
        ("provenance", {"provenance": {}}),
    ],
    ids=["path", "start_line", "end_line", "artifact_hash", "content_hash", "provenance"],
)
def test_K2_rejects_item_missing_any_required_field(field: str, patch: dict) -> None:
    pack = _pack_with(_item(**patch))
    result = validate_model_ready(pack)
    assert result.ok is False
    assert result.ready_items == ()  # 不合规 item 不进入模型上下文
    assert len(result.rejected) == 1
    assert field in result.rejected[0].missing
    assert field in result.rejected[0].reason
    with pytest.raises(ValueError, match=field):
        ensure_model_ready(pack)


# ---------------------------------------------------------------------------
# K3：每个回答引用都能由 kb.verify 判定；unverified 必须可见
# ---------------------------------------------------------------------------


def test_K3_unverified_refs_are_explicitly_visible() -> None:
    pack = build_pack()
    answer = (
        "见 backend/auth/service.py:20 与 backend/auth/service.py:12-30，"
        "另有 missing.java:1"
    )
    result = verify_answer(answer, pack)
    assert isinstance(result, AnswerVerification)
    assert len(result.verified) == 1
    assert result.verified[0].path == "backend/auth/service.py"
    assert result.unverified == ("missing.java:1",)  # unverified 一定可见
    assert result.ok is False
    assert result.warnings  # 显式暴露，不静默丢弃
    assert any("unverified" in w for w in result.warnings)


def test_K3_repeated_citations_are_deduplicated() -> None:
    pack = build_pack()
    answer = (
        "backend/auth/service.py:20 backend/auth/service.py:12-30 "
        "backend/auth/service.py:20"
    )
    result = verify_answer(answer, pack)
    assert len(result.verified) == 1  # 重复引用去重仍生效
    assert result.unverified == ()
    assert result.ok is True


# ---------------------------------------------------------------------------
# K5：运行中源码变化必须产生 knowledge/stale，旧证据不得复用
# ---------------------------------------------------------------------------


def _fp(
    git_head: str = "head-a",
    hashes: dict[str, str] | None = None,
    snapshot_id: str = SNAPSHOT,
) -> SourceFingerprint:
    return SourceFingerprint(
        snapshot_id=snapshot_id,
        git_head=git_head,
        file_hashes=hashes or {"backend/auth/service.py": "h1"},
    )


def test_K5_drift_emits_knowledge_stale_ledger_event() -> None:
    before = _fp()
    after = _fp(git_head="head-b")  # 运行中 git_head 变化
    event = detect_source_drift(
        before, after, event_id="evt-stale-1", workspace_id=WORKSPACE
    )
    assert event is not None
    assert isinstance(event, LedgerEvent)
    assert event.type == "knowledge/stale"
    assert event.actor == Actor.SYSTEM
    assert event.model_visible is False
    assert event.stream_kind == StreamKind.SESSION
    assert event.created_at.tzinfo is not None
    # 事件形状可被 H0 契约重新校验
    assert LedgerEvent.model_validate(event.model_dump(mode="json")) == event
    assert event.payload["git_head_changed"] is True
    assert "changed_files" in event.payload
    assert "drift_count" in event.payload


def test_K5_no_drift_produces_no_event() -> None:
    before = _fp()
    after = _fp()
    assert compare_fingerprints(before, after).drifted is False
    assert detect_source_drift(before, after) is None


def test_K5_stale_guard_rejects_old_evidence_pack() -> None:
    pack = build_pack()
    before = _fp()
    after = _fp(hashes={"backend/auth/service.py": "h2"})  # 文件 hash 变化
    result = guard_evidence_pack(
        pack, before, after, event_id="evt-stale-2", workspace_id=WORKSPACE
    )
    assert isinstance(result, EvidenceGuardResult)
    assert result.allowed is False
    assert result.pack is None  # stale 时旧证据被拒
    assert result.stale_event is not None
    assert result.stale_event.type == "knowledge/stale"
    assert "backend/auth/service.py" in result.stale_event.payload["changed_files"]
    assert result.warnings

    ok = guard_evidence_pack(pack, before, _fp(), event_id="evt-ok")
    assert ok.allowed is True  # 无漂移时放行
    assert ok.pack is pack
    assert ok.stale_event is None


# ---------------------------------------------------------------------------
# K6：patch 测试只允许 PatchOverlay 策略目标，拒绝真实 workspace / 工作区路径
# ---------------------------------------------------------------------------


def test_K6_only_patch_overlay_is_allowed() -> None:
    decision = validate_test_target(PATCH_OVERLAY_TARGET)
    assert isinstance(decision, TestTargetDecision)
    assert decision.allowed is True
    assert decision.mode == "patch_overlay"
    assert ensure_test_target(PATCH_OVERLAY_TARGET).allowed is True


@pytest.mark.parametrize(
    "target",
    ["workspace", "worktree", "D:/repo/app", "/workspace/app", "backend\\auth", "", "prod"],
)
def test_K6_rejects_workspace_and_path_targets(target: str) -> None:
    decision = validate_test_target(target)
    assert decision.allowed is False
    assert decision.reason
    with pytest.raises(ValueError, match="invalid test target"):
        ensure_test_target(target)


def test_K6_rejects_target_under_workspace_root() -> None:
    decision = validate_test_target("/workspace/app", workspace_root="/workspace")
    assert decision.allowed is False
    assert "workspace_root" in decision.reason


# ---------------------------------------------------------------------------
# K7：EvidencePack + QueryPlan + model + index_version 进入 Ledger envelope
# ---------------------------------------------------------------------------


def test_K7_builds_ledger_event_envelope_with_hash_references() -> None:
    plan = build_plan()
    pack = build_pack()
    event = build_evidence_ledger_entry(
        pack,
        plan,
        model="gpt-x",
        index_version="index-v2",
        event_id="evt-ledger-1",
        workspace_id=WORKSPACE,
        created_at=NOW,
    )
    assert isinstance(event, LedgerEvent)
    assert LedgerEvent.model_validate(event.model_dump(mode="json")) == event
    assert event.actor == Actor.SYSTEM
    assert event.model_visible is True
    assert event.created_at.tzinfo is not None
    payload = event.payload
    assert payload["pack_id"] == pack.pack_id
    assert payload["query_id"] == pack.query_id
    assert payload["snapshot_id"] == pack.snapshot_id
    assert payload["model"] == "gpt-x"
    assert payload["index_version"] == "index-v2"
    assert payload["content_hashes"] == [item.content_hash for item in pack.items]
    assert payload["pack_content_hash"]
    assert payload["plan"]["query_id"] == plan.query_id
    assert payload["item_count"] == 1


def test_K7_rejects_plan_that_did_not_generate_the_pack() -> None:
    pack = build_pack()
    wrong = build_plan(query_id="query-other")
    with pytest.raises(ValueError, match="generating plan"):
        build_evidence_ledger_entry(pack, wrong, model="m", index_version="v1")

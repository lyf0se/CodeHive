from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.harness.contracts import EvidencePack
from app.harness.knowledge import (
    build_evidence_pack,
    build_query_plan,
    verify_answer_refs,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SNAPSHOT = "snapshot-1"


def make_hit(
    path: str,
    start_line: int,
    end_line: int,
    *,
    content: str = "def login(): ...",
    artifact_hash: str = "sha256:file",
    sources: list[str] | None = None,
    score: float = 0.9,
) -> SimpleNamespace:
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


def test_build_query_plan_extracts_stable_terms() -> None:
    plan = build_query_plan(
        "query-1",
        "locate",
        SNAPSHOT,
        "Find AuthService.login login bug in backend/auth/service.py",
    )
    assert plan.snapshot_id == SNAPSHOT
    assert plan.channels == ["vector", "keyword", "symbol"]
    assert "AuthService.login" in plan.terms
    assert "backend/auth/service.py" in plan.terms
    assert len(plan.terms) == len(set(plan.terms))
    assert plan.freshness == "strict"


def test_build_query_plan_rejects_empty_snapshot_or_channels() -> None:
    with pytest.raises(ValidationError):
        build_query_plan("query-1", "locate", "", "login")
    with pytest.raises(ValidationError):
        build_query_plan("query-1", "locate", SNAPSHOT, "login", channels=[])


def test_build_evidence_pack_round_trips_with_h0_contract() -> None:
    hits = [
        make_hit("backend/auth/service.py", 12, 40, sources=["symbol"]),
        make_hit("backend/auth/test_service.py", 5, 20, sources=["keyword"]),
    ]
    pack = build_evidence_pack(
        "pack-1",
        "query-1",
        SNAPSHOT,
        hits,
        created_at=NOW,
    )
    assert EvidencePack.model_validate_json(pack.model_dump_json()) == pack
    assert [item.rank for item in pack.items] == [1, 2]
    assert [item.source_channel for item in pack.items] == ["symbol", "keyword"]
    assert pack.items[0].citation.artifact_hash == "sha256:file"
    assert all(item.citation.snapshot_id == pack.snapshot_id for item in pack.items)
    assert pack.truncated is False
    assert pack.token_estimate > 0


def test_build_evidence_pack_rejects_missing_hash() -> None:
    hit = make_hit("backend/auth/service.py", 12, 40, artifact_hash="")
    with pytest.raises(ValueError, match="artifact_hash"):
        build_evidence_pack("pack-1", "query-1", SNAPSHOT, [hit], created_at=NOW)


def test_build_evidence_pack_accepts_resolver_hash() -> None:
    hit = make_hit("backend/auth/service.py", 12, 40, artifact_hash="")
    pack = build_evidence_pack(
        "pack-1",
        "query-1",
        SNAPSHOT,
        [hit],
        artifact_hash_resolver=lambda _: "sha256:resolved",
        created_at=NOW,
    )
    assert pack.items[0].citation.artifact_hash == "sha256:resolved"


def test_build_evidence_pack_rejects_cross_snapshot_hit() -> None:
    hit = SimpleNamespace(
        chunk_id="chunk-cross",
        path="backend/auth/service.py",
        start_line=12,
        end_line=40,
        content_hash="sha256:file",
        score=0.9,
        sources=["vector"],
        content="def login(): ...",
        snapshot_id="snapshot-2",
    )
    with pytest.raises(ValueError, match="pack snapshot_id"):
        build_evidence_pack(
            "pack-1",
            "query-1",
            SNAPSHOT,
            [hit],
            created_at=NOW,
        )


def test_build_evidence_pack_truncates_by_token_budget() -> None:
    hits = [
        make_hit("backend/auth/service.py", 12, 40, content="x" * 80),
        make_hit("backend/auth/test_service.py", 5, 20, content="y" * 80),
    ]
    pack = build_evidence_pack(
        "pack-1",
        "query-1",
        SNAPSHOT,
        hits,
        token_budget=20,
        created_at=NOW,
    )
    assert len(pack.items) == 1
    assert pack.truncated is True
    assert pack.token_estimate <= 20


def test_verify_answer_refs_distinguishes_verified_and_unverified() -> None:
    pack = build_evidence_pack(
        "pack-1",
        "query-1",
        SNAPSHOT,
        [make_hit("backend/auth/service.py", 12, 40)],
        created_at=NOW,
    )
    answer = "见 backend/auth/service.py:20 与 backend/auth/service.py:12-30，另有 missing.java:1"
    verified, unverified = verify_answer_refs(answer, pack)
    assert len(verified) == 1
    assert verified[0].path == "backend/auth/service.py"
    assert unverified == ["missing.java:1"]


def test_verify_answer_refs_deduplicates_repeated_citations() -> None:
    pack = build_evidence_pack(
        "pack-1",
        "query-1",
        SNAPSHOT,
        [make_hit("backend/auth/service.py", 12, 40)],
        created_at=NOW,
    )
    answer = "backend/auth/service.py:20 backend/auth/service.py:12-30"
    verified, unverified = verify_answer_refs(answer, pack)
    assert len(verified) == 1
    assert unverified == []

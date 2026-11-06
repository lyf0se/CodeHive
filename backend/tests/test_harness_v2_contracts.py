from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.harness import (
    ApprovalDecision,
    ApprovalMode,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    CitationRef,
    EvidenceItem,
    EvidencePack,
    ExecutionPolicy,
    LedgerEvent,
    NodeResult,
    QueryPlan,
    ResourceLimits,
    RunPreset,
    RunSpec,
    ToolEffect,
)

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"
NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
SSE_MINIMUM_FIELDS = {
    "meta": ("conversation_id", "citations", "injection_warnings", "skill", "compacted"),
    "step": ("id", "tool", "status"),
    "todo": ("items",),
    "approval": ("id", "tool", "args"),
    "question": ("id", "question", "options", "allow_free_text"),
    "delta": ("text",),
    "error": ("message",),
    "done": ("conversation_id", "message_id", "citations", "content"),
}
APPROVAL_OUTCOMES = {"allowed-once", "rejected", "cancelled", "unavailable"}


def load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def ledger_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "event_id": "event-1",
        "stream_id": "session-1",
        "stream_kind": "session",
        "seq": 1,
        "type": "user/message",
        "actor": "user",
        "workspace_id": "workspace-1",
        "snapshot_id": "snapshot-1",
        "policy_id": "policy-read-only",
        "model_visible": True,
        "payload": {"text": "定位登录逻辑"},
        "created_at": NOW.isoformat(),
    }
    payload.update(overrides)
    return payload


def citation_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "path": "auth/service.py",
        "start_line": 12,
        "end_line": 40,
        "snapshot_id": "snapshot-1",
        "artifact_hash": "sha256:abc",
    }
    payload.update(overrides)
    return payload


def evidence_pack_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "pack_id": "pack-1",
        "query_id": "query-1",
        "snapshot_id": "snapshot-1",
        "items": [
            {
                "evidence_id": "evidence-1",
                "citation": citation_payload(),
                "text": "def login(): ...",
                "content_hash": "sha256:chunk",
                "source_channel": "symbol",
                "rank": 1,
                "score": 0.91,
                "provenance": {"parser": "python-v1"},
                "freshness": "fresh",
                "warnings": [],
            }
        ],
        "graph_paths": [],
        "truncated": False,
        "token_estimate": 128,
        "unverified_refs": [],
        "injection_warnings": [],
        "created_at": NOW.isoformat(),
    }
    payload.update(overrides)
    return payload


def run_spec_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "spec_id": "spec-1",
        "workspace_id": "workspace-1",
        "session_id": "session-1",
        "snapshot_id": "snapshot-1",
        "goal": "修复登录缺陷",
        "preset": "fixed",
        "nodes": [
            {
                "node_id": "retrieve",
                "role": "retriever",
                "depends_on": [],
                "input_schema": "Goal",
                "output_schema": "EvidencePackRef",
                "allowed_tools": ["kb.query"],
                "evidence_policy": "required",
                "execution_policy": "policy-read-only",
                "budget": {"max_tokens": 4000},
                "retry": {},
            },
            {
                "node_id": "gate",
                "role": "human_gate",
                "depends_on": ["retrieve"],
                "input_schema": "PatchDraft",
                "output_schema": "ApprovalDecision",
                "allowed_tools": [],
                "evidence_policy": "optional",
                "execution_policy": "policy-read-only",
                "budget": {},
                "retry": {},
                "human_gate": True,
            },
            {
                "node_id": "apply",
                "role": "applier",
                "depends_on": ["gate"],
                "input_schema": "ApprovalDecision",
                "output_schema": "AppliedChanges",
                "allowed_tools": ["apply_patch"],
                "evidence_policy": "none",
                "execution_policy": "policy-apply",
                "budget": {},
                "retry": {},
            }
        ],
        "edges": [
            {"from": "retrieve", "to": "gate"},
            {"from": "gate", "to": "apply"},
        ],
        "global_budget": {"max_tokens": 40000},
        "permission_mode": "guarded",
        "approval_gates": ["gate"],
        "knowledge_policy": {"freshness": "strict"},
    }
    payload.update(overrides)
    return payload


def tool_effect_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "read_only": True,
        "side_effect_scope": "none",
        "needs_approval": False,
        "network": "none",
        "executable": False,
        "enforcement": "not_applicable",
    }
    payload.update(overrides)
    return payload


def execution_policy_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "policy_id": "policy-read-only",
        "profile": "read_only",
        "fs_roots": ["${workspace_root}"],
        "write_roots": [],
        "network": "none",
        "exec_allowlist": [],
        "env_allowlist": ["PATH"],
        "approval": "preapproved",
        "preapproval_id": "world:read-only-view",
        "resources": {
            "cpu": 1,
            "memory_mb": 256,
            "timeout_seconds": 30,
            "max_output_bytes": 65536,
            "max_processes": 1,
        },
        "enforcement": "full",
    }
    payload.update(overrides)
    return payload


def node_result_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "node_id": "retrieve",
        "instance_id": "retrieve@1",
        "run_id": "run-1",
        "status": "completed",
        "output": {"pack_id": "pack-1"},
        "citations": [citation_payload()],
        "evidence_pack_ids": ["pack-1"],
        "artifacts": ["artifact-1"],
        "usage": {"tokens_in": 10, "tokens_out": 20},
        "started_at": NOW.isoformat(),
        "finished_at": NOW.isoformat(),
        "policy_id": "policy-read-only",
        "error": None,
    }
    payload.update(overrides)
    return payload


def approval_request_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": "request-1",
        "stream_id": "run-1",
        "kind": "diff",
        "status": "pending",
        "asked_seq": 7,
        "decided_seq": None,
        "expires_at": None,
        "policy_id": "policy-apply",
        "description": "apply patch",
    }
    payload.update(overrides)
    return payload


def approval_decision_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "request_id": "request-1",
        "outcome": "allowed-once",
        "decided_seq": 8,
        "actor": "human",
        "reason": "reviewed diff",
        "decided_at": NOW.isoformat(),
    }
    payload.update(overrides)
    return payload


def assert_round_trip(model: Any) -> None:
    encoded = model.model_dump_json()
    assert model.__class__.model_validate_json(encoded) == model
    assert json.loads(encoded) == model.model_dump(mode="json")


def test_golden_fixture_files_exist() -> None:
    # Round 9 追加 3 份 H0 golden 真实行为 fixture；Round 10 再追加 2 份
    # （测试沙箱 / 四臂结构性 golden），见 docs/26 附录「附：H0 golden 真实行为
    # 补全」，均由 tests/test_harness_v2_h0_golden_behavior.py 消费。
    expected = {
        "sse_v1_events.json",
        "run_v1_presets.json",
        "execution_policy_matrix.json",
        "fork_compact_export.json",
        "sse_approval_events.json",
        "citation_verification.json",
        "test_sandbox_command_result.json",
        "run_four_arms_structural.json",
    }
    assert {path.name for path in FIXTURES.glob("*.json")} == expected
    for name in sorted(expected):
        assert (FIXTURES / name).is_file()


def test_ledger_event_round_trip() -> None:
    event = LedgerEvent.model_validate(ledger_payload())
    restored = LedgerEvent.model_validate_json(event.model_dump_json())
    assert restored == event
    assert_round_trip(event)
    assert restored.model_visible is True
    assert json.loads(event.model_dump_json()) == {
        **ledger_payload(),
        "causation_id": None,
        "correlation_id": None,
        "created_at": "2026-11-05T12:00:00Z",
    }


@pytest.mark.parametrize(
    "overrides",
    [
        {"seq": 0},
        {"stream_kind": "unknown"},
        {"actor": "untrusted"},
        {"model_visible": "yes"},
        {"payload": []},
    ],
)
def test_ledger_event_rejects_invalid_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LedgerEvent.model_validate(ledger_payload(**overrides))


def test_ledger_event_requires_payload_and_preserves_whitespace() -> None:
    missing_payload = ledger_payload()
    del missing_payload["payload"]
    with pytest.raises(ValidationError, match="payload"):
        LedgerEvent.model_validate(missing_payload)
    event = LedgerEvent.model_validate(ledger_payload(event_id=" event-1 "))
    with pytest.raises(ValidationError):
        LedgerEvent.model_validate(ledger_payload(event_id="  "))
    assert event.event_id == " event-1 "
    assert_round_trip(event)


def test_query_plan_requires_channel_and_snapshot() -> None:
    plan = QueryPlan.model_validate(
        {
            "query_id": "query-1",
            "intent": "locate",
            "snapshot_id": "snapshot-1",
            "channels": ["vector", "symbol"],
        }
    )
    assert plan.graph_depth == 1
    assert plan.freshness == "strict"
    with pytest.raises(ValidationError):
        QueryPlan.model_validate(
            {
                "query_id": "query-2",
                "intent": "locate",
                "snapshot_id": "snapshot-1",
                "channels": [],
            }
        )
    with pytest.raises(ValidationError, match="freshness"):
        QueryPlan.model_validate(
            {
                "query_id": "query-3",
                "intent": "locate",
                "snapshot_id": "snapshot-1",
                "channels": ["vector"],
                "freshness": "eventual",
            }
        )


def test_query_plan_round_trip() -> None:
    assert_round_trip(QueryPlan.model_validate(
        {
            "query_id": "query-1",
            "intent": "locate",
            "snapshot_id": "snapshot-1",
            "terms": ["login"],
            "symbol_hints": ["AuthService.login"],
            "channels": ["vector", "symbol"],
            "graph_depth": 2,
            "top_k": 10,
            "token_budget": 4000,
            "freshness": "best_effort",
        }
    ))


def test_citation_and_evidence_pack_are_snapshot_bound() -> None:
    pack = EvidencePack.model_validate(evidence_pack_payload())
    assert pack.items[0].citation.artifact_hash == "sha256:abc"
    assert pack.items[0].citation.snapshot_id == pack.snapshot_id
    assert all(
        item.citation.snapshot_id
        and item.citation.artifact_hash
        and item.content_hash
        for item in pack.items
    )
    assert_round_trip(pack)
    assert_round_trip(pack.items[0].citation)
    assert_round_trip(pack.items[0])

    mismatched = evidence_pack_payload()
    mismatched["items"][0]["citation"]["snapshot_id"] = "snapshot-2"
    with pytest.raises(ValidationError, match="pack snapshot_id"):
        EvidencePack.model_validate(mismatched)

    with pytest.raises(ValidationError):
        CitationRef.model_validate(citation_payload(end_line=11))
    with pytest.raises(ValidationError):
        CitationRef.model_validate(
            {key: value for key, value in citation_payload().items() if key != "artifact_hash"}
        )
    with pytest.raises(ValidationError):
        EvidencePack.model_validate(
            {
                key: value
                for key, value in evidence_pack_payload().items()
                if key != "token_estimate"
            }
        )
    with pytest.raises(ValidationError):
        EvidenceItem.model_validate(
            {
                **evidence_pack_payload()["items"][0],
                "content_hash": "",
            }
        )
    with pytest.raises(ValidationError):
        EvidenceItem.model_validate(
            {
                **evidence_pack_payload()["items"][0],
                "freshness": "eventually",
            }
        )


def test_run_spec_round_trip_and_rejects_missing_snapshot() -> None:
    spec = RunSpec.model_validate(run_spec_payload())
    assert spec.preset is RunPreset.FIXED
    assert_round_trip(spec)
    assert_round_trip(spec.nodes[0])
    with pytest.raises(ValidationError):
        RunSpec.model_validate(run_spec_payload(snapshot_id=""))
    with pytest.raises(ValidationError, match="unique"):
        duplicated = run_spec_payload()
        duplicated["nodes"].append(dict(duplicated["nodes"][0]))
        RunSpec.model_validate(duplicated)
    with pytest.raises(ValidationError, match="edge"):
        RunSpec.model_validate(run_spec_payload(edges=[{"from": "retrieve", "to": "missing"}]))
    with pytest.raises(ValidationError, match="edges"):
        missing_edges = run_spec_payload()
        del missing_edges["edges"]
        RunSpec.model_validate(missing_edges)
    with pytest.raises(ValidationError, match="depends_on"):
        invalid_dependency = run_spec_payload()
        invalid_dependency["nodes"][1]["depends_on"] = ["missing"]
        RunSpec.model_validate(invalid_dependency)
    with pytest.raises(ValidationError, match="approval_gates"):
        RunSpec.model_validate(run_spec_payload(approval_gates=["retrieve"]))
    with pytest.raises(ValidationError, match="approval_gates"):
        RunSpec.model_validate(run_spec_payload(approval_gates=[]))
    with pytest.raises(ValidationError, match="global_budget"):
        missing_budget = run_spec_payload()
        del missing_budget["global_budget"]
        RunSpec.model_validate(missing_budget)
    with pytest.raises(ValidationError, match="preset"):
        RunSpec.model_validate(run_spec_payload(preset="crewai"))
    with pytest.raises(ValidationError, match="knowledge_policy"):
        missing_knowledge_policy = run_spec_payload()
        del missing_knowledge_policy["knowledge_policy"]
        RunSpec.model_validate(missing_knowledge_policy)
        RunSpec.model_validate(run_spec_payload(knowledge_policy={"freshness": 1}))


def test_node_result_round_trip_and_rejects_unknown_status() -> None:
    result = NodeResult.model_validate(node_result_payload())
    assert_round_trip(result)
    with pytest.raises(ValidationError):
        NodeResult.model_validate(node_result_payload(status="done"))
    with pytest.raises(ValidationError, match="finished_at"):
        earlier = datetime(2026, 11, 5, 11, 0, tzinfo=UTC)
        NodeResult.model_validate(node_result_payload(finished_at=earlier.isoformat()))
    with pytest.raises(ValidationError, match="error or artifact"):
        NodeResult.model_validate(
            node_result_payload(status="failed", artifacts=[], error=None)
        )


def test_tool_effect_has_no_implicit_write_or_execution() -> None:
    effect = ToolEffect.model_validate(tool_effect_payload())
    assert effect.read_only is True
    assert effect.side_effect_scope.value == "none"

    with pytest.raises(ValidationError, match="read_only"):
        ToolEffect.model_validate(
            tool_effect_payload(read_only=True, side_effect_scope="workspace")
        )
    assert_round_trip(effect)


def test_high_risk_tool_effect_requires_approval_and_declared_enforcement() -> None:
    effect = ToolEffect.model_validate(
        tool_effect_payload(
            read_only=False,
            side_effect_scope="workspace",
            needs_approval=True,
            executable=True,
            enforcement="full",
        )
    )
    assert_round_trip(effect)
    for scope in ("memory", "workspace", "external", "system"):
        with pytest.raises(ValidationError, match="needs_approval"):
            ToolEffect.model_validate(
                tool_effect_payload(
                    read_only=False,
                    side_effect_scope=scope,
                    needs_approval=False,
                    executable=True,
                    enforcement="full",
                )
            )
    with pytest.raises(ValidationError, match="enforcement"):
        ToolEffect.model_validate(
            tool_effect_payload(
                read_only=False,
                side_effect_scope="workspace",
                needs_approval=True,
                executable=True,
                enforcement="not_applicable",
            )
        )
    with pytest.raises(ValidationError, match="needs_approval"):
        ToolEffect.model_validate(
            tool_effect_payload(
                read_only=False,
                side_effect_scope="memory",
                needs_approval=False,
                executable=True,
                enforcement="full",
            )
        )
    with pytest.raises(ValidationError, match="needs_approval"):
        ToolEffect.model_validate(
            tool_effect_payload(
                read_only=False,
                side_effect_scope="workspace",
                needs_approval=False,
                network="allowlist",
                executable=True,
                enforcement="full",
            )
        )


def test_execution_policy_requires_approval_for_writes() -> None:
    policy = ExecutionPolicy.model_validate(execution_policy_payload())
    assert policy.approval is ApprovalMode.PREAPPROVED
    assert_round_trip(policy)
    with pytest.raises(ValidationError, match="approval=ask"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(
                policy_id="policy-apply",
                profile="apply",
                write_roots=["${workspace_root}"],
                approval="preapproved",
                preapproval_id="decision-1",
            )
        )
    with pytest.raises(ValidationError, match="partial"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(
                policy_id="policy-apply-partial",
                profile="apply",
                write_roots=["${workspace_root}"],
                approval="ask",
                preapproval_id=None,
                enforcement="partial",
            )
        )
    assert_round_trip(ResourceLimits.model_validate(policy.resources.model_dump(mode="json")))
    with pytest.raises(ValidationError, match="exec_allowlist"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(
                policy_id="policy-deny-with-exec",
                profile="test",
                approval="deny",
                preapproval_id=None,
                exec_allowlist=["python -m pytest"],
            )
        )


def test_high_risk_execution_policy_has_no_implicit_allow() -> None:
    for profile in ("workspace_write", "apply"):
        with pytest.raises(ValidationError, match="approval"):
            ExecutionPolicy.model_validate(
                execution_policy_payload(
                    policy_id=f"policy-{profile}-preapproved",
                    profile=profile,
                    write_roots=["${workspace_root}"],
                    approval="preapproved",
                    preapproval_id="decision-1",
                    enforcement="full",
                )
            )
    with pytest.raises(ValidationError, match="implicit preapproval"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(
                policy_id="policy-test-preapproved",
                profile="test",
                write_roots=["${workspace_root}"],
                approval="preapproved",
                preapproval_id="decision-1",
            )
        )
    with pytest.raises(ValidationError, match="approval"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(
                policy_id="policy-apply-never",
                profile="apply",
                write_roots=["${workspace_root}"],
                approval="deny",
                enforcement="full",
            )
        )

    with pytest.raises(ValidationError, match="preapproval_id"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(approval="preapproved", preapproval_id=None)
        )
    with pytest.raises(ValidationError, match="preapproval_id"):
        ExecutionPolicy.model_validate(
            execution_policy_payload(approval="ask", preapproval_id="decision-1")
        )


def test_approval_decision_fails_closed() -> None:
    request = ApprovalRequest.model_validate(approval_request_payload())
    assert request.status is ApprovalStatus.PENDING
    assert_round_trip(request)
    with pytest.raises(ValidationError, match="decided_seq"):
        ApprovalRequest.model_validate(approval_request_payload(status="decided"))
    decided = ApprovalRequest.model_validate(
        approval_request_payload(status="decided", decided_seq=8)
    )
    assert_round_trip(decided)

    allowed = ApprovalDecision.model_validate(approval_decision_payload())
    assert allowed.allows_execution is True
    assert_round_trip(allowed)
    assert allowed.outcome is ApprovalOutcome.ALLOWED_ONCE

    unavailable = ApprovalDecision.model_validate(
        approval_decision_payload(outcome="unavailable", actor="system")
    )
    assert unavailable.allows_execution is False
    assert unavailable.outcome is ApprovalOutcome.UNAVAILABLE

    for outcome in ("rejected", "cancelled", "unavailable"):
        decision = ApprovalDecision.model_validate(
            {
                "request_id": f"request-{outcome}",
                "outcome": outcome,
                "decided_seq": 8,
                "actor": "system",
                "decided_at": NOW.isoformat(),
            }
        )
        assert decision.allows_execution is False
        assert decision.outcome is not ApprovalOutcome.ALLOWED_ONCE

    with pytest.raises(ValidationError):
        ApprovalDecision.model_validate(
            {
                "request_id": "request-2",
                "outcome": "allowed",
                "decided_seq": 8,
                "actor": "system",
                "decided_at": NOW.isoformat(),
            }
        )


def test_sse_v1_golden_fixture_covers_compat_events() -> None:
    data = load_fixture("sse_v1_events.json")
    assert data["schema"] == "codehive.sse.v1.compat"
    events = {item["event"] for item in data["events"]}
    assert events == {
        "meta",
        "step",
        "todo",
        "approval",
        "question",
        "delta",
        "error",
        "done",
    }
    for item in data["events"]:
        assert isinstance(item["data"], dict)
        assert set(SSE_MINIMUM_FIELDS[item["event"]]) <= set(item["data"])


def test_run_v1_presets_are_isolated() -> None:
    data = load_fixture("run_v1_presets.json")
    names = {item["name"] for item in data["presets"]}
    assert names == {"single", "direct", "fixed", "supervisor"}
    assert "harness_version=v2" in data["benchmark_isolation"]
    for preset in data["presets"]:
        assert RunPreset(preset["name"]) in set(RunPreset)


def test_execution_policy_matrix_parses_and_keeps_fail_closed_rules() -> None:
    data = load_fixture("execution_policy_matrix.json")
    assert data["rules"] == {
        "approval_default": "deny",
        "approval_unavailable": "deny",
        "docker_missing": "fail_closed",
        "subprocess_high_risk": "partial_only",
        "subprocess_high_risk_docker_missing": "fail_closed",
        "zero_side_effects_before_allowed_once": True,
    }
    assert set(data["approval_outcomes"]) == APPROVAL_OUTCOMES
    assert set(data["api_mapping"]) == {
        "POST /workspaces/{id}/chat",
        "POST /workspaces/{id}/chat/stream",
        "POST /workspaces/{id}/agent-runs",
        "v2 follow/page",
    }
    assert data["backfill_rules"]["source"] == "legacy"
    assert data["backfill_rules"]["synthetic_events"] is False
    profiles = {policy["profile"] for policy in data["profiles"]}
    assert profiles == {"read_only", "test", "workspace_write", "apply"}

    for policy_payload in data["profiles"]:
        policy = ExecutionPolicy.model_validate(policy_payload)
        assert_round_trip(policy)
        if policy.policy_id == "policy-test-subprocess":
            assert policy.enforcement.value == "partial"
        if policy.profile in {"workspace_write", "apply"}:
            assert policy.approval == "ask"

    for effect_payload in data["tool_effects"]:
        effect = ToolEffect.model_validate(effect_payload)
        assert_round_trip(effect)
        if effect.side_effect_scope != "none" or effect.executable:
            assert effect.needs_approval is True

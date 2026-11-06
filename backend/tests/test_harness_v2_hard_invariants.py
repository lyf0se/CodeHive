"""Harness v2 H4 退出条件 #2 · 硬不变量 I1–I4 / I8 / I11 覆盖测试。

逐条把 docs/25 §11.1 的六条硬不变量落成可执行断言：

- **I1**：``RunStore.freeze_spec`` 冻结后同一 ``spec_id`` 不同内容 → ``ValueError``；
  且 ``snapshot_id`` / ``policy_id`` 冻结进行与 ``frozen_spec``，可 round-trip。
- **I2**：真实 ``LedgerStore.append`` 写入 user/assistant 事件后，``messages_fold``
  能从 ledger 重放出逐字段等价的消息（模型输入可重建）。
- **I3**：``build_node_runner`` 对非 dict / 空 dict handler 输出返回 ``FAILED``
  ``NodeResult``（schema 校验失败即拒绝交接）；正常输出经 ``model_validate`` 通过。
- **I4**：``build_evidence_pack`` 的每个 ``EvidenceItem`` 都带 path/line/artifact_hash/
  content_hash；缺 hash 的 hit 直接抛错。
- **I8**：handler 只收到 ``(node, inputs)`` 两个参数、registry 不传给 handler、
  ``NodeProviderSpec`` frozen、未注册 role → ``provider_unavailable`` 失败（不抛）。
- **I11**：``resume()`` 后已完成节点的 ``node_runner`` 调用计数不增加。

本文件自成体系：I1 / I2 用真实 ``db_session``（Postgres）验证持久化侧，
I3 / I4 / I8 / I11 是纯内存用例。不改任何生产代码。
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from app.harness.contracts import (
    Actor,
    AgentNode,
    LedgerEvent,
    NodeResult,
    NodeStatus,
    RunSpec,
    StreamKind,
)
from app.harness.graph_compiler import compile_spec, spec_hash
from app.harness.knowledge import build_evidence_pack
from app.harness.ledger_store import LedgerStore
from app.harness.messages_projection import messages_fold
from app.harness.node_providers import (
    NodeProviderRegistry,
    NodeProviderSpec,
    build_node_runner,
)
from app.harness.run_engine import RunEngineCore
from app.harness.run_store import RunStore

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 共用构造辅助
# ---------------------------------------------------------------------------


def make_run_spec(
    spec_id: str,
    *,
    goal: str = "hard-invariant",
    snapshot_id: str = "snapshot-inv",
) -> RunSpec:
    """构造一个合法的单节点 RunSpec（freeze_spec 不编译，故无需 schema 注册表）。"""

    return RunSpec.model_validate(
        {
            "spec_id": spec_id,
            "workspace_id": "workspace-inv",
            "session_id": "session-inv",
            "snapshot_id": snapshot_id,
            "goal": goal,
            "preset": "single",
            "nodes": [
                {
                    "node_id": "coder",
                    "role": "coder",
                    "depends_on": [],
                    "input_schema": "TurnInput",
                    "output_schema": "TurnOutput",
                    "allowed_tools": [],
                    "evidence_policy": "optional",
                    "execution_policy": "policy-chat",
                    "budget": {"max_attempts": 1},
                    "retry": {},
                    "join": "all",
                    "human_gate": False,
                }
            ],
            "edges": [],
            "global_budget": {
                "max_tokens": 1000,
                "max_nodes": 8,
                "max_depth": 6,
            },
            "permission_mode": "guarded",
            "approval_gates": [],
            "knowledge_policy": {"freshness": "strict"},
        }
    )


def make_agent_node(
    node_id: str = "coder",
    role: str = "coder",
    *,
    can_escalate: bool = False,
) -> AgentNode:
    return AgentNode(
        node_id=node_id,
        role=role,  # type: ignore[arg-type]
        depends_on=[],
        input_schema="TurnInput",
        output_schema="TurnOutput",
        allowed_tools=[],
        evidence_policy="optional",
        execution_policy="policy-chat",
        budget={"max_attempts": 1},
        retry={},
        join="all",
        human_gate=False,
        can_escalate=can_escalate,
    )


def compile_linear_graph() -> Any:
    """4 节点线性图，供 I11 interrupt+resume 使用。"""

    nodes = [
        ("a", "retriever"),
        ("b", "coder"),
        ("c", "reviewer"),
        ("d", "summarizer"),
    ]
    payload = []
    for index, (node_id, role) in enumerate(nodes):
        payload.append(
            {
                "node_id": node_id,
                "role": role,
                "depends_on": [nodes[index - 1][0]] if index else [],
                "input_schema": "TurnInput",
                "output_schema": "TurnOutput",
                "allowed_tools": [],
                "evidence_policy": "optional",
                "execution_policy": "policy-chat",
                "budget": {"max_attempts": 1},
                "retry": {},
                "join": "all",
                "human_gate": False,
            }
        )
    edges = [
        {"from": nodes[index][0], "to": nodes[index + 1][0]}
        for index in range(len(nodes) - 1)
    ]
    spec = RunSpec.model_validate(
        {
            "spec_id": "spec-i11",
            "workspace_id": "workspace-inv",
            "session_id": "session-inv",
            "snapshot_id": "snapshot-inv",
            "goal": "resume 不重复",
            "preset": "fixed",
            "nodes": payload,
            "edges": edges,
            "global_budget": {"max_tokens": 4000, "max_nodes": 8, "max_depth": 6},
            "permission_mode": "guarded",
            "approval_gates": [],
            "knowledge_policy": {"freshness": "best_effort"},
        }
    )
    return compile_spec(spec)


def completed_result(
    node_id: str, *, run_id: str, attempt: int = 1
) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.COMPLETED,
        output={"node": node_id},
        usage={"tokens": 1},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-chat",
    )


# ---------------------------------------------------------------------------
# I1 · 一个 Run 只绑定一个冻结 RunSpec（spec 不可中途改变）
# ---------------------------------------------------------------------------


async def test_i1_frozen_spec_rejects_content_change_and_roundtrips(
    db_session,
) -> None:
    store = RunStore(db_session)
    token = uuid.uuid4().hex
    spec_id = f"spec-i1-{token}"
    run_id = f"run-i1-{token}"
    snapshot_id = f"snapshot-i1-{token}"
    policy_id = f"policy-i1-{token}"
    spec = make_run_spec(spec_id, snapshot_id=snapshot_id)

    try:
        row = await store.freeze_spec(
            spec,
            run_id=run_id,
            spec_id=spec_id,
            snapshot_id=snapshot_id,
            policy_id=policy_id,
        )

        # 冻结行把 snapshot_id / policy_id 落在行列上；policy 不是 RunSpec 字段，
        # 因此只能存在行列，这里逐字段断言。
        assert row["spec_id"] == spec_id
        assert row["snapshot_id"] == snapshot_id
        assert row["policy_id"] == policy_id
        # frozen_spec 就是 spec 的 JSON dump，snapshot_id 冻结在其中。
        assert row["frozen_spec"] == spec.model_dump(mode="json")
        assert row["frozen_spec"]["snapshot_id"] == snapshot_id
        rebuilt = RunSpec.model_validate(row["frozen_spec"])
        assert rebuilt == spec
        assert row["content_hash"] == spec_hash(spec)

        # 同 spec_id、同内容：幂等返回既有行（不是重建）。
        again = await store.freeze_spec(
            spec,
            run_id=run_id,
            spec_id=spec_id,
            snapshot_id=snapshot_id,
            policy_id=policy_id,
        )
        assert again["id"] == row["id"]
        assert again["content_hash"] == row["content_hash"]

        # 同 spec_id、不同内容 → ValueError（spec 不可中途改变）。
        changed = make_run_spec(
            spec_id, goal="changed-after-freeze", snapshot_id=snapshot_id
        )
        assert spec_hash(changed) != spec_hash(spec)
        with pytest.raises(ValueError, match="spec frozen conflict"):
            await store.freeze_spec(
                changed,
                run_id=run_id,
                spec_id=spec_id,
                snapshot_id=snapshot_id,
                policy_id=policy_id,
            )

        # 冲突后原冻结行仍是第一份内容，未被覆盖。
        fetched = await store.get_spec(spec_id)
        assert fetched is not None
        assert fetched["content_hash"] == row["content_hash"]
        assert fetched["frozen_spec"]["goal"] == "hard-invariant"
        assert fetched["snapshot_id"] == snapshot_id
        assert fetched["policy_id"] == policy_id
    finally:
        await db_session.rollback()


# ---------------------------------------------------------------------------
# I2 · 模型请求的输入都能从 ledger 重建
# ---------------------------------------------------------------------------


async def test_i2_messages_rebuild_from_ledger(db_session) -> None:
    stream_id = f"session-i2-{uuid.uuid4().hex}"
    store = LedgerStore(db_session)
    user_event = LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-1",
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": 1,
            "type": "user/message",
            "actor": Actor.USER,
            "workspace_id": "workspace-inv",
            "model_visible": True,
            "payload": {"text": "请解释 I2：模型输入可从 ledger 重建"},
            "created_at": NOW,
        }
    )
    assistant_payload = {
        "text": "模型输入可从 ledger 重放，逐字段一致",
        "citations": [
            {
                "path": "app/harness/messages_projection.py",
                "start_line": 96,
                "end_line": 157,
                "snapshot_id": "snapshot-inv",
                "artifact_hash": "artifact-hash-i2",
            }
        ],
        "changed_files": ["app/harness/messages_projection.py"],
        "token_usage": {"tokens_in": 11, "tokens_out": 7},
    }
    assistant_event = LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-2",
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": 2,
            "type": "assistant/message",
            "actor": Actor.AGENT,
            "workspace_id": "workspace-inv",
            "model_visible": True,
            "payload": assistant_payload,
            "created_at": NOW,
        }
    )

    try:
        await store.append(user_event)
        await store.append(assistant_event)

        events = await store.window(stream_id)
        assert [event.seq for event in events] == [1, 2]

        state: dict[str, Any] = {}
        for event in events:
            state = messages_fold(state, event)

        assert state["last_seq"] == 2
        messages = state["messages"]
        assert [message["role"] for message in messages] == ["user", "assistant"]

        user_msg, assistant_msg = messages
        # 与写入的 user 事件逐字段一致。
        assert user_msg["event_id"] == user_event.event_id
        assert user_msg["seq"] == 1
        assert user_msg["role"] == "user"
        assert user_msg["content"] == user_event.payload["text"]
        assert user_msg["citations"] == []
        assert user_msg["changed_files"] == []
        assert user_msg["token_usage"] is None

        # 与写入的 assistant 事件逐字段一致（含 citations / changed_files / usage）。
        assert assistant_msg["event_id"] == assistant_event.event_id
        assert assistant_msg["seq"] == 2
        assert assistant_msg["role"] == "assistant"
        assert assistant_msg["content"] == assistant_payload["text"]
        assert assistant_msg["citations"] == assistant_payload["citations"]
        assert assistant_msg["changed_files"] == assistant_payload["changed_files"]
        assert assistant_msg["token_usage"] == assistant_payload["token_usage"]
    finally:
        await db_session.rollback()


# ---------------------------------------------------------------------------
# I3 · 节点交接必须是 schema 校验后的 NodeResult
# ---------------------------------------------------------------------------


async def test_i3_node_handoff_must_be_schema_validated_node_result() -> None:
    async def ok_handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"summary": "ok", "result": "done"}

    registry = NodeProviderRegistry()
    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", ok_handler, False)
    )
    runner = build_node_runner(registry, policy_id="policy-1", run_id="run-i3")

    result = await runner(make_agent_node(), {"run_inputs": {}})
    assert isinstance(result, NodeResult)
    assert result.status is NodeStatus.COMPLETED
    # 正常 handler 的交接物必须通过契约 model_validate 往返。
    assert NodeResult.model_validate(result.model_dump(mode="json")) == result

    async def list_handler(node: AgentNode, inputs: dict[str, Any]) -> Any:
        return ["not", "a", "dict"]

    async def empty_handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {}

    for handler in (list_handler, empty_handler):
        bad_registry = NodeProviderRegistry()
        bad_registry.register(
            NodeProviderSpec("coder", "TurnInput", "TurnOutput", handler, False)
        )
        bad_runner = build_node_runner(
            bad_registry, policy_id="policy-1", run_id="run-i3"
        )
        failed = await bad_runner(make_agent_node(), {"run_inputs": {}})
        assert isinstance(failed, NodeResult)
        assert failed.status is NodeStatus.FAILED
        assert failed.error is not None
        assert failed.error["kind"] == "schema_invalid"
        # FAILED 交接物本身也必须是合法契约对象。
        assert NodeResult.model_validate(failed.model_dump(mode="json")) == failed


# ---------------------------------------------------------------------------
# I4 · 代码上下文来自 EvidencePack，且带 path / line / hash
# ---------------------------------------------------------------------------


async def test_i4_every_evidence_item_carries_path_line_and_hashes() -> None:
    hits = [
        {
            "path": "app/harness/knowledge.py",
            "start_line": 107,
            "end_line": 189,
            "content_hash": "artifact-hash-a",
            "content": "def build_evidence_pack(...): ...",
            "snapshot_id": "snapshot-inv",
            "score": 0.9,
            "sources": ["vector"],
        },
        {
            "path": "app/harness/contracts.py",
            "start_line": 149,
            "end_line": 176,
            "content_hash": "artifact-hash-b",
            "content": "class CitationRef / EvidenceItem",
            "snapshot_id": "snapshot-inv",
            "score": 0.7,
            "sources": ["keyword"],
        },
    ]

    pack = build_evidence_pack("pack-i4", "query-i4", "snapshot-inv", hits)
    assert len(pack.items) == len(hits)

    for item, hit in zip(pack.items, hits, strict=True):
        assert item.citation.path == hit["path"]
        assert isinstance(item.citation.start_line, int)
        assert isinstance(item.citation.end_line, int)
        assert item.citation.start_line >= 1
        assert item.citation.end_line >= item.citation.start_line
        assert item.citation.artifact_hash == hit["content_hash"]
        # content_hash 是对正文计算的 sha256（64 hex），必须非空。
        assert item.content_hash
        assert len(item.content_hash) == 64
        assert item.citation.snapshot_id == "snapshot-inv"

    # 缺 hash 的 hit：拒绝进入 EvidencePack（I4 的 hash 是硬要求）。
    with pytest.raises(ValueError, match="artifact_hash"):
        build_evidence_pack(
            "pack-i4-missing-hash",
            "query-i4",
            "snapshot-inv",
            [
                {
                    "path": "app/harness/knowledge.py",
                    "start_line": 1,
                    "end_line": 2,
                    "content": "no hash here",
                }
            ],
        )

    # 缺 path：同样拒绝。
    with pytest.raises(ValueError, match="path and artifact_hash"):
        build_evidence_pack(
            "pack-i4-missing-path",
            "query-i4",
            "snapshot-inv",
            [
                {
                    "path": "",
                    "start_line": 1,
                    "end_line": 2,
                    "content_hash": "artifact-hash-c",
                }
            ],
        )

    # 缺整数行号：同样拒绝（path/line/hash 三要素缺一不可）。
    with pytest.raises(ValueError, match="start_line"):
        build_evidence_pack(
            "pack-i4-missing-line",
            "query-i4",
            "snapshot-inv",
            [
                {
                    "path": "app/harness/knowledge.py",
                    "content_hash": "artifact-hash-d",
                    "content": "no line here",
                }
            ],
        )


# ---------------------------------------------------------------------------
# I8 · 子 Agent 不能提权 / 嵌套委派 / 绕过白名单（结构性断言）
# ---------------------------------------------------------------------------


async def test_i8_handler_gets_only_node_and_inputs_and_cannot_escalate() -> None:
    registry = NodeProviderRegistry()
    seen: list[tuple[int, Any, Any]] = []

    async def spy(*args: Any) -> dict[str, Any]:
        seen.append((len(args), args[0], args[1]))
        return {"summary": "ok"}

    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", spy, False)
    )
    runner = build_node_runner(registry, policy_id="p", run_id="r")
    node = make_agent_node()
    inputs = {"run_inputs": {"goal": "g"}}

    await runner(node, inputs)

    # handler 只收到 (node, inputs)：registry / register 接口不在参数面里。
    assert len(seen) == 1
    argc, got_node, got_inputs = seen[0]
    assert argc == 2
    assert got_node is node
    assert got_inputs is inputs
    assert registry not in (got_node, got_inputs)

    # NodeProviderSpec 为 frozen dataclass：handler 无法借它改写注册表。
    spec = registry.resolve("coder")
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.role = "planner"  # type: ignore[misc]

    # 未注册 role：fail-closed 成 provider_unavailable 失败（不抛异常）。
    orphan = await runner(make_agent_node("orphan", "summarizer"), inputs)
    assert orphan.status is NodeStatus.FAILED
    assert orphan.error is not None
    assert orphan.error["kind"] == "provider_unavailable"
    assert NodeResult.model_validate(orphan.model_dump(mode="json")) == orphan


# ---------------------------------------------------------------------------
# I11 · resume 不重复模型调用 / 副作用（已完成节点调用计数不增加）
# ---------------------------------------------------------------------------


async def test_i11_resume_does_not_repeat_completed_node_calls() -> None:
    graph = compile_linear_graph()
    calls: dict[str, int] = {}
    engine: RunEngineCore

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            engine.interrupt("simulated-crash")
        return completed_result(node.node_id, run_id="run-i11", attempt=calls[node.node_id])

    engine = RunEngineCore(graph, node_runner=runner)
    interrupted = await engine.run(
        run_id="run-i11",
        workspace_id="workspace-inv",
        snapshot_id="snapshot-inv",
        policy_id="policy-chat",
    )

    assert interrupted.status == "failed"
    assert interrupted.failure_kind == "internal_error"
    assert calls == {"a": 1, "b": 1}
    completed_before_resume = {node_id: count for node_id, count in calls.items()}

    resumed = await engine.resume()

    assert resumed.status == "completed"
    assert resumed.failure_kind is None
    # I11：resume 前已完成 / 已执行的节点调用计数不增加。
    assert all(calls[node_id] == count for node_id, count in completed_before_resume.items())
    assert calls == {"a": 1, "b": 1, "c": 1, "d": 1}
    assert any(entry.type == "run/resumed" for entry in resumed.journal)

    # 再次 resume 已完成 Run：纯 no-op，调用计数与 journal 长度不变。
    journal_size = len(engine.journal)
    again = await engine.resume()
    assert again.status == "completed"
    assert calls == {"a": 1, "b": 1, "c": 1, "d": 1}
    assert len(engine.journal) == journal_size

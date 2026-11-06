from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StringConstraints,
    model_validator,
)

Identifier = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StreamKind(StrEnum):
    SESSION = "session"
    RUN = "run"


class Actor(StrEnum):
    USER = "user"
    HUMAN = "human"
    AGENT = "agent"
    TOOL = "tool"
    SYSTEM = "system"
    PROVIDER = "provider"


class QueryIntent(StrEnum):
    LOCATE = "locate"
    EXPLAIN = "explain"
    IMPACT = "impact"
    TEST = "test"
    REVIEW = "review"
    MAP = "map"


class Freshness(StrEnum):
    FRESH = "fresh"
    STALE = "stale"
    UNKNOWN = "unknown"


class RunPreset(StrEnum):
    SINGLE = "single"
    DIRECT = "direct"
    FIXED = "fixed"
    SUPERVISOR = "supervisor"
    DYNAMIC = "dynamic"


class NodeStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    NEEDS_HUMAN = "needs_human"
    SUPERSEDED = "superseded"


class SideEffectScope(StrEnum):
    NONE = "none"
    MEMORY = "memory"
    ARTIFACT = "artifact"
    WORKSPACE = "workspace"
    EXTERNAL = "external"
    SYSTEM = "system"


class NetworkPolicy(StrEnum):
    NONE = "none"
    ALLOWLIST = "allowlist"


class Enforcement(StrEnum):
    FULL = "full"
    PARTIAL = "partial"
    NOT_APPLICABLE = "not_applicable"


class ApprovalOutcome(StrEnum):
    ALLOWED_ONCE = "allowed-once"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    DECIDED = "decided"


class ApprovalMode(StrEnum):
    ASK = "ask"
    NEVER = "never"
    PREAPPROVED = "preapproved"
    DENY = "deny"


class LedgerEvent(StrictModel):
    event_id: Identifier
    stream_id: Identifier
    stream_kind: StreamKind
    seq: int = Field(ge=1)
    type: Identifier
    actor: Actor
    workspace_id: Identifier
    snapshot_id: Identifier | None = None
    policy_id: Identifier | None = None
    model_visible: StrictBool
    payload: dict[str, JsonValue]
    causation_id: Identifier | None = None
    correlation_id: Identifier | None = None
    created_at: datetime


class QueryPlan(StrictModel):
    query_id: Identifier
    intent: QueryIntent
    snapshot_id: Identifier
    terms: list[str] = Field(default_factory=list)
    symbol_hints: list[str] = Field(default_factory=list)
    channels: list[Literal["vector", "keyword", "symbol", "graph", "diff"]] = Field(
        min_length=1
    )
    graph_depth: int = Field(default=1, ge=0, le=3)
    top_k: int = Field(default=8, ge=1, le=100)
    token_budget: int = Field(default=8000, ge=1)
    freshness: Literal["strict", "best_effort"] = "strict"
    untrusted_content_policy: Literal["wrap_and_ignore_instructions"] = (
        "wrap_and_ignore_instructions"
    )

    @model_validator(mode="after")
    def validate_strict_freshness(self) -> QueryPlan:
        if self.freshness == "strict" and not self.snapshot_id:
            raise ValueError("strict freshness requires snapshot_id")
        return self


class CitationRef(StrictModel):
    path: Identifier
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    snapshot_id: Identifier
    artifact_hash: Identifier
    symbol_id: Identifier | None = None
    chunk_id: Identifier | None = None
    resolution_status: str = "resolved"

    @model_validator(mode="after")
    def validate_line_range(self) -> CitationRef:
        if self.end_line < self.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        return self


class EvidenceItem(StrictModel):
    evidence_id: Identifier
    citation: CitationRef
    text: str
    content_hash: Identifier
    source_channel: Literal["vector", "keyword", "symbol", "graph", "diff"]
    rank: int = Field(ge=1)
    score: float
    provenance: dict[str, str] = Field(default_factory=dict)
    freshness: Freshness
    warnings: list[str] = Field(default_factory=list)


class EvidencePack(StrictModel):
    pack_id: Identifier
    query_id: Identifier
    snapshot_id: Identifier
    items: list[EvidenceItem]
    graph_paths: list[dict[str, str]] = Field(default_factory=list)
    truncated: StrictBool = False
    token_estimate: int = Field(ge=0)
    unverified_refs: list[str] = Field(default_factory=list)
    injection_warnings: list[str] = Field(default_factory=list)
    created_at: datetime

    @model_validator(mode="after")
    def validate_item_snapshots(self) -> EvidencePack:
        if any(item.citation.snapshot_id != self.snapshot_id for item in self.items):
            raise ValueError("all citations must reference the pack snapshot_id")
        return self


class AgentNode(StrictModel):
    node_id: Identifier
    role: Literal[
        "coordinator",
        "planner",
        "retriever",
        "coder",
        "tester",
        "reviewer",
        "human_gate",
        "applier",
        "summarizer",
    ]
    depends_on: list[str] = Field(default_factory=list)
    input_schema: Identifier
    output_schema: Identifier
    allowed_tools: list[str] = Field(default_factory=list)
    evidence_policy: Literal["required", "optional", "none"]
    execution_policy: Identifier
    budget: dict[str, int] = Field(default_factory=dict)
    retry: dict[str, int] = Field(default_factory=dict)
    join: Literal["all", "any", "quorum"] = "all"
    human_gate: StrictBool = False
    can_escalate: StrictBool = False


class RunSpec(StrictModel):
    spec_id: Identifier
    workspace_id: Identifier
    session_id: Identifier
    snapshot_id: Identifier
    goal: Identifier
    preset: RunPreset
    nodes: list[AgentNode] = Field(min_length=1)
    edges: list[dict[str, str]]
    global_budget: dict[str, int]
    permission_mode: Identifier
    approval_gates: list[str]
    knowledge_policy: dict[str, str]
    frozen_at: datetime | None = None

    @model_validator(mode="after")
    def validate_node_identity(self) -> RunSpec:
        identifiers = [node.node_id for node in self.nodes]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("node_id values must be unique")
        known_nodes = set(identifiers)
        for edge in self.edges:
            if edge.get("from") not in known_nodes or edge.get("to") not in known_nodes:
                raise ValueError("edge endpoints must reference declared nodes")
        for node in self.nodes:
            if any(dependency not in known_nodes for dependency in node.depends_on):
                raise ValueError("depends_on must reference declared nodes")
        for gate in self.approval_gates:
            gate_node = next((node for node in self.nodes if node.node_id == gate), None)
            if gate_node is None or not gate_node.human_gate:
                raise ValueError("approval_gates must reference human_gate nodes")
        if any(node.role == "applier" for node in self.nodes) and not self.approval_gates:
            raise ValueError("applier nodes require approval_gates")
        return self


class NodeResult(StrictModel):
    node_id: Identifier
    instance_id: Identifier
    run_id: Identifier
    status: NodeStatus
    output: dict[str, JsonValue] = Field(default_factory=dict)
    citations: list[CitationRef] = Field(default_factory=list)
    evidence_pack_ids: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    usage: dict[str, int] = Field(default_factory=dict)
    started_at: datetime
    finished_at: datetime
    policy_id: Identifier
    error: dict[str, str] | None = None

    @model_validator(mode="after")
    def validate_result_closure(self) -> NodeResult:
        if self.finished_at < self.started_at:
            raise ValueError("finished_at must not precede started_at")
        if self.status in {
            NodeStatus.FAILED,
            NodeStatus.CANCELLED,
            NodeStatus.SUPERSEDED,
        } and not (self.error or self.artifacts):
            raise ValueError("terminal result requires error or artifact evidence")
        return self


class ToolEffect(StrictModel):
    read_only: StrictBool
    side_effect_scope: SideEffectScope
    needs_approval: StrictBool
    network: NetworkPolicy
    executable: StrictBool
    enforcement: Enforcement

    @model_validator(mode="after")
    def validate_read_only_scope(self) -> ToolEffect:
        if self.read_only and self.side_effect_scope != SideEffectScope.NONE:
            raise ValueError("read_only tool effects must use side_effect_scope=none")
        if not self.read_only and not self.needs_approval:
            raise ValueError("non-read_only tool effects require needs_approval")
        if self.executable and self.enforcement == Enforcement.NOT_APPLICABLE:
            raise ValueError("executable tool effects must declare enforcement")
        if self.executable and not self.needs_approval:
            raise ValueError("executable tool effects require needs_approval")
        return self


class ResourceLimits(StrictModel):
    cpu: int = Field(default=1, ge=1)
    memory_mb: int = Field(default=512, ge=64)
    timeout_seconds: int = Field(default=120, ge=1)
    max_output_bytes: int = Field(default=65536, ge=1024)
    max_processes: int = Field(default=128, ge=1)


class ExecutionPolicy(StrictModel):
    policy_id: Identifier
    profile: Literal["read_only", "test", "workspace_write", "apply"]
    fs_roots: tuple[str, ...]
    write_roots: tuple[str, ...]
    network: NetworkPolicy
    exec_allowlist: tuple[str, ...]
    env_allowlist: tuple[str, ...]
    approval: ApprovalMode
    preapproval_id: Identifier | None = None
    resources: ResourceLimits
    enforcement: Enforcement

    @model_validator(mode="after")
    def validate_policy_shape(self) -> ExecutionPolicy:
        if self.approval == ApprovalMode.PREAPPROVED and not self.preapproval_id:
            raise ValueError("preapproved policy requires preapproval_id")
        if self.approval != ApprovalMode.PREAPPROVED and self.preapproval_id:
            raise ValueError("preapproval_id requires approval=preapproved")
        if self.profile == "read_only" and self.write_roots:
            raise ValueError("read_only policy must not declare write_roots")
        if self.profile in {"workspace_write", "apply"} and self.approval != ApprovalMode.ASK:
            raise ValueError("workspace_write and apply policies require approval=ask")
        if self.profile == "test" and self.approval == ApprovalMode.PREAPPROVED:
            raise ValueError("test policy must not use implicit preapproval")
        if self.profile == "apply" and self.enforcement == Enforcement.NOT_APPLICABLE:
            raise ValueError("apply policy requires explicit enforcement")
        if self.enforcement == Enforcement.NOT_APPLICABLE and self.exec_allowlist:
            raise ValueError("exec allowlist requires explicit enforcement")
        if self.enforcement == Enforcement.PARTIAL and self.profile in {
            "workspace_write",
            "apply",
        }:
            raise ValueError("high-risk policy must not use partial enforcement")
        if self.approval == ApprovalMode.DENY and self.exec_allowlist:
            raise ValueError("deny policy must not declare exec_allowlist")
        if self.enforcement == Enforcement.PARTIAL and self.approval == ApprovalMode.NEVER:
            raise ValueError("partial enforcement requires explicit approval or preapproval")
        return self


class ApprovalRequest(StrictModel):
    request_id: Identifier
    stream_id: Identifier
    kind: Literal["tool", "plan", "diff", "question", "escalation"]
    status: ApprovalStatus = ApprovalStatus.PENDING
    asked_seq: int = Field(ge=1)
    decided_seq: int | None = Field(default=None, ge=1)
    expires_at: datetime | None = None
    policy_id: Identifier
    description: str = ""

    @model_validator(mode="after")
    def validate_decision_state(self) -> ApprovalRequest:
        if self.status is ApprovalStatus.DECIDED and self.decided_seq is None:
            raise ValueError("decided requests require decided_seq")
        if self.status is ApprovalStatus.PENDING and self.decided_seq is not None:
            raise ValueError("pending requests must not declare decided_seq")
        return self


class ApprovalDecision(StrictModel):
    request_id: Identifier
    outcome: ApprovalOutcome
    decided_seq: int = Field(ge=1)
    actor: Actor
    reason: str = ""
    decided_at: datetime

    @property
    def allows_execution(self) -> bool:
        return self.outcome is ApprovalOutcome.ALLOWED_ONCE

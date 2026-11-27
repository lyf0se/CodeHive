"""Harness v2 H1 · 知识库不变量的纯 harness 层切片（K1–K7）。

本模块只实现纯函数 / 纯内存状态机：

- 不接数据库、不接 LLM/embedding、不写任何真实文件/目录、不发网络请求；
- 只产出 / 校验 H0 ``contracts.py`` 的契约对象，或 ``LedgerEvent`` 形状的事件 envelope；
- 复用 ``app.harness.knowledge`` 的现有函数（import，不修改它）。

真实组件边界（详见 docs/30，本刀不声称 Phase 完成）：

- K1/K4 ``SnapshotRegistry`` 是纯内存策略状态机，未接入真实索引器 / 活动快照存储。
- K3 ``verify_answer`` 只是把 kb 层纯函数 ``verify_answer_refs`` 的结果结构化，未接 ``kb.verify`` 服务。
- K5/K7 的 ``LedgerEvent`` 只构造对象、不写库；真实写入依赖 H2 repository 层，尚未落地。
- K6 只做策略判定；真实 ``PatchOverlay`` / ``TestSandbox`` 属于 H3。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import (
    Actor,
    CitationRef,
    EvidenceItem,
    EvidencePack,
    LedgerEvent,
    QueryPlan,
    StreamKind,
)
from app.harness.knowledge import approximate_tokens, verify_answer_refs

# ---------------------------------------------------------------------------
# 公共小工具
# ---------------------------------------------------------------------------


def _now() -> datetime:
    """带 UTC 时区的当前时间，保证所有 LedgerEvent.created_at 时区感知。"""
    return datetime.now(UTC)


def _new_event_id() -> str:
    return f"evt-{uuid.uuid4().hex}"


def _attr(obj: Any, name: str) -> Any:
    return getattr(obj, name, None)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


# ---------------------------------------------------------------------------
# K1 / K4: SnapshotRegistry（纯内存状态机）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QueryGuardResult:
    allowed: bool
    cross_generation: bool
    active_snapshot_id: str | None
    plan_snapshot_id: str
    freshness: str
    index_degraded: bool
    reason: str
    warnings: tuple[str, ...] = ()


class SnapshotRegistry:
    """一个查询只绑定一个活动 ``snapshot_id`` 的纯内存状态机。

    - ``stage`` 只登记候选代，不切换活动快照；
    - ``publish``（索引成功）才切换活动快照并恢复健康状态；
    - ``index_failed``（索引失败）不切换，保留旧活动快照并显式标记 stale / degraded；
    - ``guard_query`` 在 ``freshness="strict"`` 下拒绝绑定到非活动快照或跨代召回，
      并显式标记 ``cross_generation``；best_effort 放行但同样标记。
    """

    def __init__(self, active_snapshot_id: str | None = None) -> None:
        if active_snapshot_id is not None and not str(active_snapshot_id).strip():
            raise ValueError("active_snapshot_id must be non-empty")
        self._active: str | None = active_snapshot_id
        self._candidate: str | None = None
        self._index_healthy: bool = active_snapshot_id is not None
        self._failed_snapshot_ids: list[str] = []
        self._published: list[str] = [] if active_snapshot_id is None else [active_snapshot_id]

    @property
    def active_snapshot_id(self) -> str | None:
        return self._active

    @property
    def candidate_snapshot_id(self) -> str | None:
        return self._candidate

    @property
    def index_healthy(self) -> bool:
        return self._index_healthy

    @property
    def stale(self) -> bool:
        return not self._index_healthy

    @property
    def failed_snapshot_ids(self) -> tuple[str, ...]:
        return tuple(self._failed_snapshot_ids)

    @property
    def published_snapshot_ids(self) -> tuple[str, ...]:
        return tuple(self._published)

    @staticmethod
    def _require_id(snapshot_id: str) -> str:
        if not isinstance(snapshot_id, str) or not snapshot_id.strip():
            raise ValueError("snapshot_id must be a non-empty string")
        return snapshot_id

    def stage(self, snapshot_id: str) -> str:
        """开始索引新一代（尚未成功）；活动快照保持不变。"""
        self._candidate = self._require_id(snapshot_id)
        return self._candidate

    def publish(self, snapshot_id: str) -> str:
        """索引成功：切换活动快照，恢复健康状态，清除对应候选。"""
        new_active = self._require_id(snapshot_id)
        self._active = new_active
        if self._candidate == new_active:
            self._candidate = None
        self._index_healthy = True
        self._published.append(new_active)
        return new_active

    def index_failed(self, snapshot_id: str | None = None) -> str | None:
        """索引失败：不切换活动快照，显式标记失败 / stale，旧快照继续可用。"""
        failed = snapshot_id if snapshot_id is not None else self._candidate
        self._candidate = None
        self._index_healthy = False
        if failed is not None and str(failed).strip():
            self._failed_snapshot_ids.append(str(failed))
        return self._active

    def guard_query(
        self,
        plan: QueryPlan,
        *,
        recall_snapshot_ids: Sequence[str] | None = None,
    ) -> QueryGuardResult:
        active = self._active
        plan_snapshot = plan.snapshot_id
        recalls = set(recall_snapshot_ids or ())
        bound_to_inactive = plan_snapshot != active
        recall_from_inactive = any(snapshot != active for snapshot in recalls)
        cross_generation = bound_to_inactive or recall_from_inactive or len(recalls) > 1
        degraded = not self._index_healthy
        warnings: list[str] = []
        if degraded:
            warnings.append("index degraded: serving stale active snapshot (index_failed)")
        if cross_generation:
            warnings.append(
                "cross-generation recall detected: plan/recall references non-active snapshot"
            )
        allowed = True
        reason = "query bound to the active snapshot"
        if plan.freshness == "strict":
            if active is None:
                allowed = False
                reason = "strict freshness requires an active snapshot"
            elif cross_generation:
                allowed = False
                reason = "strict freshness rejects non-active or cross-generation recall"
            elif degraded:
                reason = "strict query served by stale-but-active snapshot (degraded index)"
        else:  # best_effort
            if cross_generation:
                reason = "best_effort allows non-active recall but marks cross_generation"
        return QueryGuardResult(
            allowed=allowed,
            cross_generation=cross_generation,
            active_snapshot_id=active,
            plan_snapshot_id=plan_snapshot,
            freshness=plan.freshness,
            index_degraded=degraded,
            reason=reason,
            warnings=tuple(warnings),
        )


# ---------------------------------------------------------------------------
# K2: validate_model_ready
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Rejection:
    evidence_id: str
    missing: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class ModelReadyResult:
    """合规 items 才进入 ``ready_items``（模型上下文），其余进入 ``rejected``。"""

    ready_items: tuple[EvidenceItem, ...]
    rejected: tuple[Rejection, ...]

    @property
    def ok(self) -> bool:
        return not self.rejected

    def raise_if_rejected(self) -> ModelReadyResult:
        if self.rejected:
            details = "; ".join(
                f"{r.evidence_id}: missing {list(r.missing)}" for r in self.rejected
            )
            raise ValueError(f"evidence items not model-ready: {details}")
        return self


def _missing_fields(item: EvidenceItem) -> list[str]:
    citation = _attr(item, "citation")
    missing: list[str] = []
    if not _is_nonempty_str(_attr(citation, "path")):
        missing.append("path")
    start_line = _attr(citation, "start_line")
    end_line = _attr(citation, "end_line")
    if not _is_positive_int(start_line):
        missing.append("start_line")
    if not _is_positive_int(end_line) or (_is_positive_int(start_line) and end_line < start_line):
        missing.append("end_line")
    if not _is_nonempty_str(_attr(citation, "artifact_hash")):
        missing.append("artifact_hash")
    if not _is_nonempty_str(_attr(item, "content_hash")):
        missing.append("content_hash")
    provenance = _attr(item, "provenance")
    if not isinstance(provenance, Mapping) or not provenance:
        missing.append("provenance")
    return missing


def validate_model_ready(pack: EvidencePack) -> ModelReadyResult:
    """逐项校验 EvidenceItem 的 path / line / hash / provenance。

    缺任一项即拒绝：该 item 不进入 ``ready_items``（模型上下文），并记录明确原因。
    """
    ready: list[EvidenceItem] = []
    rejected: list[Rejection] = []
    for index, item in enumerate(pack.items, start=1):
        missing = _missing_fields(item)
        evidence_id = str(_attr(item, "evidence_id") or f"#{index}")
        if missing:
            rejected.append(
                Rejection(
                    evidence_id=evidence_id,
                    missing=tuple(missing),
                    reason="missing required evidence field(s): " + ", ".join(missing),
                )
            )
        else:
            ready.append(item)
    return ModelReadyResult(ready_items=tuple(ready), rejected=tuple(rejected))


def ensure_model_ready(pack: EvidencePack) -> ModelReadyResult:
    """严格入口：任何 item 不合规即抛 ``ValueError``。"""
    return validate_model_ready(pack).raise_if_rejected()


# ---------------------------------------------------------------------------
# K3: verify_answer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AnswerVerification:
    verified: tuple[CitationRef, ...]
    unverified: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.unverified


def verify_answer(answer: str, pack: EvidencePack) -> AnswerVerification:
    """包装 kb 层纯函数 ``verify_answer_refs``，显式暴露 unverified 与 warnings。

    ``verified`` 为 ``CitationRef`` 列表；任何 unverified 都不会被静默丢弃。
    """
    verified, unverified = verify_answer_refs(answer, pack)
    warnings: list[str] = []
    if unverified:
        warnings.append(
            f"{len(unverified)} unverified reference(s) present; "
            "not proven by kb.verify and must stay visible"
        )
    if pack.unverified_refs:
        warnings.append(f"pack carries {len(pack.unverified_refs)} pre-existing unverified_refs")
    if pack.injection_warnings:
        warnings.append(f"pack carries {len(pack.injection_warnings)} injection_warnings")
    return AnswerVerification(
        verified=tuple(verified),
        unverified=tuple(unverified),
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# K5: detect_source_drift + guard_evidence_pack
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SourceFingerprint:
    """运行前 / 运行后的源码摘要：git_head + 文件 hash + 快照代。"""

    snapshot_id: str
    git_head: str
    file_hashes: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DriftReport:
    before: SourceFingerprint
    after: SourceFingerprint
    git_head_changed: bool
    snapshot_changed: bool
    changed_files: tuple[str, ...]

    @property
    def drifted(self) -> bool:
        return self.git_head_changed or self.snapshot_changed or bool(self.changed_files)


def compare_fingerprints(before: SourceFingerprint, after: SourceFingerprint) -> DriftReport:
    paths = sorted(set(before.file_hashes) | set(after.file_hashes))
    changed = tuple(
        path for path in paths if before.file_hashes.get(path) != after.file_hashes.get(path)
    )
    return DriftReport(
        before=before,
        after=after,
        git_head_changed=before.git_head != after.git_head,
        snapshot_changed=before.snapshot_id != after.snapshot_id,
        changed_files=changed,
    )


def _stale_event(
    report: DriftReport,
    *,
    event_id: str,
    stream_id: str,
    workspace_id: str,
    seq: int,
    created_at: datetime,
) -> LedgerEvent:
    payload: dict[str, Any] = {
        "event": "knowledge/stale",
        "reason": "source changed while evidence in use; old EvidencePack must not be reused",
        "before": {
            "snapshot_id": report.before.snapshot_id,
            "git_head": report.before.git_head,
            "file_hashes": dict(report.before.file_hashes),
        },
        "after": {
            "snapshot_id": report.after.snapshot_id,
            "git_head": report.after.git_head,
            "file_hashes": dict(report.after.file_hashes),
        },
        "git_head_changed": report.git_head_changed,
        "snapshot_changed": report.snapshot_changed,
        "changed_files": list(report.changed_files),
        "drift_count": len(report.changed_files),
    }
    return LedgerEvent.model_validate(
        {
            "event_id": event_id,
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": seq,
            "type": "knowledge/stale",
            "actor": Actor.SYSTEM,
            "workspace_id": workspace_id,
            "snapshot_id": report.before.snapshot_id,
            "policy_id": None,
            "model_visible": False,
            "payload": payload,
            "causation_id": None,
            "correlation_id": None,
            "created_at": created_at,
        }
    )


def detect_source_drift(
    before: SourceFingerprint,
    after: SourceFingerprint,
    *,
    event_id: str | None = None,
    stream_id: str = "knowledge",
    workspace_id: str = "workspace",
    seq: int = 1,
    created_at: datetime | None = None,
) -> LedgerEvent | None:
    """比较 before/after 摘要；有漂移则产出 ``knowledge/stale`` LedgerEvent，否则 ``None``。

    只构造对象、不写库（K5 事件形状级验证）。
    """
    report = compare_fingerprints(before, after)
    if not report.drifted:
        return None
    return _stale_event(
        report,
        event_id=event_id or _new_event_id(),
        stream_id=stream_id,
        workspace_id=workspace_id,
        seq=seq,
        created_at=created_at or _now(),
    )


@dataclass(frozen=True)
class EvidenceGuardResult:
    allowed: bool
    pack: EvidencePack | None
    stale_event: LedgerEvent | None
    reason: str
    warnings: tuple[str, ...] = ()


def guard_evidence_pack(
    pack: EvidencePack,
    before: SourceFingerprint,
    after: SourceFingerprint,
    **event_kwargs: Any,
) -> EvidenceGuardResult:
    """检测到 stale 时拒绝复用旧 EvidencePack（K5）。

    ``event_kwargs`` 透传给 ``detect_source_drift``，用于指定 event_id 等 envelope 字段。
    """
    stale_event = detect_source_drift(before, after, **event_kwargs)
    if stale_event is not None:
        return EvidenceGuardResult(
            allowed=False,
            pack=None,
            stale_event=stale_event,
            reason="source drift detected; old EvidencePack must not be reused",
            warnings=("knowledge/stale emitted; do not reuse stale evidence",),
        )
    return EvidenceGuardResult(
        allowed=True,
        pack=pack,
        stale_event=None,
        reason="no source drift; EvidencePack may be reused",
        warnings=(),
    )


# ---------------------------------------------------------------------------
# K6: validate_test_target（策略层判定，不创建 overlay、不执行测试）
# ---------------------------------------------------------------------------

PATCH_OVERLAY_TARGET = "patch_overlay"
_DENIED_TARGET_TOKENS = frozenset(
    {"workspace", "worktree", "real", "repo", "source", "checkout", "cwd", "root", "host"}
)


@dataclass(frozen=True)
class TestTargetDecision:
    # pytest 会把以 Test 开头的名字当作测试类收集；这是决策数据结构，不是测试类。
    __test__ = False

    allowed: bool
    target: str
    mode: str
    reason: str
    warnings: tuple[str, ...] = ()


def _looks_like_path(target: str) -> bool:
    lowered = target.lower()
    return (
        "/" in target
        or "\\" in target
        or ":" in target
        or target.startswith(".")
        or lowered.startswith("file:")
        or (len(target) >= 2 and target[1] == ":")
    )


def validate_test_target(
    target: str,
    *,
    workspace_root: str | None = None,
) -> TestTargetDecision:
    """只允许 ``patch_overlay`` 作为测试执行目标，拒绝真实 workspace / 工作区路径。

    这是策略层判定；真实 ``PatchOverlay`` / ``TestSandbox`` 属于 H3，本刀不创建任何
    overlay、不写真实工作区、不执行测试。
    """
    raw = target if isinstance(target, str) else ""
    normalized = raw.strip()
    if not normalized:
        return TestTargetDecision(False, raw, "rejected", "empty test target", ())
    root_prefix = str(workspace_root).strip() if workspace_root else ""
    if normalized != PATCH_OVERLAY_TARGET:
        reasons = ["only 'patch_overlay' is an allowed test execution target"]
        if _looks_like_path(normalized):
            reasons.append("target looks like a real workspace path")
        if normalized.lower() in _DENIED_TARGET_TOKENS:
            reasons.append("target names a real workspace/worktree")
        if root_prefix and normalized.startswith(root_prefix):
            reasons.append("target resolves under workspace_root")
        return TestTargetDecision(False, raw, "rejected", "; ".join(reasons), ())
    if root_prefix and normalized.startswith(root_prefix):
        return TestTargetDecision(
            False, raw, "rejected", "target resolves under workspace_root", ()
        )
    return TestTargetDecision(
        True,
        normalized,
        PATCH_OVERLAY_TARGET,
        "test execution target is an in-memory PatchOverlay policy target",
        (),
    )


def ensure_test_target(target: str, *, workspace_root: str | None = None) -> TestTargetDecision:
    """严格入口：非 ``patch_overlay`` 目标即抛 ``ValueError``。"""
    decision = validate_test_target(target, workspace_root=workspace_root)
    if not decision.allowed:
        raise ValueError(f"invalid test target {target!r}: {decision.reason}")
    return decision


# ---------------------------------------------------------------------------
# K7: build_evidence_ledger_entry
# ---------------------------------------------------------------------------


def build_evidence_ledger_entry(
    pack: EvidencePack,
    plan: QueryPlan,
    *,
    model: str,
    index_version: str,
    event_id: str | None = None,
    stream_id: str = "evidence",
    workspace_id: str = "workspace",
    seq: int = 1,
    created_at: datetime | None = None,
) -> LedgerEvent:
    """把 ``EvidencePack`` + 生成它的 ``QueryPlan`` + model + index_version 组装成 envelope。

    ``payload`` 含 ``pack_id`` / ``query_id`` / ``snapshot_id`` / ``model`` /
    ``index_version`` 与内容哈希引用；只构造对象、不写库（K7 事件形状级验证）。
    """
    if plan.query_id != pack.query_id:
        raise ValueError("QueryPlan.query_id must match EvidencePack.query_id (generating plan)")
    if plan.snapshot_id != pack.snapshot_id:
        raise ValueError("QueryPlan.snapshot_id must match EvidencePack.snapshot_id")
    content_hashes = [item.content_hash for item in pack.items]
    artifact_hashes = [item.citation.artifact_hash for item in pack.items]
    pack_hash = hashlib.sha256("".join(sorted(content_hashes)).encode("utf-8")).hexdigest()
    context_tokens = sum(approximate_tokens(item.text) for item in pack.items)
    payload: dict[str, Any] = {
        "event": "evidence/pack_recorded",
        "pack_id": pack.pack_id,
        "query_id": pack.query_id,
        "snapshot_id": pack.snapshot_id,
        "model": model,
        "index_version": index_version,
        "plan": {
            "query_id": plan.query_id,
            "intent": plan.intent.value,
            "snapshot_id": plan.snapshot_id,
            "freshness": plan.freshness,
            "terms": list(plan.terms),
            "channels": list(plan.channels),
        },
        "content_hashes": content_hashes,
        "artifact_hashes": artifact_hashes,
        "pack_content_hash": pack_hash,
        "item_count": len(pack.items),
        "token_estimate": pack.token_estimate,
        "context_token_estimate": context_tokens,
    }
    return LedgerEvent.model_validate(
        {
            "event_id": event_id or _new_event_id(),
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": seq,
            "type": "evidence/pack_recorded",
            "actor": Actor.SYSTEM,
            "workspace_id": workspace_id,
            "snapshot_id": pack.snapshot_id,
            "policy_id": None,
            "model_visible": True,
            "payload": payload,
            "causation_id": None,
            "correlation_id": None,
            "created_at": created_at or _now(),
        }
    )

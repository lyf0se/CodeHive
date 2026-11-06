"""Harness v2 H4 #3 · v1 四臂**管级可比性** harness（plumbing comparability）。

本模块把 v1 benchmark 的四臂（``single`` / ``direct`` / ``fixed`` /
``supervisor``，权威口径见 ``tests/fixtures/harness_v2/run_v1_presets.json`` 的
``v1_benchmark_arm``）放进**同一条 v2 执行链**：

``map_agent_mode → build_run_spec → compile_spec → run_graph_with_providers``

并汇总可比较的**结构性指标**：节点数、各节点状态、run 终态、时长、preset、
``spec_hash``。``compare_arms`` 只据此给出「四臂是否可比」的结论。

边界（必须与 docs/25 §11.1 I12 一起读）：

- 本仓**没有真实 LLM / 向量索引**：本模块只能证明四臂在同一 harness 下
  「可编译、可运行、可记录、可比较结构性指标」，**不能**产出召回质量
  （mrr / top1）对比。真实质量对比必须在具备索引与 LLM 的外部环境重跑；
- 因此写入 ``benchmark_runs_v2`` 的 ``metrics`` **不写 mrr / top1**（留空，
  不伪造质量指标），只写节点数、时长、各节点状态、是否结算成功，并以
  ``quality_metrics_available=0`` 显式标注；
- **只写 ``benchmark_runs_v2``**（``harness_version="v2"``），本模块不 import
  旧表 ``app.models.benchmark``，对旧 ``benchmark_runs`` 零写（I12：旧表
  「行数不变」由测试侧的只读 ``count`` 前后快照自证）；
- 默认注册表用 :func:`app.harness.real_handlers.build_real_registry`（真实
  handler 适配层：coder 无索引时 fail-closed 降级为「无证据」，tester 只跑
  无副作用命令）；调用方可注入任意 :class:`NodeProviderRegistry`（测试用
  占位注册表保证确定性）；
- 记录**幂等**：``run_uid = v2-<arm>-<case>-<spec_hash>`` 由 case / arm /
  spec 决定；同一 case 重复跑不新增行、不覆盖既有行。``run_id`` 是执行身份、
  **不进入 RunSpec**，因此重跑同一 case（哪怕 ``run_id`` 不同）仍命中同一
  ``run_uid``（见 :func:`run_arm_benchmark` 的 ``spec_id`` 派生口径）。
"""

from __future__ import annotations

import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.benchmark_v2 import (
    HARNESS_VERSION_V2,
    BenchmarkV2Store,
    derive_run_uid,
)
from app.harness.graph_compiler import (
    CompiledGraph,
    GraphCompilationError,
    compile_spec,
    spec_hash,
)
from app.harness.node_providers import NodeProviderRegistry, run_graph_with_providers
from app.harness.presets import build_run_spec, map_agent_mode
from app.harness.real_handlers import build_real_registry
from app.harness.run_engine import RunSettlement

#: v1 benchmark 四臂，顺序即 ``run_v1_presets.json`` 的声明顺序。
#: 该常量必须与 fixture 的 ``v1_benchmark_arm=true`` 条目一致（测试守护漂移）。
ARMS: tuple[str, ...] = ("single", "direct", "fixed", "supervisor")

#: 四臂共用同一占位执行策略 id（与 ``presets._EXECUTION_POLICY_PLACEHOLDER`` 同口径）。
_POLICY_ID = "policy-chat"

#: ``run_all_arms`` 未显式提供 workspace 时的默认身份。
_DEFAULT_WORKSPACE_ID = "benchmark-workspace"

#: 写入 ``benchmark_runs_v2.notes`` 的局限声明（避免与真实质量结果混淆）。
_RECORD_NOTES = (
    "plumbing comparability only: no real LLM / vector index in this repo; "
    "mrr/top1 intentionally unset"
)

#: 引擎 journal 事件 → 节点状态（只取以节点为粒度、语义唯一的终态/中间态事件）。
_JOURNAL_NODE_STATUS: dict[str, str] = {
    "node/started": "running",
    "node/retry": "running",
    "node/completed": "completed",
    "node/failed": "failed",
    "node/cancelled": "cancelled",
    "node/blocked": "blocked",
    "node/superseded": "superseded",
    "escalation/raised": "needs_human",
    "approval/asked": "needs_human",
}


async def run_arm_benchmark(
    arm: str,
    *,
    case_id: str,
    goal: str,
    run_id: str,
    workspace_id: str,
    registry: NodeProviderRegistry | None = None,
    store: BenchmarkV2Store | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """跑一条臂并返回结构化指标 dict。

    流程：

    1. ``map_agent_mode(arm)`` → ``build_run_spec`` → ``compile_spec`` →
       ``run_graph_with_providers``（默认注册表 ``build_real_registry()``，
       可用 ``registry`` 覆盖）；
    2. 汇总 ``node_count`` / ``status`` / ``duration_ms`` / ``preset`` /
       ``spec_hash`` / ``node_statuses`` 等结构性指标；
    3. 注入 ``store`` + ``session`` 时调用 :meth:`BenchmarkV2Store.record_v2_run`
       （``harness_version="v2"``、``arm``、``case_id``、``metrics``），
       同一 ``run_uid`` 幂等、不覆盖既有行；
    4. 返回指标 dict（含 ``recorded`` / ``run_uid``）。

    ``spec_id`` 由 ``(arm, case_id)`` 确定性派生（``benchmark-<arm>-<case>``），
    ``run_id`` 只做非空校验、不进入 ``RunSpec``：因此同一 case 重复执行会
    复算出同一 ``spec_hash`` / ``run_uid``，记录侧自然幂等。不同 ``workspace_id``
    会进入 ``RunSpec``，从而得到不同 ``spec_hash``。

    **不写 mrr / top1**：本仓无真实索引与 LLM，质量指标为 0 时也不能伪造；
    记录里以 ``quality_metrics_available=0.0`` 标注本次仅结构性指标。

    编译失败不抛出：返回 ``compiled=False`` / ``status="failed"`` /
    ``failure_kind="compile_error"`` 的结构化结果，交由 :func:`compare_arms`
    判为不可比。未知 ``arm`` 仍按 ``map_agent_mode`` 抛 ``ValueError``（输入
    错误，不是 benchmark 结果）。

    ``store`` 与 ``session`` 必须同时注入（只给其一抛 ``ValueError``）：
    记录写出由 ``store`` 自身绑定的会话完成，本模块**不 commit**，事务边界由
    调用方控制；``session`` 仅用于确认调用方提供了记录事务边界。
    """

    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError("case_id must be a non-empty identifier")
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace_id must be a non-empty identifier")
    if registry is not None and not isinstance(registry, NodeProviderRegistry):
        raise TypeError("registry must be a NodeProviderRegistry or None")
    if store is not None and not isinstance(store, BenchmarkV2Store):
        raise TypeError("store must be a BenchmarkV2Store or None")
    if (store is None) != (session is None):
        raise ValueError("store and session must be injected together")

    mapping = map_agent_mode(arm, workspace_id=workspace_id)
    canonical = mapping.agent_mode
    spec_id = f"benchmark-{canonical}-{case_id}"
    spec = build_run_spec(mapping, spec_id=spec_id, run_id=run_id, goal=goal)

    try:
        graph = compile_spec(spec)
    except GraphCompilationError as exc:
        hash_value = spec_hash(spec)
        return {
            "arm": canonical,
            "case_id": case_id,
            "run_id": run_id,
            "spec_id": spec_id,
            "compiled": False,
            "status": "failed",
            "failure_kind": "compile_error",
            "error": str(exc),
            "node_count": 0,
            "node_statuses": {},
            "duration_ms": 0.0,
            "preset": str(spec.preset.value),
            "spec_hash": hash_value,
            "harness_version": HARNESS_VERSION_V2,
            "run_uid": derive_run_uid(canonical, case_id, hash_value),
            "recorded": False,
            "metrics": {},
        }

    active_registry = registry if registry is not None else build_real_registry()
    started = time.perf_counter()
    settlement = await run_graph_with_providers(
        graph,
        run_id=run_id,
        workspace_id=workspace_id,
        snapshot_id=spec.snapshot_id,
        policy_id=_POLICY_ID,
        registry=active_registry,
        inputs={"goal": goal},
    )
    duration_ms = round((time.perf_counter() - started) * 1000.0, 3)

    node_statuses = _node_statuses(graph, settlement)
    metrics = _structural_metrics(node_statuses, duration_ms, settlement.status)
    run_uid = derive_run_uid(canonical, case_id, graph.hash)
    recorded = False
    if store is not None and session is not None:
        row = await store.record_v2_run(
            agent_mode=canonical,
            case_id=case_id,
            spec=spec,
            spec_id=spec_id,
            metrics=metrics,
            policy_id=_POLICY_ID,
            notes=_RECORD_NOTES,
        )
        recorded = True
        run_uid = row["run_uid"]

    return {
        "arm": canonical,
        "case_id": case_id,
        "run_id": run_id,
        "spec_id": spec_id,
        "compiled": True,
        "status": settlement.status,
        "failure_kind": settlement.failure_kind,
        "node_count": len(graph.nodes),
        "node_statuses": node_statuses,
        "duration_ms": duration_ms,
        "preset": str(spec.preset.value),
        "spec_hash": graph.hash,
        "harness_version": HARNESS_VERSION_V2,
        "run_uid": run_uid,
        "recorded": recorded,
        "metrics": metrics,
        "journal_events": len(settlement.journal),
    }


async def run_all_arms(
    *, case_id: str, goal: str, **kwargs: Any
) -> dict[str, dict[str, Any]]:
    """四臂各跑一次，返回 ``{arm: metrics}``（保持 :data:`ARMS` 的声明顺序）。

    透传 ``registry`` / ``store`` / ``session`` 到 :func:`run_arm_benchmark`；
    可选 ``run_id_prefix``（默认 ``benchmark-<case_id>``，实际 run_id 为
    ``<prefix>-<arm>``）与 ``workspace_id``（默认
    ``benchmark-workspace``）。同一 case 重复调用会命中同样的 ``run_uid``，
    因此记录侧幂等。
    """

    run_id_prefix = kwargs.pop("run_id_prefix", None)
    workspace_id = kwargs.pop("workspace_id", _DEFAULT_WORKSPACE_ID)
    if run_id_prefix is None:
        prefix = f"benchmark-{case_id}"
    elif isinstance(run_id_prefix, str) and run_id_prefix.strip():
        prefix = run_id_prefix.strip()
    else:
        raise ValueError("run_id_prefix must be a non-empty identifier")

    results: dict[str, dict[str, Any]] = {}
    for arm in ARMS:
        results[arm] = await run_arm_benchmark(
            arm,
            case_id=case_id,
            goal=goal,
            run_id=f"{prefix}-{arm}",
            workspace_id=workspace_id,
            **kwargs,
        )
    return results


def compare_arms(results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """判定四臂是否**管级可比**，并给出结构表与不可比原因。

    返回结构::

        {"arms": [...], "comparable": bool, "checks": {...}, "table": [...],
         "reasons": [...]}

    ``checks``（全部为 ``True`` 且四臂齐全时 ``comparable=True``）：

    - ``same_harness_version``：每条结果都声明 ``harness_version="v2"``（I12）；
    - ``all_compiled``：每条结果都成功编译；
    - ``all_settled``：每条结果都结算为 ``completed``（失败/等待人类/取消都算
      未成功结算，因此不可比）；
    - ``distinct_spec_hashes``：**恰好四臂**齐全且 ``spec_hash`` 两两不同
      （同图同 hash 说明臂之间没有真正区分，比较无意义）。

    ``comparable`` 只表示「可以放在同一张表里比较结构性指标」，**不表示**
    召回质量可比（本仓无真实 LLM / 索引，见模块 docstring）。
    """

    ordered_arms = _ordered_arms(results)
    checks = {
        "same_harness_version": _same_harness_version(results),
        "all_compiled": _all_compiled(results),
        "all_settled": _all_settled(results),
        "distinct_spec_hashes": _distinct_spec_hashes(results, ordered_arms),
    }
    reasons = _reasons(results, ordered_arms, checks)
    return {
        "arms": list(ordered_arms),
        "comparable": bool(results) and all(checks.values()),
        "checks": checks,
        "table": [_table_row(arm, results[arm]) for arm in ordered_arms],
        "reasons": reasons,
    }


# --------------------------------------------------------------------- helpers


def _ordered_arms(results: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    """已知四臂按 :data:`ARMS` 顺序在前，未知键按字典序追加（便于诊断）。"""

    known = tuple(arm for arm in ARMS if arm in results)
    extra = tuple(sorted(arm for arm in results if arm not in ARMS))
    return known + extra


def _same_harness_version(results: dict[str, dict[str, Any]]) -> bool:
    return bool(results) and all(
        result.get("harness_version") == HARNESS_VERSION_V2
        for result in results.values()
    )


def _all_compiled(results: dict[str, dict[str, Any]]) -> bool:
    return bool(results) and all(
        result.get("compiled") is True for result in results.values()
    )


def _all_settled(results: dict[str, dict[str, Any]]) -> bool:
    return bool(results) and all(
        result.get("status") == "completed" for result in results.values()
    )


def _distinct_spec_hashes(
    results: dict[str, dict[str, Any]], ordered_arms: tuple[str, ...]
) -> bool:
    hashes = [results[arm].get("spec_hash") or "" for arm in ordered_arms]
    return ordered_arms == ARMS and all(hashes) and len(set(hashes)) == len(ARMS)


def _reasons(
    results: dict[str, dict[str, Any]],
    ordered_arms: tuple[str, ...],
    checks: dict[str, bool],
) -> list[str]:
    """把每个失败的 check 翻成一条可读原因（全部通过时返回空列表）。"""

    reasons: list[str] = []
    if not results:
        reasons.append("no arm results were provided")
        return reasons
    if not checks["same_harness_version"]:
        offenders = sorted(
            arm
            for arm, result in results.items()
            if result.get("harness_version") != HARNESS_VERSION_V2
        )
        reasons.append(f"harness_version is not 'v2' for arms: {offenders}")
    if not checks["all_compiled"]:
        offenders = sorted(
            arm for arm, result in results.items() if result.get("compiled") is not True
        )
        reasons.append(f"arm(s) did not compile: {offenders}")
    if not checks["all_settled"]:
        offenders = {
            arm: results[arm].get("status")
            for arm in sorted(results)
            if results[arm].get("status") != "completed"
        }
        reasons.append(f"arm(s) did not settle as completed: {offenders}")
    if not checks["distinct_spec_hashes"]:
        if ordered_arms != ARMS:
            reasons.append(
                f"expected all four v1 arms {list(ARMS)}, got {list(ordered_arms)}"
            )
        else:
            hashes = [results[arm].get("spec_hash") or "" for arm in ordered_arms]
            if not all(hashes):
                reasons.append("one or more arms reported an empty spec_hash")
            else:
                collisions: dict[str, list[str]] = {}
                for arm, digest in zip(ordered_arms, hashes, strict=True):
                    collisions.setdefault(digest, []).append(arm)
                duplicated = {
                    digest: arms
                    for digest, arms in collisions.items()
                    if len(arms) > 1
                }
                reasons.append(f"spec_hash collision across arms: {duplicated}")
    return reasons


def _table_row(arm: str, result: dict[str, Any]) -> dict[str, Any]:
    """比较表的单臂行（只放结构性字段，不放任何质量指标）。"""

    return {
        "arm": arm,
        "status": result.get("status"),
        "compiled": result.get("compiled"),
        "node_count": result.get("node_count"),
        "duration_ms": result.get("duration_ms"),
        "preset": result.get("preset"),
        "spec_hash": result.get("spec_hash"),
        "harness_version": result.get("harness_version"),
        "recorded": result.get("recorded", False),
        "failure_kind": result.get("failure_kind"),
    }


def _node_statuses(
    graph: CompiledGraph, settlement: RunSettlement
) -> dict[str, str]:
    """按编译图顺序给出每个节点的状态。

    来源两层：先按引擎 journal 的节点事件重建（含 ``blocked`` / ``pending``
    这类没有 ``NodeResult`` 的状态），再用 ``settlement.node_results`` 的终态
    覆盖（结果对象是权威值）。图中既无事件也无结果的节点记 ``pending``。
    """

    statuses: dict[str, str] = {}
    for entry in settlement.journal:
        mapped = _JOURNAL_NODE_STATUS.get(entry.type)
        if mapped is not None and entry.node_id is not None:
            statuses[entry.node_id] = mapped
    for result in settlement.node_results:
        statuses[result.node_id] = result.status.value
    return {
        node.node_id: statuses.get(node.node_id, "pending") for node in graph.nodes
    }


def _structural_metrics(
    node_statuses: dict[str, str], duration_ms: float, status: str
) -> dict[str, Any]:
    """写入 ``benchmark_runs_v2.metrics`` 的结构性指标（JSON 安全）。

    **不含 mrr / top1**：无真实索引/LLM，不伪造质量指标；用
    ``quality_metrics_available=0.0`` 明示本行只有结构性数据。
    """

    counts: dict[str, int] = {}
    for node_status in node_statuses.values():
        counts[node_status] = counts.get(node_status, 0) + 1
    return {
        "node_count": float(len(node_statuses)),
        "latency_ms": float(duration_ms),
        "settled": 1.0 if status == "completed" else 0.0,
        "completed_nodes": float(counts.get("completed", 0)),
        "failed_nodes": float(counts.get("failed", 0)),
        "blocked_nodes": float(counts.get("blocked", 0)),
        "node_statuses": dict(node_statuses),
        "quality_metrics_available": 0.0,
    }

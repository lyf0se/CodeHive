#!/usr/bin/env python3
"""Round 9 · 真实检索 benchmark（v2 分表记录）。

本脚本**不重写**指标实现：题目打分与聚合直接复用
:mod:`benchmarks.runner` 的 :func:`evaluate_item` / :func:`aggregate`
（docs/09 的口径：MRR = 第一个 gold 的排名倒数；Top-1 = 第一名是否 gold），
只是把数据来源从「运行中的后端 HTTP API」换成「进程内 ``hybrid_search`` +
开发库中已完成的索引快照」，并把结果写入 ``benchmark_runs_v2``
（``harness_version="v2"``，I12：旧表 ``benchmark_runs`` 零写）。

用法（工作目录不限；``uv run`` 在 ``backend/`` 下）::

    uv run python ../benchmarks/retrieval_v2.py \
        --label 2026-11-06-A-hybrid-v2-round9

输出：

- ``benchmarks/results/<label>/retrieval_v2_detail.csv`` 逐题明细；
- ``benchmarks/results/<label>/retrieval_v2_summary.json`` 汇总与运行环境；
- 终端打印分工作区/合计指标表，以及 v2 行与旧表行数快照。

边界：不修改既有 v1 结果 CSV（不调用 ``runner.upsert_summary``）；不改
``retrieval.py`` / ``index_service.py``；索引缺失或检索失败时非零退出，
**不伪造指标**。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _entry in (BACKEND_DIR, REPO_ROOT / "benchmarks"):
    _text = str(_entry)
    if _text not in sys.path:
        sys.path.insert(0, _text)

import runner  # noqa: E402  （路径注入必须先于导入）

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

DEFAULT_DATASET = REPO_ROOT / "benchmarks" / "datasets" / "retrieval.json"
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"
TIE_BREAK = "md5(content)"

#: 与 runner 明细 CSV 同列，便于 v1/v2 逐题对照。
DETAIL_FIELDS = [
    "id",
    "workspace",
    "language",
    "query",
    "gold_files",
    "gold_symbols",
    "top_paths",
    "top1",
    "recall_at_5",
    "recall_at_10",
    "hit_at_5",
    "hit_at_10",
    "first_gold_rank",
    "reciprocal_rank",
    "symbol_rank",
    "symbol_hit_at_10",
    "latency_ms",
    "error",
]


class BenchmarkError(RuntimeError):
    """可预期的评测前置条件不满足（缺工作区 / 缺索引 / 检索失败）。"""


def _norm_path(value: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(value))))


def _workspace_label(root_path: str) -> str:
    path = Path(root_path)
    return f"{path.parent.name}/{path.name}"


def score_item(item: dict[str, Any], hits: list[dict[str, Any]]) -> dict[str, Any]:
    """单题打分：直接复用 runner 的 docs/09 口径。"""

    return runner.evaluate_item(item, hits)


def build_detail_row(
    item: dict[str, Any],
    *,
    workspace: str,
    hits: list[dict[str, Any]],
    latency_ms: float,
    error: str = "",
) -> dict[str, Any]:
    """把一题的 hits 变成明细行（列与 v1 runner 完全一致）。"""

    metrics = score_item(item, hits)
    return {
        "id": item["id"],
        "workspace": workspace,
        "language": item.get("language", ""),
        "query": item["query"],
        "gold_files": ";".join(item.get("gold_files") or []),
        "gold_symbols": ";".join(item.get("gold_symbols") or []),
        "top_paths": ";".join(metrics["top_paths"]),
        "top1": int(metrics["top1"]),
        "recall_at_5": runner._fmt(metrics["recall_at_5"]),
        "recall_at_10": runner._fmt(metrics["recall_at_10"]),
        "hit_at_5": int(metrics["hit_at_5"]),
        "hit_at_10": int(metrics["hit_at_10"]),
        "first_gold_rank": metrics["first_gold_rank"] or "",
        "reciprocal_rank": runner._fmt(metrics["reciprocal_rank"]),
        "symbol_rank": metrics["symbol_rank"] or "",
        "symbol_hit_at_10": int(metrics["symbol_hit_at_10"]),
        "latency_ms": f"{latency_ms:.0f}",
        "error": error,
    }


def aggregate_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总：直接复用 runner.aggregate（同一指标定义，不另写一份）。"""

    return runner.aggregate(rows)


def summarize_by_workspace(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["workspace"], []).append(row)
    return {name: aggregate_rows(group) for name, group in sorted(groups.items())}


def metrics_for_v2(summary: dict[str, Any], *, top_k: int) -> dict[str, float]:
    """``benchmark_runs_v2.metrics`` 的数值视图（全部 float，JSON 安全）。"""

    return {
        "mrr": round(float(summary["mrr"]), 4),
        "top1": round(float(summary["top1"]), 4),
        "recall5": round(float(summary["recall_at_5"]), 4),
        "recall10": round(float(summary["recall_at_10"]), 4),
        "hit5": round(float(summary["hit_at_5"]), 4),
        "hit10": round(float(summary["hit_at_10"]), 4),
        "symbol_hit10": round(float(summary["symbol_hit_at_10"]), 4),
        "items": float(summary["items"]),
        "errors": float(summary["errors"]),
        "top_k": float(top_k),
        "latency_ms": round(float(summary["avg_latency_ms"]), 1),
        "quality_metrics_available": 1.0,
    }


def load_dataset(path: Path) -> dict[str, Any]:
    """读取评测集（不依赖 runner.load_json 的 SystemExit，便于被测试导入）。"""

    if not path.is_file():
        raise BenchmarkError(f"dataset not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BenchmarkError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise BenchmarkError(f"{path} must be an object with an 'items' array")
    return payload


async def load_workspace_map(session: Any) -> dict[str, Any]:
    """``{规范化 root_path: Workspace}``，供数据集 ``workspace`` 字段配对。"""

    from sqlalchemy import select

    from app.models.workspace import Workspace

    workspaces = (await session.scalars(select(Workspace))).all()
    return {_norm_path(workspace.root_path): workspace for workspace in workspaces}


def workspace_for_item(
    item: dict[str, Any], workspace_map: dict[str, Any]
) -> Any:
    raw = item.get("workspace")
    if not raw:
        raise BenchmarkError(f"item {item.get('id')} has no 'workspace' field")
    root = Path(raw)
    if not root.is_absolute():
        root = REPO_ROOT / root
    key = _norm_path(root)
    workspace = workspace_map.get(key)
    if workspace is None:
        known = "\n".join(f"  - {path}" for path in sorted(workspace_map))
        raise BenchmarkError(
            f"workspace is not registered: {root}\nregistered workspaces:\n{known}"
        )
    return workspace


async def index_job_for(session: Any, workspace: Any) -> Any:
    """取工作区当前活动索引；必须 ``completed``，否则不跑（不伪造）。"""

    from sqlalchemy import select

    from app.models.index import IndexJob

    job_id = workspace.active_index_job_id
    if job_id is None:
        raise BenchmarkError(
            f"workspace {workspace.root_path} has no active index; "
            "build it from the Workspaces page first"
        )
    job = await session.scalar(select(IndexJob).where(IndexJob.id == job_id))
    if job is None:
        raise BenchmarkError(
            f"active index job {job_id} of {workspace.root_path} is missing"
        )
    if job.status != "completed":
        raise BenchmarkError(
            f"active index job {job_id} of {workspace.root_path} is {job.status!r}, "
            "not completed"
        )
    return job


async def run_queries(
    session: Any,
    items: list[dict[str, Any]],
    *,
    top_k: int,
    mode: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """逐题调用 ``hybrid_search``，返回 (明细行, 工作区信息, 分工作区汇总)。"""

    from app.kb.retrieval import hybrid_search

    workspace_map = await load_workspace_map(session)
    index_cache: dict[str, Any] = {}
    workspace_info: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []

    for item in items:
        workspace = workspace_for_item(item, workspace_map)
        workspace_key = str(workspace.id)
        if workspace_key not in index_cache:
            job = await index_job_for(session, workspace)
            index_cache[workspace_key] = job
            workspace_info[_workspace_label(workspace.root_path)] = {
                "id": workspace_key,
                "root_path": workspace.root_path,
                "index_job_id": str(job.id),
                "chunk_count": job.chunk_count,
                "embedding_model": job.stats.get("embedding_model") if job.stats else None,
            }

        started = time.perf_counter()
        hits: list[dict[str, Any]] = []
        error = ""
        try:
            chunks = await hybrid_search(
                session,
                index_job_id=index_cache[workspace_key].id,
                query=item["query"],
                top_k=top_k,
                mode=mode,  # type: ignore[arg-type]
                rerank=False,
            )
            hits = [chunk.to_dict() for chunk in chunks]
        except Exception as exc:  # noqa: BLE001 - 单题失败要落明细，不掩盖
            error = f"{type(exc).__name__}: {exc}"
        latency_ms = (time.perf_counter() - started) * 1000.0
        rows.append(
            build_detail_row(
                item,
                workspace=_workspace_label(workspace.root_path),
                hits=hits,
                latency_ms=latency_ms,
                error=error,
            )
        )

    return rows, workspace_info, summarize_by_workspace(rows)


async def record_v2_run(
    session: Any,
    *,
    arm: str,
    case_id: str,
    workspace_id: str,
    summary: dict[str, Any],
    top_k: int,
    notes: str,
    policy_id: str = "policy-retrieval-benchmark",
) -> dict[str, Any]:
    """写 ``benchmark_runs_v2`` 并证明旧表 ``benchmark_runs`` 行数不变（I12）。"""

    from app.harness.benchmark_v2 import BenchmarkV2Store
    from app.harness.presets import build_run_spec, map_agent_mode

    store = BenchmarkV2Store(session)
    before_legacy = await store.count_legacy_runs()

    mapping = map_agent_mode(
        arm,
        workspace_id=workspace_id,
        snapshot_id=f"snapshot-{case_id}",
        session_id=f"session-{case_id}",
    )
    spec = build_run_spec(
        mapping,
        spec_id=f"benchmark-{mapping.agent_mode}-{case_id}",
        run_id=f"run-{case_id}",
        goal=f"retrieval benchmark {case_id} ({summary['items']} queries, top_k={top_k})",
    )
    metrics = metrics_for_v2(summary, top_k=top_k)
    row = await store.record_v2_run(
        agent_mode=arm,
        case_id=case_id,
        spec=spec,
        spec_id=spec.spec_id,
        metrics=metrics,
        policy_id=policy_id,
        notes=notes,
    )
    await session.commit()

    after_legacy = await store.count_legacy_runs()
    if after_legacy != before_legacy:
        raise BenchmarkError(
            "I12 violated: legacy benchmark_runs count changed "
            f"{before_legacy} -> {after_legacy}"
        )
    isolation_ok = await store.verify_isolation()
    return {
        "row": row,
        "legacy_before": before_legacy,
        "legacy_after": after_legacy,
        "isolation_ok": isolation_ok,
    }


def write_detail_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=DETAIL_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_summary_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def print_summary(
    label: str,
    mode: str,
    workspace_summary: dict[str, dict[str, Any]],
    summary: dict[str, Any],
) -> None:
    print(f"\n== retrieval benchmark: {label} (mode={mode}) ==")
    print("| 组 | 题数 | Recall@5 | Recall@10 | MRR | Top-1 |")
    print("|---|---:|---:|---:|---:|---:|")
    for name, group in workspace_summary.items():
        print(
            f"| {name} | {group['items']} | {_fmt(group['recall_at_5'])} | "
            f"{_fmt(group['recall_at_10'])} | {_fmt(group['mrr'])} | "
            f"{_fmt(group['top1'])} |"
        )
    print(
        f"| **合计** | {summary['items']} | {_fmt(summary['recall_at_5'])} | "
        f"{_fmt(summary['recall_at_10'])} | {_fmt(summary['mrr'])} | "
        f"{_fmt(summary['top1'])} |"
    )
    print(
        f"Hit@5={_fmt(summary['hit_at_5'])} Hit@10={_fmt(summary['hit_at_10'])} "
        f"SymbolHit@10={_fmt(summary['symbol_hit_at_10'])} "
        f"errors={summary['errors']} avg_latency_ms={summary['avg_latency_ms']:.0f}"
    )


async def _run(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset).expanduser()
    dataset = load_dataset(dataset_path)
    items = dataset["items"]
    version = str(dataset.get("version") or "unknown")
    label = runner._safe_label(
        args.label
        or f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-A-{args.mode}-v2"
    )

    from app.core.db import SessionLocal
    from app.services.ai_settings_service import load_into_runtime

    async with SessionLocal() as session:
        config = await load_into_runtime(session)
        print(
            f"[env] dataset={dataset_path} version={version} items={len(items)} "
            f"mode={args.mode} top_k={args.top_k} rerank=False"
        )
        print(
            f"[env] embedding_provider={config.embedding_provider} "
            f"model={config.embedding_model} dim={config.embedding_dim}"
        )

        rows, workspace_info, workspace_summary = await run_queries(
            session, items, top_k=args.top_k, mode=args.mode
        )
        summary = aggregate_rows(rows)

        run_dir = RESULTS_DIR / label
        detail_path = run_dir / "retrieval_v2_detail.csv"
        summary_path = run_dir / "retrieval_v2_summary.json"
        write_detail_csv(detail_path, rows)

        scope = "+".join(sorted(workspace_info)) if workspace_info else ""
        payload = {
            "suite": "A",
            "harness_version": "v2",
            "run_label": label,
            "dataset": str(dataset_path.relative_to(REPO_ROOT))
            if dataset_path.is_relative_to(REPO_ROOT)
            else str(dataset_path),
            "dataset_version": version,
            "mode": args.mode,
            "variant": args.mode,
            "rerank": False,
            "top_k": args.top_k,
            "tie_break": TIE_BREAK,
            "workspace_scope": scope,
            "workspaces": workspace_info,
            "embedding": {
                "provider": config.embedding_provider,
                "model": config.embedding_model,
                "dim": config.embedding_dim,
            },
            "items": summary["items"],
            "errors": summary["errors"],
            "recall_at_5": round(summary["recall_at_5"], 4),
            "recall_at_10": round(summary["recall_at_10"], 4),
            "mrr": round(summary["mrr"], 4),
            "top1": round(summary["top1"], 4),
            "hit_at_5": round(summary["hit_at_5"], 4),
            "hit_at_10": round(summary["hit_at_10"], 4),
            "symbol_hit_at_10": round(summary["symbol_hit_at_10"], 4),
            "avg_latency_ms": round(summary["avg_latency_ms"], 1),
            "workspace_summary": {
                name: {
                    key: (round(value, 4) if isinstance(value, float) else value)
                    for key, value in group.items()
                }
                for name, group in workspace_summary.items()
            },
            "detail_csv": str(detail_path.relative_to(REPO_ROOT)),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        write_summary_json(summary_path, payload)
        print_summary(label, args.mode, workspace_summary, summary)

        print(f"\ndetail CSV:  {detail_path}")
        print(f"summary JSON: {summary_path}")

        if summary["errors"]:
            print(
                f"[warn] {summary['errors']} query(s) failed; see the error column",
                file=sys.stderr,
            )

        if args.no_record:
            print("\n[record] skipped (--no-record)")
            return 0

        workspace_id = next(iter(workspace_info.values()))["id"]
        notes = (
            f"real retrieval benchmark: dataset={payload['dataset']} "
            f"version={version} mode={args.mode} rerank=False top_k={args.top_k} "
            f"embedding={config.embedding_model} scope={scope}; "
            "metrics use docs/09 definitions (mrr/top1/recall)"
        )
        recorded = await record_v2_run(
            session,
            arm=args.arm,
            case_id=args.case_id,
            workspace_id=workspace_id,
            summary=summary,
            top_k=args.top_k,
            notes=notes,
        )
        row = recorded["row"]
        print("\n== benchmark_runs_v2 ==")
        print(
            f"id={row['id']} run_uid={row['run_uid']} "
            f"harness_version={row['harness_version']} arm={row['arm']} "
            f"preset={row['preset']} case_id={row['case_id']}"
        )
        print(
            f"mrr={row['mrr']} top1={row['top1']} latency_ms={row['latency_ms']} "
            f"metrics_keys={sorted(row['metrics'])}"
        )
        print(
            f"legacy benchmark_runs rows: before={recorded['legacy_before']} "
            f"after={recorded['legacy_after']} "
            f"unchanged={recorded['legacy_before'] == recorded['legacy_after']}"
        )
        print(f"harness_version isolation ok: {recorded['isolation_ok']}")

    return 0 if summary["errors"] == 0 else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Round 9 real retrieval benchmark (v2 partition)"
    )
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument(
        "--mode", choices=["hybrid", "vector", "keyword"], default="hybrid"
    )
    parser.add_argument("--top-k", type=int, default=10)
    parser.add_argument("--label")
    parser.add_argument(
        "--case-id",
        default="round9-retrieval-hybrid-v02",
        help="stable case id; same id => same run_uid (idempotent v2 row)",
    )
    parser.add_argument(
        "--arm",
        default="single",
        help="arm label for the v2 row (retrieval is arm-independent; default single)",
    )
    parser.add_argument(
        "--no-record", action="store_true", help="run metrics only, skip benchmark_runs_v2"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.top_k < 10:
        print("--top-k must be at least 10 so Recall@10 is meaningful", file=sys.stderr)
        return 2
    try:
        return asyncio.run(_run(args))
    except BenchmarkError as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())

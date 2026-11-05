#!/usr/bin/env python3
"""CodeHive 评测流水线（A 检索定位 / E 端到端分析）。

只依赖 Python 标准库，通过正在运行的后端 HTTP API 执行实验：

    python benchmarks/runner.py retrieval --variant hybrid --label 2026-10-28-A-hybrid
    python benchmarks/runner.py agent --label 2026-10-28-E-analysis

结果写入 ``benchmarks/results/<run_label>/``，同时向 ``benchmark_runs`` 表
插入一行（经 ``POST /api/benchmarks/runs``）。所有指标定义见 docs/09-evaluation.md。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"
DEFAULT_DATASET = REPO_ROOT / "benchmarks" / "datasets" / "retrieval.json"
DEFAULT_TASKS = REPO_ROOT / "benchmarks" / "datasets" / "agent_tasks.json"
DEFAULT_GENERATION_TASKS = REPO_ROOT / "benchmarks" / "datasets" / "test_generation.json"
DEFAULT_IMPACT_TASKS = REPO_ROOT / "benchmarks" / "datasets" / "impact.json"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
PROMPT_VERSION = "orchestrator-inline-v0.1"
# 检索候选的并列排序规则，写进结果便于区分不同口径的 run。
TIE_BREAK = "md5(content)"
TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "waiting_approval"}

SUMMARY_FIELDS = [
    "suite",
    "run_label",
    "variant",
    "agent_mode",
    "reviewer",
    "status",
    "tie_break",
    "dataset_version",
    "workspace_scope",
    "items",
    "recall_at_5",
    "recall_at_10",
    "mrr",
    "top1",
    "hit_at_5",
    "hit_at_10",
    "symbol_hit_at_10",
    "avg_latency_ms",
    "success_rate",
    "generation_rate",
    "collected_rate",
    "precision",
    "recall",
    "f1",
    "unresolved",
    "avg_duration_s",
    "total_tokens",
    "avg_citations",
    "avg_steps",
    "avg_rework",
    "avg_interventions",
    "avg_diff_lines",
    "test_pass_rate",
    "reviewer_rejections",
    "test_failures",
    "reviewer_unstable_tasks",
    "tool_calls",
    "delegations",
    "budget_exhausted_tasks",
    "index_job_id",
    "model",
    "created_at",
]


class ApiError(RuntimeError):
    """后端返回错误，或无法连接。"""


# ---------------------------------------------------------------------------
# HTTP 请求
# ---------------------------------------------------------------------------


def api_request(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> Any:
    url = base_url.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1000]
        raise ApiError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(
            f"{method} {path} -> cannot reach {base_url}: {exc.reason}. "
            "Is the backend running?"
        ) from exc
    if not body:
        return None
    try:
        return json.loads(body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ApiError(f"{method} {path} -> response is not JSON: {body[:300]!r}") from exc


def _norm_path(value: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(value))))


def _norm_relative(value: str) -> str:
    return value.replace("\\", "/").strip("/").lower()


def workspace_matches(item_workspace: str | None, root: str | Path) -> bool:
    if not item_workspace:
        return True
    candidate = Path(item_workspace)
    if not candidate.is_absolute():
        # 相对路径（含 "."）一律相对仓库根目录解析。
        candidate = REPO_ROOT / candidate
    return _norm_path(candidate) == _norm_path(root)


def resolve_workspace(base_url: str, root: str | Path) -> dict[str, Any]:
    workspaces = api_request(base_url, "GET", "/api/workspaces")
    target = _norm_path(root)
    for workspace in workspaces:
        if _norm_path(workspace["root_path"]) == target:
            return workspace
    known = "\n".join(f"  - {item['name']}: {item['root_path']}" for item in workspaces)
    raise SystemExit(
        f"workspace is not registered: {root}\n"
        f"register it from the Workspaces page first. Known workspaces:\n{known}"
    )


def load_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise SystemExit(f"file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise SystemExit(f"{path} must be an object with an 'items' array")
    return data


def _ai_view(base_url: str) -> dict[str, Any]:
    config = api_request(base_url, "GET", "/api/ai/config")
    llm = config.get("llm") or {}
    embedding = config.get("embedding") or {}
    rerank = config.get("rerank") or {}
    return {
        "llm_provider": llm.get("provider", ""),
        "llm_model": llm.get("model", ""),
        "llm_role_models": llm.get("role_models") or {},
        "embedding_provider": embedding.get("provider", ""),
        "embedding_model": embedding.get("model", ""),
        "rerank_provider": rerank.get("provider", ""),
        "rerank_model": rerank.get("model", ""),
        "rerank_enabled": bool(rerank.get("enabled")),
        "rerank_configured": bool(rerank.get("configured")),
    }


def _index_for(base_url: str, workspace_id: str) -> dict[str, Any]:
    return api_request(base_url, "GET", f"/api/workspaces/{workspace_id}/index")


def rebuild_index(base_url: str, workspace_id: str, strategy: str, timeout: float = 900.0) -> str:
    """强制按指定切块策略重建索引；返回 job id。"""
    created = api_request(
        base_url,
        "POST",
        f"/api/workspaces/{workspace_id}/index",
        {"force": True, "chunk_strategy": strategy},
    )
    job_id = str(created["id"])
    start = time.time()
    while time.time() - start < timeout:
        jobs = api_request(base_url, "GET", f"/api/workspaces/{workspace_id}/index/jobs")
        job = next((item for item in jobs if item["id"] == job_id), None)
        if job is not None and job["status"] in ("completed", "failed"):
            if job["status"] != "completed":
                raise SystemExit(f"reindex failed: {job.get('error_message')}")
            return job_id
        time.sleep(1)
    raise SystemExit("reindex timed out")


# ---------------------------------------------------------------------------
# 数据集选择
# ---------------------------------------------------------------------------


def select_items(
    items: Iterable[dict[str, Any]],
    workspace_arg: str | None,
    base_url: str,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """把每条数据与已注册工作区配对。

    省略 ``--workspace`` 时，按条目的 ``workspace`` 字段逐个解析，
    因此一条命令可以同时覆盖 Python 与 Java。
    """
    selected: list[tuple[dict[str, Any], dict[str, Any]]] = []
    workspaces: dict[str, dict[str, Any]] = {}
    for item in items:
        item_workspace = item.get("workspace")
        if workspace_arg:
            key = _norm_path(workspace_arg)
            if key not in workspaces:
                workspaces[key] = resolve_workspace(base_url, workspace_arg)
            workspace = workspaces[key]
            if not workspace_matches(item_workspace, workspace_arg):
                continue
        else:
            if not item_workspace:
                raise SystemExit(
                    f"item {item.get('id')} has no 'workspace' field; "
                    "pass --workspace explicitly"
                )
            root = Path(item_workspace)
            if not root.is_absolute():
                root = REPO_ROOT / root
            key = _norm_path(root)
            if key not in workspaces:
                workspaces[key] = resolve_workspace(base_url, root)
            workspace = workspaces[key]
        selected.append((item, workspace))

    if not selected:
        available = sorted({str(item.get("workspace")) for item in items if item.get("workspace")})
        raise SystemExit(
            "no dataset item matches the requested workspace.\n"
            f"dataset workspaces: {', '.join(available) or '(none)'}"
        )
    return selected


# ---------------------------------------------------------------------------
# 指标计算
# ---------------------------------------------------------------------------


def _first_gold_rank(paths: list[str], gold_files: set[str]) -> int | None:
    for index, path in enumerate(paths, start=1):
        if path in gold_files:
            return index
    return None


def _symbol_rank(hits: list[dict[str, Any]], gold_symbols: list[str]) -> int | None:
    simple_names = {symbol.rsplit(".", 1)[-1] for symbol in gold_symbols}
    for index, hit in enumerate(hits, start=1):
        if hit.get("symbol_name") in simple_names:
            return index
    return None


def evaluate_item(item: dict[str, Any], hits: list[dict[str, Any]]) -> dict[str, Any]:
    paths = [str(hit.get("path") or "") for hit in hits]
    gold_files = set(item.get("gold_files") or [])
    gold_symbols = list(item.get("gold_symbols") or [])

    found_5 = gold_files & set(paths[:5])
    found_10 = gold_files & set(paths[:10])
    rank = _first_gold_rank(paths, gold_files)
    symbol_rank = _symbol_rank(hits, gold_symbols)

    return {
        "gold_files": gold_files,
        "top_paths": paths,
        "top1": bool(paths) and paths[0] in gold_files,
        "recall_at_5": len(found_5) / len(gold_files) if gold_files else 0.0,
        "recall_at_10": len(found_10) / len(gold_files) if gold_files else 0.0,
        "hit_at_5": bool(found_5),
        "hit_at_10": bool(found_10),
        "first_gold_rank": rank,
        "reciprocal_rank": 1.0 / rank if rank else 0.0,
        "symbol_rank": symbol_rank,
        "symbol_hit_at_10": bool(symbol_rank and symbol_rank <= 10),
    }


def _mean(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "items": len(rows),
        "errors": sum(1 for row in rows if row.get("error")),
        "recall_at_5": _mean(float(row["recall_at_5"]) for row in rows),
        "recall_at_10": _mean(float(row["recall_at_10"]) for row in rows),
        "mrr": _mean(float(row["reciprocal_rank"]) for row in rows),
        "top1": _mean(1.0 if int(row["top1"]) else 0.0 for row in rows),
        "hit_at_5": _mean(1.0 if int(row["hit_at_5"]) else 0.0 for row in rows),
        "hit_at_10": _mean(1.0 if int(row["hit_at_10"]) else 0.0 for row in rows),
        "symbol_hit_at_10": _mean(
            1.0 if int(row["symbol_hit_at_10"]) else 0.0 for row in rows
        ),
        "avg_latency_ms": _mean(float(row["latency_ms"]) for row in rows),
    }


# ---------------------------------------------------------------------------
# 结果输出
# ---------------------------------------------------------------------------


def _md(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def upsert_summary(row: dict[str, Any]) -> Path:
    path = RESULTS_DIR / "summary.csv"
    existing: list[dict[str, str]] = []
    if path.is_file():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            existing = list(csv.DictReader(handle))
    key = (row.get("suite"), row.get("run_label"))
    existing = [
        item
        for item in existing
        if (item.get("suite"), item.get("run_label")) != key
    ]
    existing.append({field: row.get(field, "") for field in SUMMARY_FIELDS})
    existing.sort(key=lambda item: (item.get("created_at", ""), item.get("suite", "")))
    write_csv(path, SUMMARY_FIELDS, existing)
    return path


def _record_run(
    base_url: str,
    *,
    suite: str,
    version: str,
    label: str,
    model: str,
    prompt_version: str,
    index_job_id: str | None,
    metrics: dict[str, Any],
) -> str:
    created = api_request(
        base_url,
        "POST",
        "/api/benchmarks/runs",
        {
            "suite": suite,
            "version": version,
            "run_label": label,
            "model": model,
            "prompt_version": prompt_version,
            "index_job_id": index_job_id,
            "metrics": metrics,
        },
    )
    return str(created["id"])


def _scope(selected: list[tuple[dict[str, Any], dict[str, Any]]]) -> str:
    names = set()
    for item, workspace in selected:
        name = item.get("workspace")
        if not name or name == ".":
            name = REPO_ROOT.name
        names.add(name)
    return "+".join(sorted(names))


def _workspace_label(workspace: dict[str, Any]) -> str:
    path = Path(workspace["root_path"])
    return f"{path.parent.name}/{path.name}"


def _safe_label(label: str) -> str:
    if any(character in label for character in '<>:"/\\|?*') or label in {"", ".", ".."}:
        raise SystemExit("--label must be a plain file name without path separators")
    return label


# ---------------------------------------------------------------------------
# 检索评测（suite A）
# ---------------------------------------------------------------------------


def _variant_label(variant: str, rerank: bool) -> str:
    """结果文件名与展示用的变体名；重排序加 +rerank 后缀。"""
    return f"{variant}+rerank" if rerank else variant


def cmd_retrieval(args: argparse.Namespace) -> int:
    if args.top_k < 10:
        raise SystemExit("--top-k must be at least 10 so Recall@10 is meaningful")
    dataset_path = Path(args.dataset).expanduser()
    dataset = load_json(dataset_path)
    version = str(dataset.get("version") or "unknown")
    variant_name = _variant_label(args.variant, args.rerank)
    label = _safe_label(
        args.label or f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-A-{variant_name}"
    )
    base_url = args.base_url

    selected = select_items(dataset["items"], args.workspace, base_url)
    ai = _ai_view(base_url)
    if args.rerank and not ai.get("rerank_configured"):
        raise SystemExit(
            "rerank is requested but not configured; set it in Settings → AI 模型 first"
        )

    if args.chunk_strategy:
        seen: set[str] = set()
        for _, workspace in selected:
            if workspace["id"] in seen:
                continue
            seen.add(workspace["id"])
            print(f"[reindex] {_workspace_label(workspace)} -> {args.chunk_strategy}")
            rebuild_index(base_url, workspace["id"], args.chunk_strategy)

    rows: list[dict[str, Any]] = []
    index_jobs: dict[str, str] = {}
    for item, workspace in selected:
        index = _index_for(base_url, workspace["id"])
        index_job_id = index.get("index_job_id")
        if index_job_id:
            index_jobs[_workspace_label(workspace)] = index_job_id
        if index.get("status") != "completed" or not index_job_id:
            raise SystemExit(
                f"workspace {workspace['root_path']} has no completed index; build it first"
            )

        query = urllib.parse.urlencode(
            {
                "q": item["query"],
                "top_k": args.top_k,
                "mode": args.variant,
                "rerank": "true" if args.rerank else "false",
            }
        )
        started = time.perf_counter()
        hits: list[dict[str, Any]] = []
        error = ""
        try:
            hits = api_request(
                base_url,
                "GET",
                f"/api/workspaces/{workspace['id']}/search?{query}",
            )
        except ApiError as exc:
            error = str(exc)
        latency_ms = (time.perf_counter() - started) * 1000
        metrics = evaluate_item(item, hits)
        rows.append(
            {
                "id": item["id"],
                "workspace": _workspace_label(workspace),
                "language": item.get("language", ""),
                "query": item["query"],
                "gold_files": ";".join(item.get("gold_files") or []),
                "gold_symbols": ";".join(item.get("gold_symbols") or []),
                "top_paths": ";".join(metrics["top_paths"]),
                "top1": int(metrics["top1"]),
                "recall_at_5": _fmt(metrics["recall_at_5"]),
                "recall_at_10": _fmt(metrics["recall_at_10"]),
                "hit_at_5": int(metrics["hit_at_5"]),
                "hit_at_10": int(metrics["hit_at_10"]),
                "first_gold_rank": metrics["first_gold_rank"] or "",
                "reciprocal_rank": _fmt(metrics["reciprocal_rank"]),
                "symbol_rank": metrics["symbol_rank"] or "",
                "symbol_hit_at_10": int(metrics["symbol_hit_at_10"]),
                "latency_ms": f"{latency_ms:.0f}",
                "error": error,
            }
        )

    summary = aggregate(rows)
    scope = _scope(selected)
    unique_index_jobs = sorted(set(index_jobs.values()))
    index_job_id = unique_index_jobs[0] if len(unique_index_jobs) == 1 else None

    run_dir = RESULTS_DIR / label
    detail_path = run_dir / f"retrieval_{variant_name}_detail.csv"
    run_summary_path = run_dir / f"retrieval_{variant_name}_summary.csv"
    markdown_path = run_dir / f"retrieval_{variant_name}.md"

    detail_fields = [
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
    write_csv(detail_path, detail_fields, rows)
    run_summary_fields = [
        "suite",
        "run_label",
        "variant",
        "tie_break",
        "workspace_scope",
        "items",
        "errors",
        "recall_at_5",
        "recall_at_10",
        "mrr",
        "top1",
        "hit_at_5",
        "hit_at_10",
        "symbol_hit_at_10",
        "avg_latency_ms",
    ]
    write_csv(
        run_summary_path,
        run_summary_fields,
        [
            {
                "suite": "A",
                "run_label": label,
                "variant": variant_name,
                "tie_break": TIE_BREAK,
                "workspace_scope": scope,
                "items": summary["items"],
                "errors": summary["errors"],
                "recall_at_5": _fmt(summary["recall_at_5"]),
                "recall_at_10": _fmt(summary["recall_at_10"]),
                "mrr": _fmt(summary["mrr"]),
                "top1": _fmt(summary["top1"]),
                "hit_at_5": _fmt(summary["hit_at_5"]),
                "hit_at_10": _fmt(summary["hit_at_10"]),
                "symbol_hit_at_10": _fmt(summary["symbol_hit_at_10"]),
                "avg_latency_ms": f"{summary['avg_latency_ms']:.0f}",
            }
        ],
    )

    by_workspace: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_workspace.setdefault(row["workspace"], []).append(row)
    workspace_summary = {
        name: aggregate(group) for name, group in sorted(by_workspace.items())
    }

    markdown = _retrieval_markdown(
        label=label,
        variant=variant_name,
        workspace_scope=scope,
        dataset_path=dataset_path,
        version=version,
        top_k=args.top_k,
        ai=ai,
        index_jobs=index_jobs,
        summary=summary,
        workspace_summary=workspace_summary,
        rows=rows,
    )
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(markdown, encoding="utf-8")

    created_at = datetime.now(timezone.utc).isoformat()
    summary_row = {
        "suite": "A",
        "run_label": label,
        "variant": variant_name,
        "status": "final" if args.final else "audit",
        "tie_break": TIE_BREAK,
        "dataset_version": version,
        "workspace_scope": scope,
        "items": summary["items"],
        "recall_at_5": _fmt(summary["recall_at_5"]),
        "recall_at_10": _fmt(summary["recall_at_10"]),
        "mrr": _fmt(summary["mrr"]),
        "top1": _fmt(summary["top1"]),
        "hit_at_5": _fmt(summary["hit_at_5"]),
        "hit_at_10": _fmt(summary["hit_at_10"]),
        "symbol_hit_at_10": _fmt(summary["symbol_hit_at_10"]),
        "avg_latency_ms": f"{summary['avg_latency_ms']:.0f}",
        "index_job_id": index_job_id or "",
        "model": ai["embedding_model"],
        "created_at": created_at,
    }
    upsert_summary(summary_row)

    metrics = {
        "variant": variant_name,
        "mode": args.variant,
        "rerank": args.rerank,
        "chunk_strategy": args.chunk_strategy or "ast",
        "tie_break": TIE_BREAK,
        "dataset": str(dataset_path.relative_to(REPO_ROOT)) if dataset_path.is_relative_to(REPO_ROOT) else str(dataset_path),
        "dataset_version": version,
        "top_k": args.top_k,
        "workspace_scope": scope,
        "workspace_summary": workspace_summary,
        "index_jobs": index_jobs,
        "embedding": {
            "provider": ai["embedding_provider"],
            "model": ai["embedding_model"],
        },
        "llm_model": ai["llm_model"],
        "rerank_provider": ai.get("rerank_provider", ""),
        "rerank_model": ai.get("rerank_model", ""),
        "queries": summary["items"],
        "errors": summary["errors"],
        "recall_at_5": round(summary["recall_at_5"], 4),
        "recall_at_10": round(summary["recall_at_10"], 4),
        "mrr": round(summary["mrr"], 4),
        "top1": round(summary["top1"], 4),
        "hit_at_5": round(summary["hit_at_5"], 4),
        "hit_at_10": round(summary["hit_at_10"], 4),
        "symbol_hit_at_10": round(summary["symbol_hit_at_10"], 4),
        "avg_latency_ms": round(summary["avg_latency_ms"], 1),
    }
    run_id = _record_run(
        base_url,
        suite="A",
        version=version,
        label=label,
        model=ai["embedding_model"],
        prompt_version="",
        index_job_id=index_job_id,
        metrics=metrics,
    )

    print(_retrieval_summary_table(label, variant_name, workspace_summary, summary))
    print(f"\nbenchmark_runs id: {run_id}")
    print(f"detail CSV:  {detail_path}")
    print(f"summary CSV: {run_summary_path}")
    print(f"markdown:    {markdown_path}")
    if summary["errors"]:
        print(f"\n[warn] {summary['errors']} query(s) failed; see the error column", file=sys.stderr)
    return 0


def _retrieval_markdown(
    *,
    label: str,
    variant: str,
    workspace_scope: str,
    dataset_path: Path,
    version: str,
    top_k: int,
    ai: dict[str, Any],
    index_jobs: dict[str, str],
    summary: dict[str, Any],
    workspace_summary: dict[str, dict[str, Any]],
    rows: list[dict[str, Any]],
) -> str:
    lines = [
        "# 实验 A · 检索与代码定位",
        "",
        "| 配置 | 值 |",
        "|---|---|",
        f"| run_label | `{label}` |",
        f"| workspace | `{workspace_scope}` |",
        f"| dataset | `{dataset_path.name}` ({version}) |",
        f"| variant | `{variant}` |",
        f"| 并列排序 | `{TIE_BREAK}` |",
        f"| 重排序 | {('`' + ai.get('rerank_provider', '') + '/' + ai.get('rerank_model', '') + '`') if variant.endswith('+rerank') else '关闭'} |",
        f"| top_k | {top_k} |",
        f"| 向量模型 | `{ai['embedding_provider']}/{ai['embedding_model']}` |",
        f"| 对话模型 | `{ai['llm_provider']}/{ai['llm_model']}` |",
        "",
        "## 汇总",
        "",
        "| 指标 | 值 |",
        "|---|---:|",
        f"| 题数 | {summary['items']} |",
        f"| Recall@5 | {_fmt(summary['recall_at_5'])} |",
        f"| Recall@10 | {_fmt(summary['recall_at_10'])} |",
        f"| MRR | {_fmt(summary['mrr'])} |",
        f"| Top-1 | {_fmt(summary['top1'])} |",
        f"| Hit@5 | {_fmt(summary['hit_at_5'])} |",
        f"| Hit@10 | {_fmt(summary['hit_at_10'])} |",
        f"| 符号命中@10 | {_fmt(summary['symbol_hit_at_10'])} |",
        f"| 平均耗时 (ms) | {summary['avg_latency_ms']:.0f} |",
        f"| 失败题数 | {summary['errors']} |",
    ]
    if len(workspace_summary) > 1:
        lines += [
            "",
            "## 分工作区",
            "",
            "| 工作区 | 题数 | Recall@5 | Recall@10 | MRR | Top-1 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
        for name, group in workspace_summary.items():
            lines.append(
                f"| `{name}` | {group['items']} | {_fmt(group['recall_at_5'])} | "
                f"{_fmt(group['recall_at_10'])} | {_fmt(group['mrr'])} | {_fmt(group['top1'])} |"
            )
    lines += [
        "",
        "## 逐题明细",
        "",
        "| ID | 查询 | Top-1 | Recall@5 | Recall@10 | 首个 gold 排名 | RR | 符号排名 | 耗时 (ms) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row['id']} | {_md(row['query'])} | {row['top1']} | {row['recall_at_5']} | "
            f"{row['recall_at_10']} | {row['first_gold_rank'] or '-'} | "
            f"{row['reciprocal_rank']} | {row['symbol_rank'] or '-'} | {row['latency_ms']} |"
        )
    errors = [row for row in rows if row["error"]]
    if errors:
        lines += ["", "## 失败记录", ""]
        for row in errors:
            lines.append(f"- `{row['id']}`: {row['error']}")
    lines += [
        "",
        "## 索引快照",
        "",
        "| 工作区 | index_job_id |",
        "|---|---|",
    ]
    for name, job_id in sorted(index_jobs.items()):
        lines.append(f"| `{name}` | `{job_id}` |")
    lines.append("")
    return "\n".join(lines)


def _retrieval_summary_table(
    label: str,
    variant: str,
    workspace_summary: dict[str, dict[str, Any]],
    summary: dict[str, Any],
) -> str:
    lines = [
        f"## A · {variant} · `{label}`",
        "",
        "| 组 | 题数 | Recall@5 | Recall@10 | MRR | Top-1 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    if len(workspace_summary) > 1:
        for name, group in workspace_summary.items():
            lines.append(
                f"| {name} | {group['items']} | {_fmt(group['recall_at_5'])} | "
                f"{_fmt(group['recall_at_10'])} | {_fmt(group['mrr'])} | {_fmt(group['top1'])} |"
            )
    lines.append(
        f"| **合计** | {summary['items']} | {_fmt(summary['recall_at_5'])} | "
        f"{_fmt(summary['recall_at_10'])} | {_fmt(summary['mrr'])} | {_fmt(summary['top1'])} |"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Agent 评测（suite E）
# ---------------------------------------------------------------------------


def _poll_run(base_url: str, run_id: str, timeout_s: float, interval_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while True:
        detail = api_request(base_url, "GET", f"/api/agent-runs/{run_id}")
        if detail.get("status") in TERMINAL_RUN_STATUSES:
            return detail
        if time.monotonic() >= deadline:
            detail["status"] = "timeout"
            detail.setdefault("result", {})["error"] = f"polling timed out after {timeout_s:.0f}s"
            return detail
        time.sleep(interval_s)


AGENT_TERMINAL = {"completed", "failed", "cancelled"}

# agent 实验只允许改 examples/*，绝不允许指向仓库根（CodeHive 自身）。
ALLOWED_AGENT_PREFIX = "examples/"


def _workspace_rel(workspace: dict[str, Any]) -> str:
    root = Path(workspace["root_path"]).resolve()
    try:
        return root.relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError as exc:
        raise SystemExit(
            f"agent workspace must be inside the repository: {root}"
        ) from exc


def _assert_agent_workspace(workspace: dict[str, Any]) -> str:
    rel = _workspace_rel(workspace)
    if rel in {"", "."} or not rel.startswith(ALLOWED_AGENT_PREFIX):
        raise SystemExit(
            f"agent runs are restricted to {ALLOWED_AGENT_PREFIX}*; refusing {rel or '.'}"
        )
    return rel


def _clean_generated(rel_path: str) -> None:
    """Remove app-generated untracked dirs (e.g. .codehive/memory.md).

    Agent runs may create workspace-local memory files. They are not part of
    the task diff and must not make the benchmark workspace look dirty.
    """
    root = REPO_ROOT / rel_path
    for path in root.rglob(".codehive"):
        if not path.is_dir():
            continue
        tracked = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "--", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if tracked.stdout.strip():
            continue
        shutil.rmtree(path, ignore_errors=True)


def _git_status(rel_path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "status", "--porcelain", "--", rel_path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git status failed: {result.stderr.strip()}")
    lines = [
        line
        for line in result.stdout.splitlines()
        if not (line.startswith("?? ") and ".codehive/" in line)
    ]
    return "\n".join(lines).strip()


def _git_restore(rel_path: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "checkout", "--", rel_path],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"git checkout -- {rel_path} failed: {result.stderr.strip()}")


def _git_clean(rel_path: str) -> None:
    """Remove untracked files created by an agent (e.g. new test files)."""
    subprocess.run(
        ["git", "-C", str(REPO_ROOT), "clean", "-fd", "--", rel_path],
        capture_output=True,
        text=True,
        check=False,
    )


def _drive_run(
    base_url: str,
    run_id: str,
    approve: str,
    timeout_s: float,
    interval_s: float,
) -> tuple[dict[str, Any], int]:
    """轮询运行；auto 模式自动批准 plan / diff 两个 gate。"""
    interventions = 0
    approved_gates: set[str] = set()
    deadline = time.monotonic() + timeout_s
    while True:
        detail = api_request(base_url, "GET", f"/api/agent-runs/{run_id}")
        status = detail.get("status")
        if status == "waiting_approval":
            gate = (detail.get("result") or {}).get("approval_gate", "plan")
            if approve == "auto":
                # 后台任务不在 POST 返回前推进状态；同一 gate 只批准一次，
                # 否则第二次批准可能把已经落盘的 patch 再应用一遍。
                if gate in approved_gates:
                    time.sleep(interval_s)
                    continue
                approved_gates.add(gate)
                try:
                    api_request(
                        base_url,
                        "POST",
                        f"/api/agent-runs/{run_id}/approve",
                        {"approve": True, "gate": gate, "comment": "runner auto-approve"},
                    )
                    interventions += 1
                except ApiError as exc:
                    # 状态刚被后台任务推进时可能撞上 409；继续轮询即可。
                    if "HTTP 409" not in str(exc):
                        approved_gates.discard(gate)
                        raise
                    time.sleep(interval_s)
                continue
            return detail, interventions
        if status in AGENT_TERMINAL:
            return detail, interventions
        if time.monotonic() >= deadline:
            detail["status"] = "timeout"
            detail.setdefault("result", {})["error"] = (
                f"polling timed out after {timeout_s:.0f}s"
            )
            return detail, interventions
        time.sleep(interval_s)


TEST_TERMINAL_STATUSES = {"passed", "failed", "error", "timeout"}


def _run_workspace_tests(
    base_url: str, workspace_id: str, timeout_s: int = 600
) -> dict[str, Any]:
    """Submit a test run and wait for the background task to finish.

    The API returns ``queued`` immediately; running the post-apply check
    asynchronously and restoring the workspace right away would measure the
    unpatched tree, so poll the run list until it reaches a terminal status.
    """
    created = api_request(
        base_url,
        "POST",
        f"/api/workspaces/{workspace_id}/tests/run",
        {"timeout_seconds": timeout_s},
        timeout=float(timeout_s) + 60,
    )
    run_id = str(created.get("id") or "")
    deadline = time.monotonic() + float(timeout_s) + 60
    while run_id and time.monotonic() < deadline:
        rows = api_request(
            base_url, "GET", f"/api/workspaces/{workspace_id}/tests"
        )
        run = next((row for row in rows if str(row.get("id")) == run_id), None)
        if run is not None and str(run.get("status")) in TEST_TERMINAL_STATUSES:
            return run
        time.sleep(1.0)
    created = dict(created)
    created["status"] = "timeout"
    return created


def cmd_agent(args: argparse.Namespace) -> int:
    tasks_path = Path(args.tasks).expanduser()
    dataset = load_json(tasks_path)
    version = str(dataset.get("version") or "unknown")
    agent_mode = args.agent_mode
    reviewer_on = args.reviewer == "on"
    spec_on = args.spec == "on"
    approve_mode = args.approve
    if agent_mode == "single":
        computed_arm = "single"
    elif agent_mode == "supervisor":
        computed_arm = "supervisor"
    elif agent_mode == "direct":
        computed_arm = "direct"
    else:
        computed_arm = "multi" if reviewer_on else "multi-noreview"
        if not spec_on:
            computed_arm += "-nospec"
    arm = args.arm or computed_arm
    # single / supervisor / direct 模式没有 multi 的 Reviewer，报告里不要写成 on。
    reviewer_label = (
        "n/a"
        if agent_mode in {"single", "supervisor", "direct"}
        else ("on" if reviewer_on else "off")
    )
    label = _safe_label(
        args.label or f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-E-{arm}"
    )
    base_url = args.base_url

    selected = select_items(dataset["items"], args.workspace, base_url)
    ai = _ai_view(base_url)
    if any(str(task.get("task_type", "change")) != "change" for task, _ in selected):
        raise SystemExit("E v0.3 requires every task to have task_type=change")

    rows: list[dict[str, Any]] = []
    index_jobs: dict[str, str] = {}
    run_ids: list[str] = []
    for task, workspace in selected:
        rel_path = _assert_agent_workspace(workspace)
        _git_clean(rel_path)
        _clean_generated(rel_path)
        dirty = _git_status(rel_path)
        if dirty:
            raise SystemExit(
                f"workspace {rel_path} is not clean before the task:\n{dirty}"
            )

        index = _index_for(base_url, workspace["id"])
        if index.get("index_job_id"):
            index_jobs[_workspace_label(workspace)] = index["index_job_id"]

        task_type = task.get("task_type", "change")
        started = time.perf_counter()
        error = ""
        detail: dict[str, Any] = {}
        interventions = 0
        run_id = ""
        try:
            created = api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace['id']}/agent-runs",
                {
                    "goal": task["goal"],
                    "task_type": task_type,
                    "dry_run": False,
                    "agent_mode": agent_mode,
                    "reviewer": reviewer_on,
                    "spec": spec_on,
                },
                timeout=60.0,
            )
            run_id = str(created["id"])
            run_ids.append(run_id)
            detail, interventions = _drive_run(
                base_url, run_id, approve_mode, args.timeout, args.poll_interval
            )
        except ApiError as exc:
            error = str(exc)
        duration_s = time.perf_counter() - started

        status = detail.get("status", "error")
        if status == "timeout":
            # 不还原：运行可能仍在执行，等下一次人工处理。
            raise SystemExit(
                f"task {task['id']} timed out; workspace {rel_path} was left untouched "
                "for inspection"
            )

        steps = detail.get("steps") or []
        result = detail.get("result") or {}
        review = result.get("review") or {}
        test_before = result.get("test_report") or {}
        tokens_in = sum(int(step.get("tokens_in") or 0) for step in steps)
        tokens_out = sum(int(step.get("tokens_out") or 0) for step in steps)
        citations = len(result.get("citations") or [])
        diff = (result.get("patch") or {}).get("diff") or ""
        applied = bool(result.get("applied"))
        if not error:
            error = str(result.get("error") or "")

        rework_history = result.get("rework_history") or []
        review_history = result.get("review_history") or []
        reviewer_rejections = sum(
            1 for item in review_history if item.get("blocking_issues")
        )
        test_failures = sum(
            1
            for item in rework_history
            if str(item.get("source") or "") in {"tests", "both"}
        )
        rework_sources = "+".join(
            sorted({str(item.get("source") or "") for item in rework_history} - {""})
        )
        reviewer_unstable = int(
            bool(result.get("reviewer_unstable"))
            or any(item.get("reviewer_unstable") for item in rework_history)
        )

        test_after: dict[str, Any] = {}
        if status == "completed" and applied:
            try:
                test_after = _run_workspace_tests(base_url, workspace["id"])
            except ApiError as exc:
                error = f"post_apply_tests_failed: {exc}"[:1000]

        success = (
            status == "completed"
            and applied
            and str(test_after.get("status") or "") == "passed"
        )
        rows.append(
            {
                "id": task["id"],
                "workspace": _workspace_label(workspace),
                "category": task.get("category", ""),
                "task_type": task_type,
                "agent_mode": agent_mode,
                "reviewer": reviewer_label,
                "spec": "on" if spec_on else "off",
                "approve": approve_mode,
                "status": status,
                "applied": int(applied),
                "success": int(success),
                "iterations": int(result.get("iterations") or 0),
                "interventions": interventions,
                "diff_lines": len(diff.splitlines()),
                "duration_s": f"{duration_s:.2f}",
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "tokens_total": tokens_in + tokens_out,
                "citations": citations,
                "steps": len(steps),
                "test_before": str(test_before.get("status") or ""),
                "test_after": str(test_after.get("status") or ""),
                "test_passed_after_apply": int(
                    str(test_after.get("status") or "") == "passed"
                ),
                "review_verdict": review.get("verdict", ""),
                "reviewer_rejections": reviewer_rejections,
                "test_failures": test_failures,
                "rework_sources": rework_sources,
                "reviewer_unstable": reviewer_unstable,
                "tool_calls": int(result.get("tool_calls") or 0),
                "delegations": int(result.get("delegations") or 0),
                "subagent_roles": json.dumps(
                    result.get("subagent_roles") or {}, ensure_ascii=False
                ),
                "budget_exhausted": int(bool(result.get("budget_exhausted"))),
                "run_id": run_id,
                "error": error,
            }
        )

        _git_restore(rel_path)
        _git_clean(rel_path)
        _clean_generated(rel_path)
        remaining = _git_status(rel_path)
        if remaining:
            raise SystemExit(
                f"workspace {rel_path} is still dirty after restore:\n{remaining}"
            )

    # 整批结束后再确认 examples/ 没有被留下改动。
    leftover = _git_status("examples")
    if leftover:
        raise SystemExit(f"examples/ is dirty after the batch:\n{leftover}")

    completed = sum(1 for row in rows if row["status"] == "completed")
    successes = sum(int(row["success"]) for row in rows)
    summary = {
        "tasks": len(rows),
        "completed": completed,
        "successes": successes,
        "success_rate": successes / len(rows) if rows else 0.0,
        "avg_duration_s": _mean(float(row["duration_s"]) for row in rows),
        "total_tokens": sum(int(row["tokens_total"]) for row in rows),
        "avg_citations": _mean(row["citations"] for row in rows),
        "avg_steps": _mean(int(row["steps"]) for row in rows),
        "avg_rework": _mean(int(row["iterations"]) for row in rows),
        "avg_interventions": _mean(int(row["interventions"]) for row in rows),
        "avg_diff_lines": _mean(int(row["diff_lines"]) for row in rows),
        "test_pass_rate": _mean(
            1.0 if row["test_after"] == "passed" else 0.0 for row in rows
        ),
        "reviewer_rejections": sum(int(row["reviewer_rejections"]) for row in rows),
        "test_failures": sum(int(row["test_failures"]) for row in rows),
        "reviewer_unstable_tasks": sum(int(row["reviewer_unstable"]) for row in rows),
        "tool_calls": sum(int(row["tool_calls"]) for row in rows),
        "delegations": sum(int(row["delegations"]) for row in rows),
        "budget_exhausted_tasks": sum(int(row["budget_exhausted"]) for row in rows),
    }
    scope = _scope(selected)
    unique_index_jobs = sorted(set(index_jobs.values()))
    index_job_id = unique_index_jobs[0] if len(unique_index_jobs) == 1 else None

    run_dir = RESULTS_DIR / label
    csv_path = run_dir / "agent_analysis.csv"
    markdown_path = run_dir / "agent_analysis.md"
    fields = [
        "id",
        "workspace",
        "category",
        "task_type",
        "agent_mode",
        "reviewer",
        "spec",
        "approve",
        "status",
        "applied",
        "success",
        "iterations",
        "interventions",
        "diff_lines",
        "duration_s",
        "tokens_in",
        "tokens_out",
        "tokens_total",
        "citations",
        "steps",
        "test_before",
        "test_after",
        "test_passed_after_apply",
        "review_verdict",
        "reviewer_rejections",
        "test_failures",
        "rework_sources",
        "reviewer_unstable",
        "tool_calls",
        "delegations",
        "subagent_roles",
        "budget_exhausted",
        "run_id",
        "error",
    ]
    write_csv(csv_path, fields, rows)

    review_path = run_dir / "agent_review.csv"
    if not review_path.exists():
        write_csv(
            review_path,
            ["task_id", "arm", "correctness", "minimality", "test_result", "hallucination", "note"],
            [
                {
                    "task_id": row["id"],
                    "arm": arm,
                    "correctness": "",
                    "minimality": "",
                    "test_result": "",
                    "hallucination": "",
                    "note": "",
                }
                for row in rows
            ],
        )

    created_at = datetime.now(timezone.utc).isoformat()
    summary_row = {
        "suite": "E",
        "run_label": label,
        "variant": f"{arm}-agent",
        "agent_mode": agent_mode,
        "status": "final" if args.final else "audit",
        "tie_break": TIE_BREAK,
        "dataset_version": version,
        "workspace_scope": scope,
        "items": summary["tasks"],
        "success_rate": _fmt(summary["success_rate"]),
        "avg_duration_s": f"{summary['avg_duration_s']:.2f}",
        "total_tokens": summary["total_tokens"],
        "avg_citations": f"{summary['avg_citations']:.2f}",
        "avg_steps": f"{summary['avg_steps']:.2f}",
        "avg_rework": f"{summary['avg_rework']:.2f}",
        "avg_interventions": f"{summary['avg_interventions']:.2f}",
        "avg_diff_lines": f"{summary['avg_diff_lines']:.2f}",
        "test_pass_rate": _fmt(summary["test_pass_rate"]),
        "reviewer_rejections": summary["reviewer_rejections"],
        "test_failures": summary["test_failures"],
        "reviewer_unstable_tasks": summary["reviewer_unstable_tasks"],
        "tool_calls": summary["tool_calls"],
        "delegations": summary["delegations"],
        "budget_exhausted_tasks": summary["budget_exhausted_tasks"],
        "reviewer": reviewer_label,
        "index_job_id": index_job_id or "",
        "model": ai["llm_model"],
        "created_at": created_at,
    }
    upsert_summary(summary_row)

    metrics = {
        "tie_break": TIE_BREAK,
        "agent_mode": agent_mode,
        "reviewer": reviewer_label,
        "spec": spec_on,
        "approve": approve_mode,
        "dataset": str(tasks_path.relative_to(REPO_ROOT))
        if tasks_path.is_relative_to(REPO_ROOT)
        else str(tasks_path),
        "dataset_version": version,
        "workspace_scope": scope,
        "index_jobs": index_jobs,
        "llm": {
            "provider": ai["llm_provider"],
            "model": ai["llm_model"],
            "role_models": ai.get("llm_role_models") or {},
        },
        "embedding_model": ai["embedding_model"],
        "tasks": summary["tasks"],
        "completed": summary["completed"],
        "successes": summary["successes"],
        "success_rate": round(summary["success_rate"], 4),
        "avg_duration_s": round(summary["avg_duration_s"], 2),
        "total_tokens": summary["total_tokens"],
        "avg_citations": round(summary["avg_citations"], 2),
        "avg_steps": round(summary["avg_steps"], 2),
        "avg_rework": round(summary["avg_rework"], 2),
        "avg_interventions": round(summary["avg_interventions"], 2),
        "avg_diff_lines": round(summary["avg_diff_lines"], 2),
        "test_pass_rate": round(summary["test_pass_rate"], 4),
        "reviewer_rejections": summary["reviewer_rejections"],
        "test_failures": summary["test_failures"],
        "reviewer_unstable_tasks": summary["reviewer_unstable_tasks"],
        "tool_calls": summary["tool_calls"],
        "delegations": summary["delegations"],
        "budget_exhausted_tasks": summary["budget_exhausted_tasks"],
        "run_ids": run_ids,
    }
    run_id = _record_run(
        base_url,
        suite="E",
        version=version,
        label=label,
        model=ai["llm_model"],
        prompt_version=PROMPT_VERSION,
        index_job_id=index_job_id,
        metrics=metrics,
    )

    markdown = _agent_markdown(
        label=label,
        workspace_scope=scope,
        tasks_path=tasks_path,
        version=version,
        ai=ai,
        index_jobs=index_jobs,
        summary=summary,
        rows=rows,
        agent_mode=agent_mode,
        reviewer=reviewer_label,
        spec="on" if spec_on else "off",
        approve=approve_mode,
        arm=arm,
    )
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(markdown, encoding="utf-8")

    print(_agent_summary_table(label, summary, arm))
    print(f"\nbenchmark_runs id: {run_id}")
    print(f"CSV:      {csv_path}")
    print(f"review:   {review_path} (rubric scores pending)")
    print(f"markdown: {markdown_path}")
    if any(not row["success"] for row in rows):
        print("\n[warn] at least one task did not pass after apply; see the CSV", file=sys.stderr)
    return 0


def _agent_markdown(
    *,
    label: str,
    workspace_scope: str,
    tasks_path: Path,
    version: str,
    ai: dict[str, Any],
    index_jobs: dict[str, str],
    summary: dict[str, Any],
    rows: list[dict[str, Any]],
    agent_mode: str,
    reviewer: str,
    spec: str,
    approve: str,
    arm: str,
) -> str:
    lines = [
        "# 实验 E · 端到端研发任务",
        "",
        "| 配置 | 值 |",
        "|---|---|",
        f"| run_label | `{label}` |",
        f"| arm | `{arm}` |",
        f"| agent_mode | `{agent_mode}` |",
        f"| reviewer | `{reviewer}` |",
        f"| spec | `{spec}` |",
        f"| approve | `{approve}` |",
        f"| workspace | `{workspace_scope}` |",
        f"| tasks | `{tasks_path.name}` ({version}) |",
        f"| 对话模型 | `{ai['llm_provider']}/{ai['llm_model']}` |",
        f"| 角色模型 | `{json.dumps(ai.get('llm_role_models') or {}, ensure_ascii=False)}` |",
        f"| 向量模型 | `{ai['embedding_provider']}/{ai['embedding_model']}` |",
        f"| prompt_version | `{PROMPT_VERSION}` |",
        "",
        "## 汇总",
        "",
        "| 指标 | 值 |",
        "|---|---:|",
        f"| 任务数 | {summary['tasks']} |",
        f"| 完成数 | {summary['completed']} |",
        f"| 成功率（测试通过 + 已落盘） | {_fmt(summary['success_rate'])} |",
        f"| 平均返工轮数 | {summary['avg_rework']:.2f} |",
        f"| tokens 总数 | {summary['total_tokens']} |",
        f"| 平均耗时 (s) | {summary['avg_duration_s']:.2f} |",
        f"| 平均人工介入 | {summary['avg_interventions']:.2f} |",
        f"| 平均 diff 行数 | {summary['avg_diff_lines']:.2f} |",
        f"| 落盘后测试通过率 | {_fmt(summary['test_pass_rate'])} |",
        f"| Reviewer 驳回次数 | {summary['reviewer_rejections']} |",
        f"| 测试失败次数 | {summary['test_failures']} |",
        f"| Reviewer 振荡任务数 | {summary['reviewer_unstable_tasks']} |",
        f"| 工具调用总数 | {summary['tool_calls']} |",
        f"| 委派总数 | {summary['delegations']} |",
        f"| 预算耗尽任务数 | {summary['budget_exhausted_tasks']} |",
        f"| 平均引用数 | {summary['avg_citations']:.2f} |",
        f"| 平均步骤数 | {summary['avg_steps']:.2f} |",
        "",
        "> 人工 rubric 见同目录 `agent_review.csv`；填分后用 `python benchmarks/score.py <run_dir>` 汇总。",
        "",
        "## 逐任务",
        "",
        "| ID | 类别 | 状态 | 落盘 | 成功 | 返工 | Reviewer 驳回 | 测试失败 | 工具 | 委派 | 预算耗尽 | 来源 | 介入 | diff 行 | 耗时 (s) | tokens | 落盘前测试 | 落盘后测试 |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row['id']} | {row['category']} | {row['status']} | {row['applied']} | "
            f"{row['success']} | {row['iterations']} | {row['reviewer_rejections']} | "
            f"{row['test_failures']} | {row['tool_calls']} | {row['delegations']} | "
            f"{row['budget_exhausted']} | {row['rework_sources'] or '-'} | {row['interventions']} | "
            f"{row['diff_lines']} | {row['duration_s']} | {row['tokens_total']} | "
            f"{row['test_before'] or '-'} | {row['test_after'] or '-'} |"
        )
    errors = [row for row in rows if row["error"]]
    if errors:
        lines += ["", "## 失败记录", ""]
        for row in errors:
            lines.append(f"- `{row['id']}`: {row['error']}")
    lines += [
        "",
        "## 索引快照",
        "",
        "| 工作区 | index_job_id |",
        "|---|---|",
    ]
    for name, job_id in sorted(index_jobs.items()):
        lines.append(f"| `{name}` | `{job_id}` |")
    lines += ["", "## Agent Run ID", ""]
    for row in rows:
        lines.append(f"- `{row['id']}`: `{row['run_id']}`")
    lines.append("")
    return "\n".join(lines)


def _agent_summary_table(label: str, summary: dict[str, Any], arm: str) -> str:
    return "\n".join(
        [
            f"## E · {arm} · `{label}`",
            "",
            "| 臂 | 题数 | 成功率 | 平均返工 | tokens | 时延 (s) | 人工介入 | Reviewer 驳回 | 测试失败 | 工具调用 | 委派 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            f"| {arm} | {summary['tasks']} | {_fmt(summary['success_rate'])} | "
            f"{summary['avg_rework']:.2f} | {summary['total_tokens']} | "
            f"{summary['avg_duration_s']:.2f} | {summary['avg_interventions']:.2f} | "
            f"{summary['reviewer_rejections']} | {summary['test_failures']} | "
            f"{summary['tool_calls']} | {summary['delegations']} |",
        ]
    )


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 测试生成评测（suite D）
# ---------------------------------------------------------------------------

GENERATION_FIELDS = [
    "id",
    "language",
    "target",
    "generated",
    "collected",
    "status",
    "exit_code",
    "passed",
    "failed",
    "errors",
    "duration_ms",
    "tokens",
    "test_path",
    "error",
]


def _generation_summary_table(label: str, row: dict[str, Any]) -> str:
    lines = [
        f"## D · 测试生成 · `{label}`",
        "",
        "| 指标 | 值 |",
        "|---|---:|",
        f"| 题目数 | {row['items']} |",
        f"| 生成成功率 | {_fmt(float(row['generation_rate']))} |",
        f"| 编译/收集通过率 | {_fmt(float(row['collected_rate']))} |",
        f"| 测试通过率 | {_fmt(float(row['success_rate']))} |",
        f"| 平均耗时 (s) | {float(row['avg_duration_s']):.2f} |",
        f"| tokens 总数 | {row['total_tokens']} |",
    ]
    return "\n".join(lines)


def cmd_generation(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset)
    if not dataset_path.is_absolute():
        dataset_path = REPO_ROOT / dataset_path
    data = load_json(dataset_path)
    items = data.get("items") or []
    if not items:
        raise SystemExit(f"dataset has no items: {dataset_path}")

    label = _safe_label(args.label or f"{datetime.now():%Y-%m-%d}-D-generation")
    output_dir = RESULTS_DIR / label
    output_dir.mkdir(parents=True, exist_ok=True)

    base_url = args.base_url
    ai = _ai_view(base_url)
    index_ids: set[str] = set()
    rows: list[dict[str, Any]] = []

    for item in items:
        workspace = resolve_workspace(base_url, REPO_ROOT / item["workspace"])
        index_ids.add(str(workspace.get("active_index_job_id") or ""))
        started = time.perf_counter()
        row: dict[str, Any] = {
            "id": item["id"],
            "language": item.get("language", ""),
            "target": item["target"],
            "generated": 0,
            "collected": 0,
            "status": "",
            "exit_code": None,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "duration_ms": 0,
            "tokens": 0,
            "test_path": "",
            "error": "",
        }
        try:
            run = api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace['id']}/tests/generate",
                {"target": item["target"], "timeout_seconds": args.timeout},
                timeout=max(args.timeout + 120, 180),
            )
        except ApiError as exc:
            row["status"] = "request_failed"
            row["error"] = str(exc)[:300]
        else:
            artifact = run.get("artifact") or {}
            summary = run.get("summary") or {}
            counts = sum(int(summary.get(key) or 0) for key in ("passed", "failed", "errors", "total"))
            row.update(
                {
                    "generated": 1 if artifact.get("test_code") else 0,
                    "collected": 1 if counts > 0 else 0,
                    "status": run.get("status", ""),
                    "exit_code": run.get("exit_code"),
                    "passed": int(summary.get("passed") or 0),
                    "failed": int(summary.get("failed") or 0),
                    "errors": int(summary.get("errors") or 0),
                    "duration_ms": int(run.get("duration_ms") or 0),
                    "tokens": int(artifact.get("generation_tokens_in") or 0)
                    + int(artifact.get("generation_tokens_out") or 0),
                    "test_path": artifact.get("test_path", ""),
                }
            )
            if run.get("status") not in ("passed", "failed"):
                row["error"] = (run.get("stderr") or run.get("stdout") or "")[-200:]
        row["elapsed_s"] = round(time.perf_counter() - started, 2)
        rows.append(row)
        print(
            f"{item['id']:10} {row['status']:13} generated={row['generated']} "
            f"collected={row['collected']} passed={row['passed']}"
        )

    total = len(rows)
    generated = sum(row["generated"] for row in rows)
    collected = sum(row["collected"] for row in rows)
    passed = sum(1 for row in rows if row["status"] == "passed")
    summary = {
        "suite": "D",
        "run_label": label,
        "variant": "generation",
        "status": "final" if args.final else "audit",
        "dataset_version": data.get("version", ""),
        "workspace_scope": "+".join(sorted({item["workspace"] for item in items})),
        "items": total,
        "generation_rate": generated / total if total else 0.0,
        "collected_rate": collected / total if total else 0.0,
        "success_rate": passed / total if total else 0.0,
        "avg_duration_s": round(sum(row["elapsed_s"] for row in rows) / total, 2) if total else 0.0,
        "total_tokens": sum(row["tokens"] for row in rows),
        "model": ai.get("llm_model", ""),
        "index_job_id": next((value for value in index_ids if value), ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    write_csv(output_dir / "generation.csv", GENERATION_FIELDS, rows)
    table = _generation_summary_table(label, summary)
    (output_dir / "generation.md").write_text(table + "\n", encoding="utf-8")
    upsert_summary(summary)
    run_id = _record_run(
        base_url,
        suite="D",
        version=str(data.get("version", "v0.1")),
        label=label,
        model=summary["model"],
        prompt_version="testgen-inline-v0.1",
        index_job_id=summary["index_job_id"] or None,
        metrics={
            "items": total,
            "generation_rate": summary["generation_rate"],
            "collected_rate": summary["collected_rate"],
            "success_rate": summary["success_rate"],
            "avg_duration_s": summary["avg_duration_s"],
            "total_tokens": summary["total_tokens"],
        },
    )
    print()
    print(table)
    print()
    print(f"benchmark_runs id: {run_id}")
    print(f"CSV:  {output_dir / 'generation.csv'}")
    print(f"markdown: {output_dir / 'generation.md'}")
    return 0


def cmd_impact(args: argparse.Namespace) -> int:
    dataset_path = Path(args.dataset)
    if not dataset_path.is_absolute():
        dataset_path = REPO_ROOT / dataset_path
    data = load_json(dataset_path)
    items = data.get("items") or []
    if not items:
        raise SystemExit(f"dataset has no items: {dataset_path}")

    label = _safe_label(args.label or f"{datetime.now():%Y-%m-%d}-B-impact")
    output_dir = RESULTS_DIR / label
    output_dir.mkdir(parents=True, exist_ok=True)
    base_url = args.base_url
    ai = _ai_view(base_url)
    index_ids: set[str] = set()
    rows: list[dict[str, Any]] = []

    for item in items:
        workspace = resolve_workspace(base_url, REPO_ROOT / item["workspace"])
        index_ids.add(str(workspace.get("active_index_job_id") or ""))
        row: dict[str, Any] = {
            "id": item["id"],
            "language": item.get("language", ""),
            "target": item["target"],
            "gold": len(item.get("gold_symbols") or []),
            "returned": 0,
            "true_positives": 0,
            "precision": 0.0,
            "recall": 0.0,
            "f1": 0.0,
            "unresolved": 0,
            "truncated": 0,
            "error": "",
        }
        try:
            name = item["target"].split(".")[-1]
            candidates = api_request(
                base_url,
                "GET",
                f"/api/workspaces/{workspace['id']}/symbols/search?"
                + urllib.parse.urlencode({"q": name}),
            )
            symbol = next(
                (hit for hit in candidates if hit["qualified_name"] == item["target"]),
                None,
            )
            if symbol is None:
                raise ApiError(f"symbol not found: {item['target']}")
            result = api_request(
                base_url,
                "GET",
                f"/api/workspaces/{workspace['id']}/symbols/{symbol['id']}/impact?"
                + urllib.parse.urlencode({"depth": args.depth, "direction": "in"}),
            )
        except ApiError as exc:
            row["error"] = str(exc)[:300]
        else:
            returned = {
                node["qualified_name"]
                for node in result.get("nodes", [])
                if not node["path"].startswith(("tests/", "src/test/"))
            }
            gold = set(item.get("gold_symbols") or [])
            tp = len(returned & gold)
            precision = tp / len(returned) if returned else 0.0
            recall = tp / len(gold) if gold else 0.0
            f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
            row.update(
                {
                    "returned": len(returned),
                    "true_positives": tp,
                    "precision": round(precision, 4),
                    "recall": round(recall, 4),
                    "f1": round(f1, 4),
                    "unresolved": len(result.get("unresolved") or []),
                    "truncated": 1 if result.get("truncated") else 0,
                }
            )
            print(
                f'{item['id']:12} P={precision:.3f} R={recall:.3f} F1={f1:.3f} '
                f"(returned {len(returned)}, gold {len(gold)})"
            )
        rows.append(row)

    total = len(rows)
    ok_rows = [row for row in rows if not row["error"]]
    summary = {
        "suite": "B",
        "run_label": label,
        "variant": f"depth-{args.depth}",
        "status": "final" if args.final else "audit",
        "dataset_version": data.get("version", ""),
        "workspace_scope": "+".join(sorted({item["workspace"] for item in items})),
        "items": total,
        "success_rate": round(len(ok_rows) / total, 4) if total else 0.0,
        "precision": round(sum(row["precision"] for row in ok_rows) / len(ok_rows), 4) if ok_rows else 0.0,
        "recall": round(sum(row["recall"] for row in ok_rows) / len(ok_rows), 4) if ok_rows else 0.0,
        "f1": round(sum(row["f1"] for row in ok_rows) / len(ok_rows), 4) if ok_rows else 0.0,
        "unresolved": sum(row["unresolved"] for row in rows),
        "avg_duration_s": 0.0,
        "total_tokens": 0,
        "model": ai.get("llm_model", ""),
        "index_job_id": next((value for value in index_ids if value), ""),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }

    fields = [
        "id", "language", "target", "gold", "returned", "true_positives",
        "precision", "recall", "f1", "unresolved", "truncated", "error",
    ]
    write_csv(output_dir / "impact.csv", fields, rows)
    table = "\n".join(
        [
            f"## B · 影响分析 · `{label}`",
            "",
            "| 指标 | 值 |",
            "|---|---:|",
            f"| 题目数 | {total} |",
            f"| Precision（均值） | {summary['precision']:.4f} |",
            f"| Recall（均值） | {summary['recall']:.4f} |",
            f"| F1（均值） | {summary['f1']:.4f} |",
            f"| 未解析边总数 | {summary['unresolved']} |",
        ]
    )
    (output_dir / "impact.md").write_text(table + "\n", encoding="utf-8")
    upsert_summary({**summary, "precision": summary["precision"], "recall": summary["recall"], "f1": summary["f1"]})
    run_id = _record_run(
        base_url,
        suite="B",
        version=str(data.get("version", "v0.1")),
        label=label,
        model=summary["model"],
        prompt_version="symbol-graph-bfs",
        index_job_id=summary["index_job_id"] or None,
        metrics={key: summary[key] for key in ("items", "precision", "recall", "f1", "unresolved")},
    )
    print()
    print(table)
    print()
    print(f"benchmark_runs id: {run_id}")
    print(f"CSV: {output_dir / 'impact.csv'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="CodeHive 评测流水线：A 检索定位 / D 测试生成 / E 端到端分析",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    retrieval = subparsers.add_parser("retrieval", help="跑 A 检索定位评测")
    retrieval.add_argument("--workspace", help="工作区根路径；缺省时按数据集 workspace 字段逐个解析")
    retrieval.add_argument("--dataset", default=str(DEFAULT_DATASET), help="评测集路径")
    retrieval.add_argument("--variant", choices=["hybrid", "vector", "keyword"], default="hybrid")
    retrieval.add_argument("--label", help="run_label，同时作为结果目录名")
    retrieval.add_argument("--base-url", default=DEFAULT_BASE_URL)
    retrieval.add_argument("--top-k", type=int, default=10)
    retrieval.add_argument(
        "--rerank",
        action="store_true",
        help="对候选做重排序（需在 Settings 中启用重排序模型）",
    )
    retrieval.add_argument(
        "--chunk-strategy",
        choices=["ast", "window"],
        help="重建索引时使用的切块策略（AB-4 消融）；缺省沿用现有索引",
    )
    retrieval.add_argument(
        "--final",
        action="store_true",
        help="在 summary.csv 里标为最终口径（默认 audit，仅作对照）",
    )
    retrieval.set_defaults(func=cmd_retrieval)

    agent = subparsers.add_parser("agent", help="跑 E 端到端分析任务")
    agent.add_argument("--workspace", help="工作区根路径；缺省时按任务 workspace 字段逐个解析")
    agent.add_argument("--tasks", default=str(DEFAULT_TASKS), help="任务集路径")
    agent.add_argument("--label", help="run_label，同时作为结果目录名")
    agent.add_argument(
        "--agent-mode",
        choices=["multi", "single", "supervisor", "direct"],
        default="multi",
    )
    agent.add_argument("--reviewer", choices=["on", "off"], default="on")
    agent.add_argument(
        "--spec",
        choices=["on", "off"],
        default="on",
        help="是否生成 Spec 工件；G0 基线用 off 退回旧的 steps-only 计划",
    )
    agent.add_argument("--arm", help="覆盖结果中的 arm 名称（例如 G0/G1/G2/G3）")
    agent.add_argument("--approve", choices=["auto", "manual"], default="auto")
    agent.add_argument("--base-url", default=DEFAULT_BASE_URL)
    agent.add_argument("--timeout", type=float, default=600.0, help="单个任务的轮询超时（秒）")
    agent.add_argument("--poll-interval", type=float, default=2.0, help="轮询间隔（秒）")
    agent.add_argument(
        "--final",
        action="store_true",
        help="在 summary.csv 里标为最终口径（默认 audit，仅作对照）",
    )
    agent.set_defaults(func=cmd_agent)

    generation = subparsers.add_parser("generation", help="跑 D 测试生成评测")
    generation.add_argument("--dataset", default=str(DEFAULT_GENERATION_TASKS), help="评测集路径")
    generation.add_argument("--label", help="run_label，同时作为结果目录名")
    generation.add_argument("--base-url", default=DEFAULT_BASE_URL)
    generation.add_argument("--timeout", type=int, default=300, help="单题执行超时（秒）")
    generation.add_argument("--final", action="store_true", help="标记为论文口径")
    generation.set_defaults(func=cmd_generation)

    impact = subparsers.add_parser("impact", help="跑 B 影响分析评测")
    impact.add_argument("--dataset", default=str(DEFAULT_IMPACT_TASKS), help="评测集路径")
    impact.add_argument("--label", help="run_label，同时作为结果目录名")
    impact.add_argument("--base-url", default=DEFAULT_BASE_URL)
    impact.add_argument("--depth", type=int, default=2, choices=[1, 2, 3])
    impact.add_argument("--final", action="store_true", help="标记为论文口径")
    impact.set_defaults(func=cmd_impact)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except ApiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

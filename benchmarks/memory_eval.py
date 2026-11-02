#!/usr/bin/env python3
"""记忆检索指标：recall@k、precision@k、stale rate、注入索引字符数。

需要运行中的后端。每个用例先通过 API 写入种子记忆（可选先跑一次反思），
再调用 `/memory/search`，最后清理种子条目。

    python benchmarks/memory_eval.py --label 2026-11-02-memory-eval
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"
DEFAULT_DATASET = REPO_ROOT / "benchmarks" / "datasets" / "memory_retrieval.json"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_harness_eval import ApiError, api_request, resolve_workspace  # noqa: E402


def seed_case(
    base_url: str, workspace_id: str, case: dict[str, Any]
) -> list[str]:
    created: list[str] = []
    try:
        for item in case.get("seed_memory") or []:
            payload = {
                "kind": item.get("kind") or "fact",
                "title": item["title"],
                "content": item["content"],
                "files": item.get("files") or [],
                "tags": item.get("tags") or [],
                "importance": int(item.get("importance") or 4),
                "pinned": bool(item.get("pinned")),
                "scope": item.get("scope") or "project",
                "dedupe": bool(item.get("dedupe", True)),
            }
            result = api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace_id}/memory/entries",
                payload,
            )
            created.append(str(result["id"]))
        if case.get("seed_reflect") and created:
            api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace_id}/memory/reflect?force=true",
            )
    except Exception:
        cleanup_case(base_url, workspace_id, created)
        raise
    return created


def cleanup_case(base_url: str, workspace_id: str, ids: list[str]) -> None:
    for entry_id in ids:
        try:
            api_request(
                base_url,
                "DELETE",
                f"/api/workspaces/{workspace_id}/memory/entries/{entry_id}?hard=true",
            )
        except ApiError as exc:
            print(f"warning: could not clean {entry_id}: {exc}", flush=True)


def evaluate_case(
    base_url: str, workspace_id: str, case: dict[str, Any], top_k: int
) -> dict[str, Any]:
    seeded: list[str] = []
    try:
        seeded = seed_case(base_url, workspace_id, case)
        result = api_request(
            base_url,
            "POST",
            f"/api/workspaces/{workspace_id}/memory/search",
            {"query": case["query"], "limit": top_k},
        )
    finally:
        cleanup_case(base_url, workspace_id, seeded)

    items = result.get("items") or []
    titles = [str(item.get("title") or "") for item in items]
    relevant = {str(title) for title in case.get("relevant_titles") or []}
    hits = [title for title in titles if title in relevant]
    stale_markers = [str(marker) for marker in case.get("stale_markers") or []]
    stale_hits = sum(
        1
        for item in items
        if any(marker in str(item.get("content") or "") for marker in stale_markers)
    )
    recall = len(hits) / len(relevant) if relevant else 1.0
    precision = len(hits) / len(titles) if titles else 0.0
    stale_rate = stale_hits / len(items) if items else 0.0
    return {
        "case": case["id"],
        "query": case["query"],
        "retrieved": titles,
        "recall_at_k": round(recall, 4),
        "precision_at_k": round(precision, 4),
        "stale_rate": round(stale_rate, 4),
        "index_chars": len(str(result.get("index") or "")),
        "top_k": top_k,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="记忆检索质量评测")
    parser.add_argument("--label", required=True, help="结果目录名")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--workspace", default=".", help="工作区根目录")
    parser.add_argument("--top-k", type=int, default=5)
    args = parser.parse_args()

    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    cases = dataset.get("cases") or []
    if not cases:
        raise SystemExit("no memory cases")

    workspace_root = Path(args.workspace)
    if not workspace_root.is_absolute():
        workspace_root = (REPO_ROOT / workspace_root).resolve()
    workspace = resolve_workspace(args.base_url, workspace_root)

    rows = [
        evaluate_case(
            args.base_url, workspace["id"], case, max(1, args.top_k)
        )
        for case in cases
    ]
    summary = {
        "label": args.label,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset_version": dataset.get("version"),
        "workspace": workspace["name"],
        "workspace_id": workspace["id"],
        "top_k": args.top_k,
        "cases": len(rows),
        "recall_at_k": round(
            sum(row["recall_at_k"] for row in rows) / len(rows), 4
        ),
        "precision_at_k": round(
            sum(row["precision_at_k"] for row in rows) / len(rows), 4
        ),
        "stale_rate": round(
            sum(row["stale_rate"] for row in rows) / len(rows), 4
        ),
        "avg_index_chars": int(
            sum(row["index_chars"] for row in rows) / len(rows)
        ),
        "results": rows,
    }

    run_dir = RESULTS_DIR / args.label
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "memory_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"{args.label}: recall@{args.top_k}={summary['recall_at_k']} "
        f"precision@{args.top_k}={summary['precision_at_k']} "
        f"stale_rate={summary['stale_rate']} "
        f"avg_index_chars={summary['avg_index_chars']}"
    )
    print(f"results: {run_dir}")


if __name__ == "__main__":
    main()

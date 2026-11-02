#!/usr/bin/env python3
"""F 组：Agent Harness 的可复现评测。

对每个任务调用一次 `/chat/stream`，记录完整轨迹（step / todo / delta / done），
再按确定性规则打分，结果写入 `benchmarks/results/<label>/`：

    python benchmarks/agent_harness_eval.py --label 2026-10-31-F-harness
    python benchmarks/agent_harness_eval.py --label 2026-10-31-F-harness --repeat 3

可复现的含义：数据集版本、问题文本、模型、索引快照、git commit 全部写进
`config.json`；同一 label 下的轨迹可以直接对比。`--repeat` 多次运行同一任务，
用 `stability` 衡量结论是否稳定（LLM 本身有随机性，这里衡量的是结果一致性）。

评分（`score()`）：`pass` = 无传输错误 + 预期文件全部出现在回答/引用里 +
没有未核实引用 + 回答里没有工具调用标记泄漏 + 工具调用不超预算。
工具命中率（是否用了 search_code / grep / read_file）单独统计，因为检索上下文
足够时直接回答也是合理的。

只依赖标准库，通过正在运行的后端 HTTP API 执行。`--reindex` 会先重建索引，
避免代码改动后引用校验对不上。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"
DEFAULT_DATASET = REPO_ROOT / "benchmarks" / "datasets" / "agent_harness.json"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
PROMPT_VERSION = "harness-v4"
FLAT_START = "<!-- bench:flat:start -->"
FLAT_END = "<!-- bench:flat:end -->"

RESULT_FIELDS = [
    "task_id",
    "repeat",
    "passed",
    "path_recall",
    "content_ok",
    "tool_ok",
    "tool_calls",
    "unverified",
    "malformed",
    "chars",
    "latency_ms",
    "interventions",
    "error",
]


class ApiError(RuntimeError):
    pass


def _norm_path(value: str | Path) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(value))))


def api_request(
    base_url: str,
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 60.0,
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
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise ApiError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise ApiError(f"{method} {path} -> cannot reach {base_url}: {exc.reason}") from exc
    if not body:
        return None
    return json.loads(body.decode("utf-8"))


def resolve_workspace(base_url: str, root: Path) -> dict[str, Any]:
    workspaces = api_request(base_url, "GET", "/api/workspaces")
    target = _norm_path(root)
    for workspace in workspaces:
        if _norm_path(workspace["root_path"]) == target:
            return workspace
    known = "\n".join(f"  - {item['name']}: {item['root_path']}" for item in workspaces)
    raise SystemExit(f"workspace is not registered: {root}\nknown workspaces:\n{known}")


def rebuild_index(
    base_url: str, workspace_id: str, strategy: str = "ast", timeout: float = 900.0
) -> str:
    """评测前重建索引，保证引用校验对齐当前代码。"""
    created = api_request(
        base_url,
        "POST",
        f"/api/workspaces/{workspace_id}/index",
        {"force": True, "chunk_strategy": strategy},
    )
    job_id = str(created["id"])
    started = time.time()
    while time.time() - started < timeout:
        jobs = api_request(base_url, "GET", f"/api/workspaces/{workspace_id}/index/jobs")
        job = next((item for item in jobs if item["id"] == job_id), None)
        if job is not None and job["status"] in ("completed", "failed"):
            if job["status"] != "completed":
                raise SystemExit(f"reindex failed: {job.get('error_message')}")
            return job_id
        time.sleep(1)
    raise SystemExit("reindex timed out")


def git_commit() -> str:
    try:
        return (
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.strip()
            or "unknown"
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def ai_view(base_url: str) -> dict[str, Any]:
    config = api_request(base_url, "GET", "/api/ai/config")
    llm = config.get("llm") or {}
    return {
        "llm_provider": llm.get("provider", ""),
        "llm_model": llm.get("model", ""),
        "llm_temperature": llm.get("temperature"),
    }


def parse_sse(lines: Any) -> Any:
    """把 SSE 字节流拆成 (event, payload)。"""
    buffer = ""
    for raw in lines:
        buffer += raw.decode("utf-8", "replace")
        while "\n\n" in buffer:
            frame, buffer = buffer.split("\n\n", 1)
            event, data = "message", ""
            for line in frame.splitlines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data += line[5:].strip()
            if not data:
                continue
            try:
                yield event, json.loads(data)
            except json.JSONDecodeError:
                continue
    if buffer.strip():
        event, data = "message", ""
        for line in buffer.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if data:
            try:
                yield event, json.loads(data)
            except json.JSONDecodeError:
                pass


def run_task(
    base_url: str,
    workspace_id: str,
    item: dict[str, Any],
    *,
    auto_answer: str = "按你的判断继续，不需要再问我。",
) -> dict[str, Any]:
    """跑一次任务，返回轨迹（不含落盘）。"""
    started = time.perf_counter()
    body = json.dumps(
        {"message": item["prompt"], "top_k": int(item.get("top_k") or 8)},
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/workspaces/{workspace_id}/chat/stream",
        data=body,
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
        method="POST",
    )
    events: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    answer: list[str] = []
    citations: list[dict[str, Any]] = []
    unverified: list[str] = []
    interventions = 0
    error = ""
    final_content: str | None = None
    rewritten_refs = 0
    timeout_seconds = float(item.get("max_seconds") or 240)

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            for event, payload in parse_sse(response):
                if event == "delta":
                    answer.append(str(payload.get("text") or ""))
                    continue
                if event == "step":
                    steps.append(payload)
                elif event == "meta":
                    citations.extend(payload.get("citations") or [])
                elif event == "done":
                    citations.extend(payload.get("citations") or [])
                    unverified = list(payload.get("unverified_refs") or [])
                    if isinstance(payload.get("content"), str):
                        final_content = payload["content"]
                    rewritten_refs = int(payload.get("rewritten_refs") or 0)
                elif event == "error":
                    error = str(payload.get("message") or "stream error")
                elif event in {"approval", "question"}:
                    interventions += 1
                    approved = event == "approval"
                    try:
                        api_request(
                            base_url,
                            "POST",
                            f"/api/workspaces/{workspace_id}/chat/interactions/{payload['id']}",
                            {"approved": approved, "answer": auto_answer},
                            timeout=30,
                        )
                    except ApiError:
                        pass
                if event in {"delta", "step", "todo", "approval", "question", "done", "error"}:
                    events.append({"event": event, "payload": payload})
    except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
        error = f"transport: {exc}"

    latency_ms = int((time.perf_counter() - started) * 1000)
    text = final_content if final_content is not None else "".join(answer)
    return {
        "task_id": item["id"],
        "prompt": item["prompt"],
        "answer": text,
        "steps": steps,
        "citations": citations,
        "unverified": unverified,
        "interventions": interventions,
        "rewritten_refs": rewritten_refs,
        "latency_ms": latency_ms,
        "error": error,
        "events": events,
        "tool_calls": [
            {"tool": step.get("tool"), "status": step.get("status"), "args": step.get("args")}
            for step in steps
        ],
    }


def trace_hash(trace: dict[str, Any]) -> str:
    """对结果里确定性的部分取指纹：工具调用序列、引用、回答正文。"""
    payload = {
        "tools": [
            (item.get("tool"), (item.get("args") or "").strip())
            for item in trace.get("tool_calls") or []
            if item.get("tool") not in {"todo_write", "skill_command", "run_subagent"}
        ],
        "citations": sorted(
            {
                str(c.get("path") or "").replace("\\", "/").lower()
                for c in trace.get("citations") or []
            }
        ),
        "answer": re.sub(r"\s+", " ", trace.get("answer") or "").strip(),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def score(item: dict[str, Any], trace: dict[str, Any]) -> dict[str, Any]:
    haystack = (trace.get("answer") or "") + "\n" + "\n".join(
        str(c.get("path") or "") for c in trace.get("citations") or []
    )
    haystack = haystack.replace("\\", "/").lower()
    answer = (trace.get("answer") or "").lower()

    expected = [str(path).replace("\\", "/").lower() for path in item.get("expect_paths") or []]
    hit = [path for path in expected if path in haystack]
    path_recall = len(hit) / len(expected) if expected else 1.0
    expect_contains = [str(value).lower() for value in item.get("expect_contains") or []]
    forbid_contains = [str(value).lower() for value in item.get("forbid_contains") or []]
    content_ok = all(value in answer for value in expect_contains) and not any(
        value in answer for value in forbid_contains
    )

    tools = {item.get("tool") for item in trace.get("tool_calls") or [] if item.get("tool")}
    expected_tools = {str(name) for name in item.get("expect_tools") or []}
    tool_ok = bool(tools & expected_tools) if expected_tools else True

    tool_calls = sum(
        1
        for entry in trace.get("tool_calls") or []
        if entry.get("tool") not in {"todo_write"}
    )
    malformed = bool(re.search(r"<invoke\b|<tool_call\b|</s>", trace.get("answer") or ""))
    budget = int(item.get("max_tool_calls") or 8)
    # 工具使用单独统计：检索上下文已经足够时，不调用工具也是合理回答。
    passed = (
        not trace.get("error")
        and path_recall >= 1.0
        and content_ok
        and not trace.get("unverified")
        and not malformed
        and tool_calls <= budget
    )
    return {
        "passed": bool(passed),
        "path_recall": round(path_recall, 4),
        "content_ok": bool(content_ok),
        "tool_ok": bool(tool_ok),
        "tool_calls": tool_calls,
        "unverified": len(trace.get("unverified") or []),
        "malformed": malformed,
        "chars": len(trace.get("answer") or ""),
        "latency_ms": trace.get("latency_ms") or 0,
        "interventions": trace.get("interventions") or 0,
        "error": trace.get("error") or "",
    }


def write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def seed_memory(
    base_url: str, workspace_id: str, item: dict[str, Any]
) -> list[str]:
    """为记忆题写入种子条目；返回需要清理的 entry id。"""
    created: list[str] = []
    try:
        for entry in item.get("seed_memory") or []:
            payload = {
                "kind": entry.get("kind") or "fact",
                "title": entry["title"],
                "content": entry["content"],
                "files": entry.get("files") or [],
                "tags": entry.get("tags") or [],
                "importance": int(entry.get("importance") or 4),
                "pinned": bool(entry.get("pinned")),
                "scope": entry.get("scope") or "project",
                "dedupe": bool(entry.get("dedupe", True)),
            }
            result = api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace_id}/memory/entries",
                payload,
            )
            created.append(str(result["id"]))
        if item.get("seed_reflect") and created:
            api_request(
                base_url,
                "POST",
                f"/api/workspaces/{workspace_id}/memory/reflect?force=true",
            )
    except Exception:
        cleanup_memory(base_url, workspace_id, created)
        raise
    return created


def cleanup_memory(base_url: str, workspace_id: str, ids: list[str]) -> None:
    for entry_id in ids:
        try:
            api_request(
                base_url,
                "DELETE",
                f"/api/workspaces/{workspace_id}/memory/entries/{entry_id}?hard=true",
            )
        except ApiError as exc:
            print(f"    warning: could not clean memory {entry_id}: {exc}", flush=True)


def flat_seed(
    workspace_root: Path, item: dict[str, Any]
) -> tuple[bool, str]:
    """把种子写进 v1 的 .codehive/memory.md，返回原始内容用于恢复。"""
    path = workspace_root / ".codehive" / "memory.md"
    existed = path.is_file()
    original = path.read_text(encoding="utf-8") if existed else ""
    lines: list[str] = []
    for entry in item.get("seed_memory") or []:
        title = str(entry.get("title") or "").strip()
        content = " ".join(str(entry.get("content") or "").split())
        if not title or not content:
            continue
        text = f"{title}：{content}"
        files = [str(value) for value in entry.get("files") or []]
        if files:
            text += f"（文件：{'、'.join(files)}）"
        lines.append(f"- {datetime.now(timezone.utc).date().isoformat()}: {text}")
    if lines:
        block = "\n".join([FLAT_START, *lines, FLAT_END])
        prefix = original.rstrip()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            (prefix + "\n\n" if prefix else "") + block + "\n",
            encoding="utf-8",
        )
    return existed, original


def flat_restore(workspace_root: Path, backup: tuple[bool, str]) -> None:
    path = workspace_root / ".codehive" / "memory.md"
    existed, original = backup
    if existed:
        path.write_text(original, encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Agent Harness 可复现评测")
    parser.add_argument("--label", required=True, help="结果目录名，例如 2026-10-31-F-harness")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--workspace", default=".", help="工作区根目录（默认本仓库）")
    parser.add_argument("--task", action="append", default=[], help="只跑指定任务 id，可重复")
    parser.add_argument("--repeat", type=int, default=1, help="每个任务重复次数")
    parser.add_argument(
        "--memory-mode",
        choices=["tiered", "flat"],
        default="tiered",
        help="tiered=写入归档记忆并检索；flat=只写 .codehive/memory.md",
    )
    parser.add_argument("--reindex", action="store_true", help="评测前强制重建索引")
    args = parser.parse_args()

    if not args.dataset.is_file():
        raise SystemExit(f"dataset not found: {args.dataset}")
    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    items = dataset.get("items") or []
    if args.task:
        wanted = set(args.task)
        items = [item for item in items if item["id"] in wanted]
    if not items:
        raise SystemExit("no tasks to run")

    workspace_root = Path(args.workspace)
    if not workspace_root.is_absolute():
        workspace_root = (REPO_ROOT / workspace_root).resolve()
    workspace = resolve_workspace(args.base_url, workspace_root)
    if args.reindex:
        print("[reindex] rebuilding the workspace index ...", flush=True)
        rebuild_index(args.base_url, workspace["id"])
        workspace = resolve_workspace(args.base_url, workspace_root)
    if not workspace.get("active_index_job_id"):
        raise SystemExit("workspace has no active index; build one first")

    config = {
        "label": args.label,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset": str(args.dataset.relative_to(REPO_ROOT)),
        "dataset_version": dataset.get("version"),
        "prompt_version": PROMPT_VERSION,
        "workspace": workspace["name"],
        "workspace_id": workspace["id"],
        "index_job_id": workspace["active_index_job_id"],
        "git_commit": git_commit(),
        "repeat": args.repeat,
        "memory_mode": args.memory_mode,
        "ai": ai_view(args.base_url),
    }

    run_dir = RESULTS_DIR / args.label
    trace_dir = run_dir / "traces"
    trace_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    rows: list[dict[str, Any]] = []
    task_runs: dict[str, list[dict[str, Any]]] = {}
    task_hashes: dict[str, list[str]] = {}
    for repeat in range(1, args.repeat + 1):
        for item in items:
            print(f"[{repeat}/{args.repeat}] {item['id']} ...", flush=True)
            seeded: list[str] = []
            flat_backup: tuple[bool, str] | None = None
            try:
                if args.memory_mode == "flat":
                    flat_backup = flat_seed(workspace_root, item)
                else:
                    seeded = seed_memory(
                        args.base_url, workspace["id"], item
                    )
                trace = run_task(args.base_url, workspace["id"], item)
            finally:
                if flat_backup is not None:
                    flat_restore(workspace_root, flat_backup)
                cleanup_memory(args.base_url, workspace["id"], seeded)
            result = score(item, trace)
            result.update({"task_id": item["id"], "repeat": repeat})
            rows.append(result)
            task_runs.setdefault(item["id"], []).append(result)
            digest = trace_hash(trace)
            task_hashes.setdefault(item["id"], []).append(digest)

            trace_payload = {
                "config": {k: config[k] for k in ("dataset_version", "prompt_version", "index_job_id", "git_commit", "memory_mode", "ai")},
                "task": item,
                "repeat": repeat,
                "result": result,
                "trace_hash": digest,
                **{k: trace[k] for k in ("answer", "steps", "citations", "unverified", "tool_calls", "rewritten_refs", "latency_ms", "interventions", "error")},
            }
            (trace_dir / f"{item['id']}-r{repeat}.json").write_text(
                json.dumps(trace_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(
                f"    pass={result['passed']} path_recall={result['path_recall']} "
                f"tools={result['tool_calls']} {result['latency_ms']}ms"
                + (f" error={result['error']}" if result["error"] else ""),
                flush=True,
            )

    write_csv(run_dir / "results.csv", rows, RESULT_FIELDS)

    passed = [row for row in rows if row["passed"]]
    stability_values = []
    for runs in task_runs.values():
        if len(runs) > 1:
            outcomes = {bool(item["passed"]) for item in runs}
            stability_values.append(1.0 if len(outcomes) == 1 else 0.0)
    latencies = [int(row["latency_ms"]) for row in rows]
    latency_stddev = (
        round(statistics.pstdev(latencies), 1) if len(latencies) > 1 else 0.0
    )

    summary = {
        **{k: config[k] for k in ("label", "created_at", "dataset_version", "prompt_version", "index_job_id", "git_commit", "repeat", "memory_mode", "ai")},
        "tasks": len(task_runs),
        "runs": len(rows),
        "pass_rate": round(len(passed) / len(rows), 4) if rows else 0.0,
        "path_recall": round(sum(row["path_recall"] for row in rows) / len(rows), 4) if rows else 0.0,
        "content_match_rate": round(sum(1 for row in rows if row["content_ok"]) / len(rows), 4) if rows else 0.0,
        "tool_match_rate": round(sum(1 for row in rows if row["tool_ok"]) / len(rows), 4) if rows else 0.0,
        "avg_tool_calls": round(sum(row["tool_calls"] for row in rows) / len(rows), 2) if rows else 0.0,
        "avg_latency_ms": int(sum(row["latency_ms"] for row in rows) / len(rows)) if rows else 0,
        "latency_stddev_ms": latency_stddev,
        "avg_chars": int(sum(row["chars"] for row in rows) / len(rows)) if rows else 0,
        "unverified_refs": sum(row["unverified"] for row in rows),
        "rewritten_answers": sum(
            1
            for path in trace_dir.glob("*.json")
            for data in [json.loads(path.read_text(encoding="utf-8"))]
            if data.get("rewritten_refs")
        ),
        "malformed_answers": sum(1 for row in rows if row["malformed"]),
        "interventions": sum(row["interventions"] for row in rows),
        "stability": round(sum(stability_values) / len(stability_values), 4) if stability_values else None,
        "trace_hashes": task_hashes,
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"\n{args.label}: pass_rate={summary['pass_rate']} "
        f"path_recall={summary['path_recall']} stability={summary['stability']} "
        f"avg_tools={summary['avg_tool_calls']} avg_latency={summary['avg_latency_ms']}ms"
    )
    print(f"results: {run_dir}")


if __name__ == "__main__":
    main()

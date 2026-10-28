#!/usr/bin/env python3
"""汇总 E 组人工 rubric 分数。

用法：

    python benchmarks/score.py benchmarks/results/2026-10-28-E-multi-v02b
    python benchmarks/score.py <run_dir> --review path/to/agent_review.csv

分数必须全部填完；缺分或格式不对会直接报错，**不会**把空值当 0 计算。
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

SCORE_FIELDS = ("correctness", "citation_fidelity", "actionability", "hallucination")
RANGES = {
    "correctness": (0, 2),
    "citation_fidelity": (0, 2),
    "actionability": (0, 2),
    "hallucination": (0, 1),
}
REQUIRED_COLUMNS = {"task_id", "mode", *SCORE_FIELDS}


class ScoreError(RuntimeError):
    """评分文件不完整或格式不对。"""


def load_review(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise ScoreError(f"review file not found: {path}")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = set(reader.fieldnames or [])
        missing = REQUIRED_COLUMNS - columns
        if missing:
            raise ScoreError(f"missing columns in {path.name}: {', '.join(sorted(missing))}")
        rows = list(reader)
    if not rows:
        raise ScoreError(f"{path.name} has no task rows")

    problems: list[str] = []
    parsed: list[dict[str, Any]] = []
    for line_no, row in enumerate(rows, start=2):
        task_id = (row.get("task_id") or "").strip()
        if not task_id:
            problems.append(f"line {line_no}: task_id is empty")
            continue
        values: dict[str, int] = {}
        for field in SCORE_FIELDS:
            raw = (row.get(field) or "").strip()
            if raw == "":
                problems.append(f"{task_id}: {field} is empty")
                continue
            try:
                value = int(raw)
            except ValueError:
                problems.append(f"{task_id}: {field} must be an integer, got {raw!r}")
                continue
            low, high = RANGES[field]
            if value < low or value > high:
                problems.append(f"{task_id}: {field}={value} outside {low}..{high}")
                continue
            values[field] = value
        if len(values) == len(SCORE_FIELDS):
            parsed.append(
                {
                    "task_id": task_id,
                    "mode": (row.get("mode") or "unknown").strip() or "unknown",
                    **values,
                    "note": (row.get("note") or "").strip(),
                }
            )
    if problems:
        raise ScoreError(
            "rubric is incomplete; fill every score before scoring:\n  - "
            + "\n  - ".join(problems)
        )
    if not parsed:
        raise ScoreError("no complete review rows")
    return parsed


def _mean(values: list[int]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarize(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row["mode"], []).append(row)

    summary: list[dict[str, Any]] = []
    for mode, group in sorted(groups.items()):
        successes = sum(
            1
            for row in group
            if row["correctness"] == 2 and row["hallucination"] == 1
        )
        summary.append(
            {
                "mode": mode,
                "tasks": len(group),
                "correctness_mean": _mean([row["correctness"] for row in group]),
                "citation_fidelity_mean": _mean([row["citation_fidelity"] for row in group]),
                "actionability_mean": _mean([row["actionability"] for row in group]),
                "hallucination_rate": _mean([1 - row["hallucination"] for row in group]),
                "successes": successes,
                "success_rate": successes / len(group),
            }
        )
    overall_successes = sum(
        1 for row in rows if row["correctness"] == 2 and row["hallucination"] == 1
    )
    summary.append(
        {
            "mode": "ALL",
            "tasks": len(rows),
            "correctness_mean": _mean([row["correctness"] for row in rows]),
            "citation_fidelity_mean": _mean([row["citation_fidelity"] for row in rows]),
            "actionability_mean": _mean([row["actionability"] for row in rows]),
            "hallucination_rate": _mean([1 - row["hallucination"] for row in rows]),
            "successes": overall_successes,
            "success_rate": overall_successes / len(rows),
        }
    )
    return summary


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def write_csv(path: Path, summary: list[dict[str, Any]]) -> None:
    fields = [
        "mode",
        "tasks",
        "correctness_mean",
        "citation_fidelity_mean",
        "actionability_mean",
        "hallucination_rate",
        "successes",
        "success_rate",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in summary:
            writer.writerow(
                {
                    "mode": row["mode"],
                    "tasks": row["tasks"],
                    "correctness_mean": _fmt(row["correctness_mean"]),
                    "citation_fidelity_mean": _fmt(row["citation_fidelity_mean"]),
                    "actionability_mean": _fmt(row["actionability_mean"]),
                    "hallucination_rate": _fmt(row["hallucination_rate"]),
                    "successes": row["successes"],
                    "success_rate": _fmt(row["success_rate"]),
                }
            )


def markdown(summary: list[dict[str, Any]], run_label: str) -> str:
    lines = [
        f"# E 组人工评分 · `{run_label}`",
        "",
        "> success = correctness=2 且 hallucination=1；"
        "hallucination_rate = 出现编造的比例（越低越好）。",
        "",
        "| 模式 | 题数 | correctness | citation_fidelity | actionability | hallucination_rate | 成功数 | 成功率 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in summary:
        lines.append(
            f"| {row['mode']} | {row['tasks']} | {_fmt(row['correctness_mean'])} | "
            f"{_fmt(row['citation_fidelity_mean'])} | {_fmt(row['actionability_mean'])} | "
            f"{_fmt(row['hallucination_rate'])} | {row['successes']} | "
            f"{_fmt(row['success_rate'])} |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="汇总 E 组人工 rubric 分数")
    parser.add_argument("run_dir", help="benchmarks/results/<run_label> 目录")
    parser.add_argument("--review", help="评分 CSV，默认 <run_dir>/agent_review.csv")
    parser.add_argument("--out", help="输出前缀，默认 <run_dir>/agent_score")
    args = parser.parse_args(argv)

    run_dir = Path(args.run_dir).expanduser()
    review_path = Path(args.review).expanduser() if args.review else run_dir / "agent_review.csv"
    out_prefix = Path(args.out).expanduser() if args.out else run_dir / "agent_score"

    try:
        rows = load_review(review_path)
        summary = summarize(rows)
    except ScoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    write_csv(out_prefix.with_suffix(".csv"), summary)
    text = markdown(summary, run_dir.name)
    out_prefix.with_suffix(".md").write_text(text, encoding="utf-8")
    print(text)
    print(f"CSV:      {out_prefix.with_suffix('.csv')}")
    print(f"markdown: {out_prefix.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

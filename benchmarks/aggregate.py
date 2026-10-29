#!/usr/bin/env python3
"""把同一「臂」的多次运行汇总成均值 / 极值，供论文表格使用。

用法：

    python benchmarks/aggregate.py --suite E
    python benchmarks/aggregate.py --suite D
    python benchmarks/aggregate.py --suite E --status final --json

规则：

- 只统计 `benchmarks/results/summary.csv` 中 `status=final` 的行（被污染的运行标为 audit）；
- suite E 按 run_label 里的臂名分组（single / multi-noreview / multi / supervisor）；
- suite D 只有一个变体，直接汇总。
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUMMARY = ROOT / "benchmarks" / "results" / "summary.csv"

E_ARMS = ("multi-noreview", "supervisor", "single", "multi")
E_METRICS = ("success_rate", "total_tokens", "avg_duration_s")
D_METRICS = ("generation_rate", "collected_rate", "success_rate", "total_tokens", "avg_duration_s")


def _arm_of(label: str) -> str:
    for arm in E_ARMS:
        if f"-E-{arm}-" in label:
            return arm
    return "unknown"


def _numbers(rows: list[dict[str, str]], metric: str) -> list[float]:
    values = []
    for row in rows:
        raw = (row.get(metric) or "").strip()
        if not raw:
            continue
        try:
            values.append(float(raw))
        except ValueError:
            continue
    return values


def _summarise(rows: list[dict[str, str]], metrics: tuple[str, ...]) -> dict[str, dict[str, float]]:
    summary: dict[str, dict[str, float]] = {}
    for metric in metrics:
        values = _numbers(rows, metric)
        if not values:
            continue
        summary[metric] = {
            "mean": statistics.mean(values),
            "min": min(values),
            "max": max(values),
            "n": len(values),
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="汇总多次运行的均值")
    parser.add_argument("--suite", choices=("E", "D"), required=True)
    parser.add_argument("--status", default="final", help="只统计该 status 的行（默认 final）")
    parser.add_argument(
        "--dataset-version",
        default="",
        help="只统计指定数据集版本（如 v0.4）；不传则统计全部版本",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    if not SUMMARY.is_file():
        raise SystemExit(f"missing {SUMMARY}")
    with SUMMARY.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = [row for row in csv.DictReader(handle) if row.get("suite") == args.suite]
    rows = [row for row in rows if row.get("status") == args.status]
    if args.dataset_version:
        rows = [row for row in rows if row.get("dataset_version") == args.dataset_version]
    if not rows:
        raise SystemExit(f"no {args.suite} rows with status={args.status}")

    if args.suite == "E":
        grouped: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            grouped.setdefault(_arm_of(row["run_label"]), []).append(row)
        result = {arm: _summarise(items, E_METRICS) for arm, items in grouped.items()}
        result = {arm: value for arm, value in result.items() if arm != "unknown"}
    else:
        result = {"D": _summarise(rows, D_METRICS)}

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    print(f"# {args.suite} 组多次运行汇总（status={args.status}）\n")
    if args.suite == "E":
        print("| 臂 | 运行次数 | 成功率（均值 / 区间） | tokens（均值） | 时延（均值） |")
        print("|---|---:|---:|---:|---:|")
        for arm, metrics in result.items():
            success = metrics.get("success_rate", {})
            tokens = metrics.get("total_tokens", {})
            duration = metrics.get("avg_duration_s", {})
            print(
                f"| {arm} | {int(success.get('n', 0))} | "
                f"{success.get('mean', 0):.4f} "
                f"({success.get('min', 0):.4f}–{success.get('max', 0):.4f}) | "
                f"{tokens.get('mean', 0):.0f} | {duration.get('mean', 0):.2f}s |"
            )
    else:
        metrics = result["D"]
        print("| 指标 | 均值 | 区间 | 运行次数 |")
        print("|---|---:|---:|---:|")
        for key, label in (
            ("generation_rate", "生成成功率"),
            ("collected_rate", "编译/收集通过率"),
            ("success_rate", "测试通过率"),
            ("total_tokens", "tokens"),
            ("avg_duration_s", "平均耗时 (s)"),
        ):
            item = metrics.get(key)
            if not item:
                continue
            print(
                f"| {label} | {item['mean']:.4f} | {item['min']:.4f}–{item['max']:.4f} | {int(item['n'])} |"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())

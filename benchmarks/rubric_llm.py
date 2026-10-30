#!/usr/bin/env python3
"""用当前 LLM 生成 E 组 rubric 预标注（agent_review_llm.csv）。

rubric 明确要求 LLM 预标注**不能**写进 `agent_review.csv`；本脚本只产出草稿，
供人工逐行复核之后抄进正式文件，或直接用 `score.py --review` 看草案汇总。

用法：

    backend/.venv/Scripts/python.exe benchmarks/rubric_llm.py \
        benchmarks/results/2026-10-30-E-single-kb-ab2
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import sys
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.agents.gateway import LLMGateway  # noqa: E402
from app.ai.runtime import env_config  # noqa: E402

DEFAULT_TASKS = REPO_ROOT / "benchmarks" / "datasets" / "agent_tasks.json"
DEFAULT_BASE_URL = "http://127.0.0.1:8000"
OUTPUT_NAME = "agent_review_llm.csv"

SYSTEM_PROMPT = """你是代码评审员，按给定 rubric 给"自动改码任务"打分。
只依据任务目标、验收要点、diff、测试结果和引用来判断，不要臆测评测集之外的实现。
所有分数必须是整数；理由写一句可复核的话。只输出 JSON，不要 markdown 代码块。"""

RUBRIC = """维度：
- correctness（0-2）：0=没解决/改错/引入新缺陷；1=部分满足，主路径可用但有遗漏；2=完整满足验收要点且无回归。
- minimality（0-2）：0=大量无关改动；1=少量无关或范围偏大；2=只改与任务直接相关的文件与函数。
- test_result（0-2）：0=落盘后测试失败或没有跑起来；1=测试通过但该补的测试没补；2=测试通过且覆盖目标行为。
- hallucination（0-1）：0=编造了不存在的文件/符号/测试结论；1=没有编造。
成功判定：correctness=2 且 test_result=2 且 hallucination=1。"""


def api(base_url: str, path: str) -> Any:
    with urllib.request.urlopen(f"{base_url}{path}", timeout=60) as response:
        return json.load(response)


def load_tasks(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {item["id"]: item for item in data.get("items", [])}


def build_prompt(row: dict[str, str], task: dict[str, Any], run: dict[str, Any], diff: str) -> str:
    result = run.get("result") or {}
    citations = result.get("citations") or []
    citation_lines = "\n".join(
        f"- {item.get('path')}:{item.get('start_line')}-{item.get('end_line')}"
        for item in citations[:10]
    ) or "(none)"
    answer = str(result.get("answer") or "")[:1500]
    return f"""{RUBRIC}

任务 ID：{row["id"]}
任务目标：{task.get("goal") or run.get("goal")}
任务类别：{task.get("category", "")}
验收要点（notes）：{task.get("notes", "")}

运行状态：{row.get("status")}；是否落盘：{row.get("applied")}
落盘前测试：{row.get("test_before")}
落盘后测试：{row.get("test_after")}
失败原因：{row.get("error") or "(none)"}

最终 diff（可能被截断）：
{diff[:6000] or "(no diff)"}

Agent 结论：
{answer or "(empty)"}

引用的文件位置：
{citation_lines}

请输出 JSON：
{{"correctness": 0-2, "minimality": 0-2, "test_result": 0-2, "hallucination": 0-1, "note": "一句话理由"}}"""


def parse_scores(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError(f"no JSON in model output: {text[:200]}")
    data = json.loads(match.group(0))
    return {
        "correctness": _clamp(data.get("correctness"), 0, 2),
        "minimality": _clamp(data.get("minimality"), 0, 2),
        "test_result": _clamp(data.get("test_result"), 0, 2),
        "hallucination": _clamp(data.get("hallucination"), 0, 1),
        "note": str(data.get("note") or "")[:300],
    }


def _clamp(value: Any, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return low
    return max(low, min(high, number))


async def judge_all(run_dir: Path, tasks_path: Path, base_url: str) -> Path:
    analysis = run_dir / "agent_analysis.csv"
    if not analysis.is_file():
        raise SystemExit(f"missing {analysis}")
    tasks = load_tasks(tasks_path)
    rows = list(csv.DictReader(analysis.open(encoding="utf-8-sig", newline="")))
    if not rows:
        raise SystemExit("analysis csv has no rows")

    gateway = LLMGateway(env_config())
    if not gateway.configured:
        raise SystemExit("LLM is not configured; set it in .env or Settings first")

    output = run_dir / OUTPUT_NAME
    fieldnames = ["task_id", "arm", "correctness", "minimality", "test_result", "hallucination", "note"]
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for index, row in enumerate(rows, start=1):
            task = tasks.get(row["id"], {})
            run_id = row.get("run_id")
            run: dict[str, Any] = {}
            diff = ""
            if run_id:
                try:
                    run = api(base_url, f"/api/agent-runs/{run_id}")
                    diff = str(api(base_url, f"/api/agent-runs/{run_id}/diff").get("diff") or "")
                except Exception as exc:  # 网络/服务问题不该中断整批
                    print(f"[warn] {row['id']}: cannot load run ({exc})", file=sys.stderr)
            try:
                completion = await gateway.complete(
                    [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": build_prompt(row, task, run, diff)},
                    ],
                    temperature=0,
                    max_tokens=400,
                )
                scores = parse_scores(completion.content)
            except Exception as exc:
                print(f"[warn] {row['id']}: judge failed ({exc})", file=sys.stderr)
                scores = {
                    "correctness": 0,
                    "minimality": 0,
                    "test_result": 0,
                    "hallucination": 1,
                    "note": f"judge failed: {str(exc)[:120]}",
                }
            arm = row.get("arm") or row.get("agent_mode") or "single"
            writer.writerow({"task_id": row["id"], "arm": arm, **scores})
            print(f"[{index}/{len(rows)}] {row['id']} -> {scores['correctness']}/{scores['minimality']}/"
                  f"{scores['test_result']}/{scores['hallucination']}", flush=True)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="E 组 rubric LLM 预标注（草稿）")
    parser.add_argument("run_dir", help="benchmarks/results/<run_label>")
    parser.add_argument("--tasks", default=str(DEFAULT_TASKS))
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    output = asyncio.run(judge_all(Path(args.run_dir), Path(args.tasks), args.base_url))
    print(f"written: {output}")
    print(f"next: python benchmarks/score.py {args.run_dir} --review {output.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

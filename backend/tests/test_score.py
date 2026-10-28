from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("bench_score", ROOT / "benchmarks" / "score.py")
assert SPEC and SPEC.loader
score = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(score)


def _write(path: Path, rows: list[dict[str, str]]) -> None:
    fields = [
        "task_id",
        "arm",
        "correctness",
        "minimality",
        "test_result",
        "hallucination",
        "note",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def _row(task_id: str, arm: str, scores: tuple[int, int, int, int]) -> dict[str, str]:
    correctness, minimality, test_result, hallucination = scores
    return {
        "task_id": task_id,
        "arm": arm,
        "correctness": str(correctness),
        "minimality": str(minimality),
        "test_result": str(test_result),
        "hallucination": str(hallucination),
    }


def test_missing_score_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "agent_review.csv"
    _write(
        path,
        [
            _row("t1", "multi", (2, 2, 2, 1)),
            {**_row("t2", "multi", (1, 1, 1, 1)), "test_result": ""},
        ],
    )

    with pytest.raises(score.ScoreError) as excinfo:
        score.load_review(path)

    assert "t2: test_result is empty" in str(excinfo.value)


def test_out_of_range_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "agent_review.csv"
    _write(path, [_row("t1", "multi", (3, 2, 2, 1))])

    with pytest.raises(score.ScoreError) as excinfo:
        score.load_review(path)

    assert "outside 0..2" in str(excinfo.value)


def test_success_denominator_and_means(tmp_path: Path) -> None:
    path = tmp_path / "agent_review.csv"
    _write(
        path,
        [
            _row("t1", "multi", (2, 2, 2, 1)),  # success
            _row("t2", "multi", (1, 1, 2, 1)),  # not success (correctness)
            _row("t3", "single", (2, 1, 1, 0)),  # not success (test + hallucination)
        ],
    )

    rows = score.load_review(path)
    summary = {item["arm"]: item for item in score.summarize(rows)}

    assert summary["multi"]["tasks"] == 2
    assert summary["multi"]["successes"] == 1
    assert summary["multi"]["success_rate"] == 0.5
    assert summary["multi"]["correctness_mean"] == 1.5
    assert summary["multi"]["test_result_mean"] == 2.0
    assert summary["multi"]["hallucination_rate"] == 0.0

    assert summary["single"]["successes"] == 0
    assert summary["single"]["hallucination_rate"] == 1.0
    assert summary["ALL"]["tasks"] == 3
    assert summary["ALL"]["successes"] == 1
    assert summary["ALL"]["success_rate"] == pytest.approx(1 / 3)


def test_empty_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "agent_review.csv"
    _write(path, [])

    with pytest.raises(score.ScoreError) as excinfo:
        score.load_review(path)

    assert "no task rows" in str(excinfo.value)

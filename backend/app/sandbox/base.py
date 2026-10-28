from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.models.enums import TestStatus

MAX_OUTPUT_CHARS = 200_000

_TARGET_PATTERN = re.compile(r"^[\w./:\\#\[\]-]+$")


def validate_target(target: str | None) -> str | None:
    """Validate a test target before it reaches pytest or Maven.

    Targets are relative paths or node ids. Reject absolute paths, parent
    traversal, shell metacharacters and anything outside the safe alphabet.
    """

    if target is None:
        return None
    value = target.strip()
    if not value:
        return None
    if len(value) > 300:
        raise ValueError("test target is too long")
    if not _TARGET_PATTERN.fullmatch(value):
        raise ValueError("test target contains unsupported characters")
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        raise ValueError("test target must be relative to the workspace")
    if ".." in re.split(r"[\\/]", value):
        raise ValueError("test target must not escape the workspace")
    return value


@dataclass(slots=True)
class SandboxResult:
    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    summary: dict[str, Any] = field(default_factory=dict)


class SandboxRunner(ABC):
    @abstractmethod
    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        raise NotImplementedError


def truncate_output(value: str) -> str:
    if len(value) <= MAX_OUTPUT_CHARS:
        return value
    return value[:MAX_OUTPUT_CHARS] + "\n...[truncated]"


def parse_summary(language: str, stdout: str, stderr: str, exit_code: int) -> dict[str, Any]:
    output = f"{stdout}\n{stderr}"
    summary: dict[str, Any] = {}
    if language == "python":
        passed = re.search(r"(\d+) passed", output)
        failed = re.search(r"(\d+) failed", output)
        errors = re.search(r"(\d+) error", output)
        skipped = re.search(r"(\d+) skipped", output)
        if passed:
            summary["passed"] = int(passed.group(1))
        if failed:
            summary["failed"] = int(failed.group(1))
        if errors:
            summary["errors"] = int(errors.group(1))
        if skipped:
            summary["skipped"] = int(skipped.group(1))
    elif language == "java":
        matches = re.findall(
            r"Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)",
            output,
        )
        if matches:
            # Surefire prints one line per test class and a final total; the
            # last match is the aggregate.
            total, failures, errors, skipped = (int(value) for value in matches[-1])
            summary.update(
                {
                    "total": total,
                    "failed": failures,
                    "errors": errors,
                    "skipped": skipped,
                    "passed": total - failures - errors - skipped,
                }
            )
    summary["exit_code"] = exit_code
    summary.setdefault("passed", 0)
    summary.setdefault("failed", 0)
    return summary


def status_for(exit_code: int, timed_out: bool) -> str:
    if timed_out:
        return TestStatus.TIMEOUT.value
    if exit_code == 0:
        return TestStatus.PASSED.value
    # 127: command not found; 137: killed (usually OOM). These are environment
    # failures, not test failures, and must stay distinguishable.
    if exit_code in (127, 137):
        return TestStatus.ERROR.value
    return TestStatus.FAILED.value

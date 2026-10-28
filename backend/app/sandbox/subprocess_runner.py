from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from pathlib import Path

from app.kb.registry import get_plugin
from app.sandbox.base import (
    SandboxResult,
    SandboxRunner,
    parse_summary,
    status_for,
    truncate_output,
    validate_target,
)

_SENSITIVE_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def _maven_prefix() -> list[str]:
    executable = shutil.which("mvn") or "mvn"
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        # CreateProcess cannot start a batch file directly; cmd.exe is the
        # only launcher. Targets are validated before they reach this point.
        comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        return [comspec, "/d", "/c", executable]
    return [executable]


def build_command(language: str, target: str | None) -> list[str]:
    target = validate_target(target)
    if language == "python":
        command = [sys.executable, "-m", "pytest", "-q"]
        if target:
            command.append(target)
        return command
    if language == "java":
        # Keep Maven's summary lines; -q would hide "Tests run: ...".
        command = [*_maven_prefix(), "-B", "test"]
        if target:
            command.append(f"-Dtest={target}")
        return command
    plugin = get_plugin(language)
    if plugin is None:
        raise ValueError(f"unsupported language: {language}")
    command = list(plugin.test_command)
    if target:
        command.append(target)
    return command


def sanitized_environment() -> dict[str, str]:
    environment: dict[str, str] = {}
    for key, value in os.environ.items():
        if any(marker in key.upper() for marker in _SENSITIVE_MARKERS):
            continue
        environment[key] = value
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["NO_COLOR"] = "1"
    return environment


class SubprocessRunner(SandboxRunner):
    """Development runner: no network isolation and no root drop.

    It is intentionally simple; the Docker runner is the demo-grade sandbox.
    """

    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        command = build_command(language, target)
        started = time.perf_counter()
        timed_out = False
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(workspace_root),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=sanitized_environment(),
            )
        except FileNotFoundError as exc:
            return SandboxResult(
                status=status_for(127, False),
                exit_code=127,
                stdout="",
                stderr=f"command not found: {exc}",
                duration_ms=0,
                summary={"error": "command_not_found"},
            )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout_seconds
            )
            exit_code = process.returncode or 0
        except asyncio.TimeoutError:
            timed_out = True
            process.kill()
            stdout_bytes, stderr_bytes = await process.communicate()
            exit_code = -1

        duration_ms = int((time.perf_counter() - started) * 1000)
        stdout = truncate_output(stdout_bytes.decode("utf-8", "replace"))
        stderr = truncate_output(stderr_bytes.decode("utf-8", "replace"))
        return SandboxResult(
            status=status_for(exit_code, timed_out),
            exit_code=None if timed_out else exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            summary=parse_summary(language, stdout, stderr, exit_code),
        )

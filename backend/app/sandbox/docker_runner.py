from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from pathlib import Path

from app.core.config import settings
from app.core.security import should_ignore_path
from app.sandbox.base import (
    SandboxResult,
    SandboxRunner,
    parse_summary,
    status_for,
    truncate_output,
    validate_target,
)

_IGNORE_NAMES = shutil.ignore_patterns(
    ".git", "node_modules", "__pycache__", ".venv", "venv", "target", "build", "dist"
)


def stage_workspace(workspace_root: Path, workdir: Path) -> None:
    """Copy the workspace into the sandbox staging directory.

    symlinks=True keeps links as links: the default (dereferencing) would copy
    the *targets* of repository symlinks into the container — including files
    outside the workspace (audit finding 5). _IGNORE_NAMES still prunes
    basenames; a preserved link simply dangles inside the container instead of
    leaking host content into it.
    """
    shutil.copytree(
        workspace_root,
        workdir,
        ignore=_IGNORE_NAMES,
        dirs_exist_ok=True,
        symlinks=True,
    )


class DockerRunner(SandboxRunner):
    """Runs the test command inside a throwaway container with no network."""

    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        image = (
            settings.sandbox_python_image
            if language == "python"
            else settings.sandbox_java_image
        )
        memory = (
            settings.sandbox_memory_python if language == "python" else settings.sandbox_memory_java
        )
        target = validate_target(target)
        temp_dir = Path(tempfile.mkdtemp(prefix="codehive-sandbox-"))
        workdir = temp_dir / "workspace"
        try:
            stage_workspace(workspace_root, workdir)
            command = self._container_command(language, image, memory, target, workdir)
            started = time.perf_counter()
            timed_out = False
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout_bytes, stderr_bytes = await asyncio.wait_for(
                    process.communicate(), timeout=timeout_seconds + 10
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
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _container_command(
        self,
        language: str,
        image: str,
        memory: str,
        target: str | None,
        workdir: Path,
    ) -> list[str]:
        cache_args: list[str] = []
        if language == "python":
            inner = ["python", "-m", "pytest"]
            if target:
                inner.append(target)
        else:
            # The image warms ~/.m2 at build time; -o makes the offline
            # contract explicit instead of silently reaching for the network.
            inner = ["mvn", "-B", "-o", "test"]
            if target:
                inner.append(f"-Dtest={target}")
            cache_args = [
                "-v",
                f"{settings.sandbox_java_cache_volume}:/home/runner/.m2",
            ]
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--memory",
            memory,
            "--cpus",
            "2",
            "--pids-limit",
            "256",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,size=256m",
            *cache_args,
            "-v",
            f"{workdir}:/workspace:rw",
            "-w",
            "/workspace",
            image,
            *inner,
        ]

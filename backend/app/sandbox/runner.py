from __future__ import annotations

from app.core.config import get_settings
from app.harness.sandbox import SandboxUnavailableError, probe_sandbox
from app.sandbox.base import SandboxRunner
from app.sandbox.docker_runner import DockerRunner
from app.sandbox.subprocess_runner import SubprocessRunner


def get_runner() -> SandboxRunner:
    mode = get_settings().sandbox_mode.lower()
    if mode == "docker":
        probe = probe_sandbox()
        if not probe.full:
            raise SandboxUnavailableError(
                f"Docker sandbox unavailable (fail-closed): {probe.reason}"
            )
        return DockerRunner()
    return SubprocessRunner()

from __future__ import annotations

import sys
from pathlib import Path
import pytest

from app.harness.contracts import Enforcement
from app.harness.execution import (
    ExecutionOrigin,
    ExecutionRequest,
    ExecutionResult,
    ExecutionService,
    normalize_command,
)
from app.harness.sandbox import (
    CommandResult,
    DockerSandbox,
    SandboxAvailability,
    SandboxUnavailableError,
    SubprocessSandbox,
)


def test_normalize_command() -> None:
    assert normalize_command("python -m pytest") == ["python", "-m", "pytest"]
    assert normalize_command(["pytest", "-v"]) == ["pytest", "-v"]
    with pytest.raises(ValueError):
        normalize_command("")
    with pytest.raises(ValueError):
        normalize_command([])


@pytest.mark.asyncio
async def test_execution_service_blocks_dangerous_commands(tmp_path: Path) -> None:
    svc = ExecutionService(sandbox_mode="subprocess")
    req = ExecutionRequest(
        command="rm -rf /tmp/test",
        cwd=tmp_path,
        origin=ExecutionOrigin.SKILL_COMMAND,
    )
    result = await svc.execute(req)
    assert result.ok is False
    assert result.returncode == -1
    assert "dangerous command pattern detected" in result.stderr
    assert result.warning == "危险命令已被安全策略拦截"


@pytest.mark.asyncio
async def test_execution_service_subprocess_mode_adds_warning(tmp_path: Path) -> None:
    svc = ExecutionService(sandbox_mode="subprocess")
    req = ExecutionRequest(
        command=["python", "-c", "print('hello_sandbox')"],
        cwd=tmp_path,
        origin=ExecutionOrigin.AGENT_TOOL,
    )
    result = await svc.execute(req)
    assert result.ok is True
    assert "hello_sandbox" in result.stdout
    assert result.enforcement == Enforcement.PARTIAL
    assert result.sandbox_mode == "subprocess"
    assert "未隔离" in (result.warning or "")


@pytest.mark.asyncio
async def test_execution_service_docker_fail_closed_when_unavailable(tmp_path: Path) -> None:
    class FailingDocker(DockerSandbox):
        def availability(self) -> SandboxAvailability:
            return SandboxAvailability(full=False, partial=True, reason="docker daemon down")

    svc = ExecutionService(
        sandbox_mode="docker",
        docker_provider=FailingDocker(),
    )
    req = ExecutionRequest(
        command=["pytest"],
        cwd=tmp_path,
        origin=ExecutionOrigin.TEST,
    )
    with pytest.raises(SandboxUnavailableError, match="fail-closed"):
        await svc.execute(req)


@pytest.mark.asyncio
async def test_execution_service_docker_mode_full_enforcement(tmp_path: Path) -> None:
    class MockSuccessDocker(DockerSandbox):
        def availability(self) -> SandboxAvailability:
            return SandboxAvailability(full=True, partial=True, reason="ok")

        async def run_command(self, command, *, cwd=None, timeout_s=30.0):
            return CommandResult(
                returncode=0,
                stdout="test_passed",
                stderr="",
                duration_s=0.2,
                enforcement=Enforcement.FULL,
                timed_out=False,
            )

    svc = ExecutionService(
        sandbox_mode="docker",
        docker_provider=MockSuccessDocker(),
    )
    req = ExecutionRequest(
        command=["pytest", "-k", "math"],
        cwd=tmp_path,
        origin=ExecutionOrigin.TEST,
    )
    result = await svc.execute(req)
    assert result.ok is True
    assert result.stdout == "test_passed"
    assert result.enforcement == Enforcement.FULL
    assert result.sandbox_mode == "docker"
    assert result.warning is None


def test_normalize_command_strips_windows_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.harness.execution.os.name", "nt")
    cmd = '"D:\\Program Files\\Python\\python.exe" "C:\\work dir\\hook.py" --flag'
    assert normalize_command(cmd) == [
        "D:\\Program Files\\Python\\python.exe",
        "C:\\work dir\\hook.py",
        "--flag",
    ]


@pytest.mark.asyncio
async def test_execution_service_passes_stdin_to_subprocess(tmp_path: Path) -> None:
    svc = ExecutionService(sandbox_mode="subprocess")
    req = ExecutionRequest(
        command=[sys.executable, "-c", "import sys; print(sys.stdin.read().strip().upper())"],
        cwd=tmp_path,
        origin=ExecutionOrigin.HOOK,
        stdin="hello_hook\n",
    )
    result = await svc.execute(req)
    assert result.ok is True
    assert "HELLO_HOOK" in result.stdout

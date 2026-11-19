"""统一执行服务 (ExecutionService)。

收口 CodeHive 所有外部进程执行入口（测试运行器、Agent 工具、技能命令、hooks、console），
统一实施：
1. 参数归一化（argv 列表，shell=False）；
2. 危险命令与路径越界策略拦截；
3. 沙箱环境路由（Docker full 隔离 vs Subprocess partial 降级，fail-closed）；
4. 审计记账与非隔离安全警示。
"""

from __future__ import annotations

import logging
import os
import shlex
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from app.core.config import settings
from app.harness.contracts import Enforcement
from app.harness.sandbox import (
    DockerSandbox,
    SandboxAvailability,
    SandboxProvider,
    SandboxUnavailableError,
    SubprocessSandbox,
)
from app.skills.commands import is_dangerous_command

logger = logging.getLogger(__name__)


class ExecutionOrigin(str, Enum):
    TEST = "test"
    AGENT_TOOL = "agent_tool"
    SKILL_COMMAND = "skill_command"
    HOOK = "hook"
    CONSOLE = "console"


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    command: Sequence[str] | str
    cwd: Path | str
    origin: ExecutionOrigin | str
    timeout_s: float = 30.0
    stdin: str | None = None
    language: str | None = None
    allow_dangerous: bool = False
    extra_env: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool
    enforcement: Enforcement
    sandbox_mode: str
    warning: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_s": self.duration_s,
            "timed_out": self.timed_out,
            "enforcement": self.enforcement.value,
            "sandbox_mode": self.sandbox_mode,
            "warning": self.warning,
        }


def normalize_command(command: Sequence[str] | str) -> list[str]:
    """把命令安全转为 argv 数组；防止 shell 字符串注入。"""
    if isinstance(command, str):
        cleaned = command.strip()
        if not cleaned:
            raise ValueError("command must not be empty")
        try:
            is_windows = os.name == "nt"
            argv = shlex.split(cleaned, posix=not is_windows)
        except ValueError as exc:
            raise ValueError(f"failed to parse command line: {exc}") from exc
        if is_windows:
            # Windows 下 posix=False 会保留路径反斜杠，但也会把外层引号留在 token 内，
            # 直接传给 subprocess.run(..., shell=False) 会触发 WinError 5，需剥除成对引号。
            argv = [
                token[1:-1]
                if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'")
                else token
                for token in argv
            ]
        if not argv:
            raise ValueError("command must not be empty after splitting")
        return argv
    argv = [str(arg) for arg in command]
    if not argv:
        raise ValueError("command sequence must not be empty")
    return argv


class ExecutionService:
    """统一执行收口服务。"""

    def __init__(
        self,
        *,
        sandbox_mode: str | None = None,
        docker_provider: SandboxProvider | None = None,
        subprocess_provider: SandboxProvider | None = None,
    ) -> None:
        self._mode = (sandbox_mode or settings.sandbox_mode or "subprocess").lower()
        self._docker = docker_provider or DockerSandbox(
            docker_bin="docker",
            image=settings.sandbox_python_image,
        )
        self._subprocess = subprocess_provider or SubprocessSandbox()

    @property
    def sandbox_mode(self) -> str:
        return self._mode

    def probe(self) -> SandboxAvailability:
        if self._mode == "docker":
            return self._docker.availability()
        return self._subprocess.availability()

    async def execute(self, req: ExecutionRequest) -> ExecutionResult:
        started = time.monotonic()
        cwd_path = Path(req.cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=f"working directory does not exist: {cwd_path}",
                duration_s=0.0,
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning="工作目录不存在",
            )

        # 1. 参数归一化
        try:
            argv = normalize_command(req.command)
        except ValueError as exc:
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=str(exc),
                duration_s=0.0,
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning=f"命令行参数非法: {exc}",
            )

        cmd_repr = " ".join(argv)

        # 2. 危险命令策略拦截
        if not req.allow_dangerous and is_dangerous_command(cmd_repr):
            logger.warning("Execution blocked dangerous command: %s (origin=%s)", cmd_repr, req.origin)
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=f"blocked by security policy: dangerous command pattern detected in '{cmd_repr}'",
                duration_s=time.monotonic() - started,
                timed_out=False,
                enforcement=Enforcement.FULL if self._mode == "docker" else Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning="危险命令已被安全策略拦截",
            )

        # 3. 路由到沙箱 Provider
        timeout_s = max(1.0, min(float(req.timeout_s), 600.0))
        run_kwargs: dict[str, Any] = {
            "cwd": str(cwd_path),
            "timeout_s": timeout_s,
        }
        # 仅在显式提供 stdin 时透传，兼容不声明 stdin 参数的测试替身。
        if req.stdin is not None:
            run_kwargs["stdin"] = req.stdin

        if self._mode == "docker":
            availability = self._docker.availability()
            if not availability.full:
                # fail-closed: Docker 配置下不可用绝不静默降级为宿主机执行！
                msg = f"Docker sandbox unavailable (fail-closed): {availability.reason}"
                logger.error(msg)
                raise SandboxUnavailableError(msg)

            provider = self._docker
            # 如果是默认的 DockerSandbox 且指定了不同的语言镜像
            if isinstance(provider, DockerSandbox) and req.language:
                target_image = (
                    settings.sandbox_python_image
                    if req.language == "python"
                    else settings.sandbox_java_image
                    if req.language == "java"
                    else provider._image
                )
                if target_image != provider._image:
                    provider = DockerSandbox(
                        docker_bin=provider._docker_bin,
                        image=target_image,
                        runner=provider._runner,
                        probe_runner=provider._probe_runner,
                    )

            cmd_res = await provider.run_command(argv, **run_kwargs)
            return ExecutionResult(
                ok=cmd_res.ok,
                returncode=cmd_res.returncode,
                stdout=cmd_res.stdout,
                stderr=cmd_res.stderr,
                duration_s=cmd_res.duration_s,
                timed_out=cmd_res.timed_out,
                enforcement=Enforcement.FULL,
                sandbox_mode="docker",
                warning=None,
            )

        # Subprocess 模式（开发调试便利模式）
        cmd_res = await self._subprocess.run_command(argv, **run_kwargs)
        return ExecutionResult(
            ok=cmd_res.ok,
            returncode=cmd_res.returncode,
            stdout=cmd_res.stdout,
            stderr=cmd_res.stderr,
            duration_s=cmd_res.duration_s,
            timed_out=cmd_res.timed_out,
            enforcement=Enforcement.PARTIAL,
            sandbox_mode="subprocess",
            warning="执行运行在宿主机进程中（未隔离），仅供本地开发调试使用",
        )


_global_execution_service: ExecutionService | None = None


def get_execution_service() -> ExecutionService:
    global _global_execution_service
    if _global_execution_service is None:
        _global_execution_service = ExecutionService()
    return _global_execution_service

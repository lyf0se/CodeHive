"""面向 TestRun（pytest / Maven）的统一测试运行器。

将原 ``app/sandbox/``（``base``、``subprocess_runner``、``docker_runner``、
``runner``）收敛至 ``app/harness/``，统一复用 ``app.agent.sandbox.sandbox`` 提供的
环境脱敏、Docker 可用性探测与超时进程树清理能力。
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.sandbox_settings import get_effective_sandbox_mode
from app.core.security import is_repo_exec_config_trusted
from app.agent.sandbox.sandbox import (
    SandboxUnavailableError,
    _decode_process_bytes,
    _kill_process_tree,
    probe_sandbox,
    sanitized_environment,
)
from app.kb.registry import get_plugin
from app.models.enums import TestStatus

__all__ = [
    "MAX_OUTPUT_CHARS",
    "DockerRunner",
    "SandboxResult",
    "SandboxRunner",
    "SubprocessRunner",
    "build_command",
    "get_runner",
    "parse_summary",
    "sanitized_environment",
    "stage_workspace",
    "status_for",
    "truncate_output",
    "validate_target",
]

MAX_OUTPUT_CHARS = 200_000

_TARGET_PATTERN = re.compile(r"^[\w./:\\#\[\]-]+$")

_IGNORE_NAMES = shutil.ignore_patterns(
    ".git",
    ".codehive",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "target",
    "build",
    "dist",
)


def validate_target(target: str | None) -> str | None:
    """校验传入 pytest 或 Maven 的测试目标，拒绝路径逃逸与 shell 元字符。"""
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
    """一次测试沙箱执行的结果快照。"""

    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    summary: dict[str, Any] = field(default_factory=dict)


class SandboxRunner(ABC):
    """TestRun 测试运行器抽象基类。"""

    @abstractmethod
    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        """在受控环境中执行指定语言与目标的测试命令。"""
        raise NotImplementedError


def truncate_output(value: str) -> str:
    """按 ``MAX_OUTPUT_CHARS`` 上限截断过长的测试输出。"""
    if len(value) <= MAX_OUTPUT_CHARS:
        return value
    return value[:MAX_OUTPUT_CHARS] + "\n...[truncated]"


def parse_summary(
    language: str,
    stdout: str,
    stderr: str,
    exit_code: int,
) -> dict[str, Any]:
    """从 pytest / Maven 输出文本中提取测试统计摘要。"""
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
            # Surefire 会为每个测试类打印一行统计并在末尾输出总计；最后一条即汇总结果。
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
    """将退出码与超时标志映射为 ``TestStatus`` 状态值。"""
    if timed_out:
        return TestStatus.TIMEOUT.value
    if exit_code == 0:
        return TestStatus.PASSED.value
    # 127 表示命令未找到，137 表示进程被强杀（常见为 OOM）；均属环境故障而非用例失败。
    if exit_code in (127, 137):
        return TestStatus.ERROR.value
    return TestStatus.FAILED.value


def _maven_prefix() -> list[str]:
    executable = shutil.which("mvn") or "mvn"
    if os.name == "nt" and executable.lower().endswith((".cmd", ".bat")):
        # Windows 下 CreateProcess 无法直接启动批处理文件，必须经由 cmd.exe；
        # target 参数在传入前已通过 validate_target 校验。
        comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
        return [comspec, "/d", "/c", executable]
    return [executable]


def build_command(language: str, target: str | None) -> list[str]:
    """按语言与校验后的测试目标构建非交互测试命令 argv 列表。"""
    target = validate_target(target)
    if language == "python":
        command = [sys.executable, "-m", "pytest"]
        if target:
            command.append(target)
        return command
    if language == "java":
        # 保留 Maven 汇总行输出；不能加 -q，否则会隐藏 "Tests run: ..."。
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


def stage_workspace(workspace_root: Path, workdir: Path) -> None:
    """将工作区复制到容器暂存目录。

    保持 ``symlinks=True`` 不解引用符号链接，防止把工作区外部宿主文件带进容器；
    ``_IGNORE_NAMES`` 仍按名称裁剪缓存与依赖目录。
    """
    shutil.copytree(
        workspace_root,
        workdir,
        ignore=_IGNORE_NAMES,
        dirs_exist_ok=True,
        symlinks=True,
    )


class _AsyncProcessAdapter:
    """将 ``asyncio.subprocess.Process`` 适配为 ``_kill_process_tree`` 所需接口。"""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self._process = process
        self.pid = getattr(process, "pid", None)

    def poll(self) -> int | None:
        return self._process.returncode

    def kill(self) -> None:
        self._process.kill()


def _terminate_async_process(process: asyncio.subprocess.Process) -> None:
    """在异步测试超时时尽力清理整棵子进程树。"""
    if getattr(process, "returncode", None) is not None:
        return
    if getattr(process, "pid", None) is not None:
        _kill_process_tree(_AsyncProcessAdapter(process))
        return
    try:
        process.kill()
    except OSError:
        pass


async def _remove_docker_container(container_name: str | None) -> None:
    if not container_name:
        return
    try:
        rm_proc = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            container_name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(rm_proc.communicate(), timeout=5.0)
    except Exception:
        pass


async def _run_test_process(
    command: list[str],
    *,
    language: str,
    timeout: float,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    catch_not_found: bool = False,
    container_name: str | None = None,
) -> SandboxResult:
    """执行测试子进程、处理超时清理并归档输出摘要。"""
    started = time.perf_counter()
    timed_out = False
    exec_kwargs: dict[str, Any] = {
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if os.name == "nt":
        exec_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        exec_kwargs["start_new_session"] = True
    if cwd is not None:
        exec_kwargs["cwd"] = str(cwd)
    if env is not None:
        exec_kwargs["env"] = env

    try:
        process = await asyncio.create_subprocess_exec(*command, **exec_kwargs)
    except FileNotFoundError as exc:
        if not catch_not_found:
            raise
        return SandboxResult(
            status=status_for(127, False),
            exit_code=127,
            stdout="",
            stderr=f"command not found: {exc}",
            duration_ms=0,
            summary={"error": "command_not_found"},
        )

    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=timeout)
        exit_code = process.returncode or 0
    except asyncio.TimeoutError:
        timed_out = True
        _terminate_async_process(process)
        await _remove_docker_container(container_name)
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout=2.0)
        except (asyncio.TimeoutError, OSError):
            stdout_bytes, stderr_bytes = b"", b""
        exit_code = -1
    except BaseException:
        _terminate_async_process(process)
        await _remove_docker_container(container_name)
        raise

    duration_ms = int((time.perf_counter() - started) * 1000)
    stdout = truncate_output(_decode_process_bytes(stdout_bytes))
    stderr = truncate_output(_decode_process_bytes(stderr_bytes))
    return SandboxResult(
        status=status_for(exit_code, timed_out),
        exit_code=None if timed_out else exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
        summary=parse_summary(language, stdout, stderr, exit_code),
    )


class SubprocessRunner(SandboxRunner):
    """本地开发测试运行器：无网络隔离与降权，仅作开发便捷执行。"""

    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        command = build_command(language, target)
        return await _run_test_process(
            command,
            language=language,
            timeout=timeout_seconds,
            cwd=workspace_root,
            env=sanitized_environment(),
            catch_not_found=True,
        )


class DockerRunner(SandboxRunner):
    """在一次性无网络 Docker 容器中执行测试。"""

    async def run(
        self,
        workspace_root: Path,
        language: str,
        target: str | None,
        timeout_seconds: int,
    ) -> SandboxResult:
        image = (
            settings.sandbox_python_image if language == "python" else settings.sandbox_java_image
        )
        memory = (
            settings.sandbox_memory_python if language == "python" else settings.sandbox_memory_java
        )
        target = validate_target(target)
        temp_dir = Path(tempfile.mkdtemp(prefix="codehive-sandbox-"))
        workdir = temp_dir / "workspace"
        try:
            stage_workspace(workspace_root, workdir)
            container_name = f"codehive-sbx-test-{uuid.uuid4().hex[:12]}"
            command = self._container_command(
                language, image, memory, target, workdir, container_name=container_name
            )
            return await _run_test_process(
                command,
                language=language,
                timeout=timeout_seconds + 10,
                catch_not_found=False,
                container_name=container_name,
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
        *,
        container_name: str | None = None,
    ) -> list[str]:
        cache_args: list[str] = []
        if language == "python":
            inner = ["python", "-m", "pytest"]
            if target:
                inner.append(target)
        else:
            # 容器镜像在构建期已预热 ~/.m2；-o 显式声明离线模式，防止静默访问网络。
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
            *(["--name", container_name] if container_name else []),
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


def get_runner(workspace_root: Path | str | None = None) -> SandboxRunner:
    """按配置返回测试运行器；未信任仓库禁止回落到宿主 subprocess。

    测试端点会执行仓库自带的 pytest/mvn 配置（conftest.py、pom 插件），
    等价于执行仓库代码，因此必须与 hooks/mcp/skills 共用同一道信任门：
    deny 且无签名标记时 fail-closed，不再默认跑在宿主进程里。
    """
    mode = get_effective_sandbox_mode()
    if mode == "docker":
        probe = probe_sandbox()
        if not probe.full:
            raise SandboxUnavailableError(
                f"Docker sandbox unavailable (fail-closed): {probe.reason}"
            )
        return DockerRunner()
    if workspace_root is not None and not is_repo_exec_config_trusted(workspace_root):
        raise SandboxUnavailableError(
            "workspace execution config is not trusted: refusing to run repository "
            "tests on the host (fail-closed); trust the workspace or enable docker mode"
        )
    return SubprocessRunner()

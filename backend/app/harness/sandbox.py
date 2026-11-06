"""Harness v2 H3 第三刀：SandboxProvider + 执行世界（ReadOnlyView / PatchOverlay /
TestSandbox / ApplyGate）。

本模块是 harness 层切片，只做**能力探测、进程执行与文件边界**，不接数据库、不发
网络、不写 ledger，也不接入 Chat / ``!command`` / MCP / hooks 的真实调用路径。

核心语义（与 docs/25 §4.5、§7.2、§7.3、§11.1 I7/I9 对齐）：

- ``probe_sandbox`` 真实调用 ``docker version``；任何异常、非 0 退出码、超时都返回
  ``full=False``（fail-closed），不抛异常。
- ``SubprocessSandbox`` 永远 ``enforcement=partial``：它只是便利边界，不是安全边界；
  命令必须是 argv 列表，``shell=False``，超时转成 ``timed_out=True`` + ``returncode=-1``。
- ``DockerSandbox`` 在 ``availability().full=False`` 时**直接抛**
  ``SandboxUnavailableError``，绝不静默回退到 ``SubprocessSandbox``（I9）。
- ``ReadOnlyView`` 只有读方法；绝对路径、``..`` 逃逸、resolve 后越界的 symlink 一律
  ``PathEscapeError``。
- ``PatchOverlay`` 只把内容放进内存字典，**不写真实文件系统**（I7）；
  ``apply_patch`` 只支持「新增文件 / 整文件替换」子集，其它格式显式
  ``UnsupportedPatchError``，不静默忽略。
- ``TestSandbox`` 复用 ``knowledge_invariants.validate_test_target``，只允许
  ``target="patch_overlay"``；执行前把 overlay materialize 到 ``tempfile.mkdtemp()``
  目录，``finally`` 删除，绝不在真实工作区执行。
- ``ApplyGate`` 只有 ``allowed-once`` + ``human_gate_passed=True`` 才写真实工作区；
  零副作用前置，逐路径校验，写入失败尽力回滚并显式报告 partial 状态。

明确的未落地边界（本刀不声称 H3 Phase 完成，逐条见 docs/39）：

- 未接 ToolPipeline / Chat 工具 / ``!command`` / Hooks / MCP；``ApplyGate`` 不写
  ``workspace/applied`` 事件，也不触发索引增量。
- Docker 执行只做 ``--network none`` + 单目录挂载，没有 seccomp / 只读根 /
  PID / CPU 配额等加固；镜像由调用方指定。
- ``PatchOverlay`` 不支持删除、重命名、多 hunk 局部合并、二进制 patch。
- ``ApplyGate`` 的回滚是尽力而为：回滚失败时不会假装文件已恢复。
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
import tempfile
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any

from app.core.security import PathEscapeError
from app.harness.contracts import (
    ApprovalDecision,
    ApprovalOutcome,
    Enforcement,
)
from app.harness.knowledge_invariants import ensure_test_target

# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class SandboxUnavailableError(RuntimeError):
    """Docker / 完整执行世界不可用；调用方必须 fail-closed，不得降级执行。"""


class UnsupportedPatchError(ValueError):
    """``PatchOverlay.apply_patch`` 只支持新增 / 整文件替换子集，其它格式显式拒绝。"""


class PatchConflictError(ValueError):
    """patch 格式合法，但与 overlay/base 当前内容冲突（如重复新增、hunk 不匹配）。"""


class ApplyRejectedError(RuntimeError):
    """ApplyGate 的前置条件不满足；抛出时保证一个文件都没写。"""


class ApplyPathEscapeError(ApplyRejectedError, PathEscapeError):
    """ApplyGate 的路径越界拒绝：既是 apply 拒绝，也是路径守卫语义。"""


class ApplyFailedError(RuntimeError):
    """写入真实工作区时失败；``report`` 记录已写 / 已回滚 / 回滚失败的文件。"""

    def __init__(self, message: str, *, report: ApplyFailureReport) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# 能力探测
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SandboxAvailability:
    """一次能力探测的结果。

    ``full`` 表示完整执行世界（Docker）可用；``partial`` 恒为 True，因为
    subprocess 永远存在，但它只是便利边界，不是安全边界（I9）。
    """

    full: bool
    partial: bool
    reason: str

    @property
    def enforcement(self) -> Enforcement:
        return Enforcement.FULL if self.full else Enforcement.PARTIAL


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def probe_sandbox(
    *,
    docker_bin: str = "docker",
    runner: Callable[..., Any] | None = None,
) -> SandboxAvailability:
    """真实探测 ``docker version``，任何失败都 fail-closed。

    默认 runner 是 ``subprocess.run``；注入 runner 只为测试，签名需要接受
    ``[docker_bin, "version"], capture_output=True, timeout=5``。

    返回 ``full=False`` 的情况：runner 抛异常（含超时）、返回码非 0、返回对象
    没有整数 ``returncode``。本函数**永不抛出**探测失败。
    """
    if not isinstance(docker_bin, str) or not docker_bin.strip():
        return SandboxAvailability(
            full=False, partial=True, reason="docker binary name is empty"
        )
    run = runner if runner is not None else subprocess.run
    try:
        completed = run([docker_bin, "version"], capture_output=True, timeout=5)
    except subprocess.TimeoutExpired:
        return SandboxAvailability(
            full=False, partial=True, reason="docker probe timed out after 5s"
        )
    except Exception as exc:  # noqa: BLE001 - 探测失败必须 fail-closed，不能外抛
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=f"docker probe failed: {type(exc).__name__}: {exc}",
        )

    returncode = getattr(completed, "returncode", None)
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return SandboxAvailability(
            full=False,
            partial=True,
            reason="docker probe returned an object without an integer returncode",
        )
    if returncode != 0:
        stderr = _text(getattr(completed, "stderr", "")).strip()
        detail = f" (stderr: {stderr[:200]})" if stderr else ""
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=f"docker version exited with {returncode}{detail}",
        )
    return SandboxAvailability(
        full=True, partial=True, reason="docker version succeeded"
    )


# ---------------------------------------------------------------------------
# 命令执行
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandResult:
    """一次受控进程执行的结果（不可变）。

    ``timed_out=True`` 时 ``returncode`` 恒为 ``-1``；超时不会抛出异常。
    """

    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    enforcement: Enforcement
    timed_out: bool

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def _validated_command(command: Sequence[str]) -> list[str]:
    """只接受 argv 列表，绝不接受一段 shell 字符串。"""
    if isinstance(command, (str, bytes)):
        raise TypeError(
            "command must be a sequence of arguments, not a shell string; "
            "shell=False is mandatory"
        )
    argv = list(command)
    if not argv:
        raise ValueError("command must not be empty")
    for index, argument in enumerate(argv):
        if not isinstance(argument, str):
            raise TypeError(f"command argument #{index} must be str, got {type(argument).__name__}")
        if "\x00" in argument:
            raise ValueError(f"command argument #{index} contains a null byte")
    return argv


def _validate_timeout(timeout_s: float) -> float:
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool):
        raise TypeError("timeout_s must be a number")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    return float(timeout_s)


def _execute(
    argv: list[str],
    *,
    cwd: str | None,
    timeout_s: float,
    enforcement: Enforcement,
    runner: Callable[..., Any] | None = None,
) -> CommandResult:
    """同步执行（由 ``asyncio.to_thread`` 调用）；``shell=False`` 是硬约束。

    ``runner`` 只在测试里注入，默认就是 ``subprocess.run``。
    """
    started = time.monotonic()
    run = runner if runner is not None else subprocess.run
    try:
        completed = run(  # noqa: S603 - 参数为 argv 列表且 shell=False
            argv,
            cwd=cwd,
            capture_output=True,
            timeout=timeout_s,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            returncode=-1,
            stdout=_text(exc.stdout),
            stderr=_text(exc.stderr) or f"command timed out after {timeout_s:g}s",
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=True,
        )
    returncode = getattr(completed, "returncode", None)
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return CommandResult(
            returncode=-1,
            stdout=_text(getattr(completed, "stdout", "")),
            stderr="command runner returned an object without an integer returncode",
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=False,
        )
    return CommandResult(
        returncode=returncode,
        stdout=_text(getattr(completed, "stdout", "")),
        stderr=_text(getattr(completed, "stderr", "")),
        duration_s=time.monotonic() - started,
        enforcement=enforcement,
        timed_out=False,
    )


class SandboxProvider(ABC):
    """执行世界的抽象：subprocess（partial）或 Docker（full）。"""

    name: str

    @abstractmethod
    def availability(self) -> SandboxAvailability:
        """返回当前能力事实；不得把不可用伪装成可用。"""

    @abstractmethod
    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
    ) -> CommandResult:
        """在受控世界执行一条 argv 命令。"""

    @abstractmethod
    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
    ) -> CommandResult:
        """执行测试命令；``target`` 的合法性由 ``TestSandbox`` 负责。"""


class SubprocessSandbox(SandboxProvider):
    """本机 subprocess 执行：``enforcement=PARTIAL``，永远不是安全边界。"""

    name = "subprocess"

    def availability(self) -> SandboxAvailability:
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=(
                "subprocess runs on the host with no kernel isolation; "
                "enforcement is partial and must not be used as a security boundary"
            ),
        )

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
    ) -> CommandResult:
        argv = _validated_command(command)
        timeout = _validate_timeout(timeout_s)
        try:
            return await asyncio.to_thread(
                _execute,
                argv,
                cwd=cwd,
                timeout_s=timeout,
                enforcement=Enforcement.PARTIAL,
            )
        except OSError as exc:
            return CommandResult(
                returncode=-1,
                stdout="",
                stderr=f"failed to start command: {type(exc).__name__}: {exc}",
                duration_s=0.0,
                enforcement=Enforcement.PARTIAL,
                timed_out=False,
            )

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
        timeout_s: float = 120.0,
    ) -> CommandResult:
        del target  # 目标合法性由 TestSandbox 校验；provider 只负责执行
        return await self.run_command(command, cwd=cwd, timeout_s=timeout_s)


class DockerSandbox(SandboxProvider):
    """Docker 执行世界：``enforcement=FULL``。

    **fail-closed**：``availability().full=False`` 时 ``run_command`` / ``run_tests``
    直接抛 ``SandboxUnavailableError``，绝不回退到 ``SubprocessSandbox`` 静默执行。
    Docker 运行期异常消失（``OSError``）同样转为 ``SandboxUnavailableError``。
    容器固定 ``--network none``，只挂载调用方给定的 ``cwd``（默认必须显式提供）。
    """

    name = "docker"

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        image: str = "python:3.12-slim",
        probe_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
    ) -> None:
        if not isinstance(docker_bin, str) or not docker_bin.strip():
            raise ValueError("docker_bin must be a non-empty string")
        if not isinstance(image, str) or not image.strip():
            raise ValueError("image must be a non-empty string")
        self._docker_bin = docker_bin
        self._image = image
        self._probe_runner = probe_runner
        self._runner = runner

    def availability(self) -> SandboxAvailability:
        return probe_sandbox(
            docker_bin=self._docker_bin, runner=self._probe_runner
        )

    def _argv(self, command: list[str], *, cwd: str | None) -> list[str]:
        if cwd is None:
            raise ValueError(
                "DockerSandbox requires an explicit cwd to mount into the container"
            )
        resolved = Path(cwd).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"docker cwd is not a directory: {cwd}")
        return [
            self._docker_bin,
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            f"{resolved}:/workspace",
            "-w",
            "/workspace",
            self._image,
            *command,
        ]

    async def _run(
        self, argv: list[str], *, timeout_s: float
    ) -> CommandResult:
        try:
            return await asyncio.to_thread(
                _execute,
                argv,
                cwd=None,
                timeout_s=timeout_s,
                enforcement=Enforcement.FULL,
                runner=self._runner,
            )
        except OSError as exc:
            raise SandboxUnavailableError(
                "docker disappeared while starting the container "
                f"({type(exc).__name__}: {exc}); refusing to fall back to a bare shell"
            ) from exc

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
    ) -> CommandResult:
        availability = self.availability()
        if not availability.full:
            raise SandboxUnavailableError(
                f"sandbox_unavailable: {availability.reason}; "
                "refusing to execute instead of downgrading to subprocess"
            )
        argv = _validated_command(command)
        timeout = _validate_timeout(timeout_s)
        return await self._run(self._argv(argv, cwd=cwd), timeout_s=timeout)

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        del target  # 目标合法性由 TestSandbox 校验；provider 只负责执行
        return await self.run_command(command, cwd=cwd, timeout_s=timeout_s)


# ---------------------------------------------------------------------------
# ReadOnlyView
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileStat:
    """``ReadOnlyView.stat`` 的结果（只读快照，不暴露可变句柄）。"""

    path: str
    size: int
    mtime: float
    is_file: bool
    is_dir: bool


def _normalize_relative(relative_path: str | Path) -> str:
    """把相对路径规范成 POSIX 风格；拒绝绝对路径、``..`` 与空路径。"""
    if not isinstance(relative_path, (str, Path)):
        raise TypeError("relative path must be str or Path")
    raw = str(relative_path)
    if not raw.strip():
        raise PathEscapeError("relative path must not be empty")
    if "\x00" in raw:
        raise PathEscapeError("path contains a null byte")
    if raw.startswith(("/", "\\")):
        raise PathEscapeError(f"absolute paths are not allowed: {raw!r}")
    windows = PureWindowsPath(raw)
    if windows.drive or windows.root or windows.is_absolute():
        raise PathEscapeError(f"absolute paths are not allowed: {raw!r}")
    parts = [part for part in raw.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts:
        raise PathEscapeError(f"relative path must not be empty: {raw!r}")
    if any(part == ".." for part in parts):
        raise PathEscapeError(f"path escapes root: {raw!r}")
    return "/".join(parts)


def _resolve_in_root(root: Path, relative_path: str | Path) -> Path:
    """规范路径后 resolve，并断言结果仍在 root 内（symlink 逃逸同样被拒绝）。"""
    normalized = _normalize_relative(relative_path)
    candidate = (root / normalized).resolve()
    if candidate != root and root not in candidate.parents:
        raise PathEscapeError(f"path escapes root through a symlink: {relative_path!r}")
    return candidate


class ReadOnlyView:
    """绑定真实工作区 root 的只读视图：只有读方法，没有任何写方法。"""

    def __init__(self, root: Path) -> None:
        resolved = Path(root).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"ReadOnlyView root is not a directory: {root}")
        self._root = resolved

    @property
    def root(self) -> Path:
        return self._root

    def __repr__(self) -> str:
        return f"ReadOnlyView(root={str(self._root)!r})"

    def read(self, relative_path: str) -> str:
        target = _resolve_in_root(self._root, relative_path)
        if not target.exists():
            raise FileNotFoundError(f"no such file in read-only view: {relative_path!r}")
        if target.is_dir():
            raise IsADirectoryError(f"path is a directory: {relative_path!r}")
        return target.read_text(encoding="utf-8")

    def list_files(self, pattern: str = "**/*") -> list[str]:
        """按 glob 列出文件；越界 symlink 被跳过，不跟随到 root 之外。"""
        normalized = _normalize_relative(pattern)
        found: list[str] = []
        for candidate in self._root.glob(normalized):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved != self._root and self._root not in resolved.parents:
                continue
            if not resolved.is_file():
                continue
            try:
                relative = candidate.relative_to(self._root).as_posix()
            except ValueError:
                continue
            found.append(relative)
        return sorted(dict.fromkeys(found))

    def exists(self, relative_path: str) -> bool:
        return _resolve_in_root(self._root, relative_path).exists()

    def stat(self, relative_path: str) -> FileStat:
        target = _resolve_in_root(self._root, relative_path)
        if not target.exists():
            raise FileNotFoundError(f"no such file in read-only view: {relative_path!r}")
        stat_result = target.stat()
        return FileStat(
            path=target.relative_to(self._root).as_posix(),
            size=stat_result.st_size,
            mtime=stat_result.st_mtime,
            is_file=target.is_file(),
            is_dir=target.is_dir(),
        )


# ---------------------------------------------------------------------------
# PatchOverlay
# ---------------------------------------------------------------------------

_BEGIN_PATCH = "*** Begin Patch"
_END_PATCH = "*** End Patch"
_ADD_FILE = "*** Add File: "
_UPDATE_FILE = "*** Update File: "
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _join_lines(lines: Sequence[str]) -> str:
    """把行列表还原成文本；非空内容统一带一个结尾换行。"""
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _content_lines(content: str) -> list[str]:
    return content.splitlines()


def _strip_diff_path(raw: str, prefix: str) -> str:
    candidate = raw.split("\t")[0].strip()
    marker = f"{prefix}/"
    if candidate.startswith(marker):
        return candidate[len(marker) :]
    return candidate


class PatchOverlay:
    """纯内存覆盖层：``write`` 只改内存字典，绝不落盘（I7）。

    读取顺序是 overlay → base（``ReadOnlyView``）。``apply_patch`` 只支持：

    - ``*** Begin Patch`` 风格里的 ``*** Add File:``（新增）与
      ``*** Update File:``（整文件替换）；
    - unified diff 的单个「整文件替换」hunk（``@@ -1,N +1,M @@`` 或新增文件的
      ``@@ -0,0 +1,M @@``）。

    其它格式（删除、重命名、多 hunk 局部修改、二进制）一律
    ``UnsupportedPatchError``，绝不静默忽略。
    """

    def __init__(self, base: ReadOnlyView | None = None) -> None:
        if base is not None and not isinstance(base, ReadOnlyView):
            raise TypeError("base must be a ReadOnlyView or None")
        self._base = base
        self._files: dict[str, str] = {}

    @property
    def base(self) -> ReadOnlyView | None:
        return self._base

    def __repr__(self) -> str:
        return f"PatchOverlay(base={self._base!r}, changed={self.changed_paths()!r})"

    def write(self, relative_path: str, content: str) -> None:
        if not isinstance(content, str):
            raise TypeError("overlay content must be str")
        normalized = _normalize_relative(relative_path)
        self._files[normalized] = content

    def read(self, relative_path: str) -> str:
        normalized = _normalize_relative(relative_path)
        if normalized in self._files:
            return self._files[normalized]
        if self._base is not None:
            return self._base.read(normalized)
        raise FileNotFoundError(f"path is not present in the overlay: {relative_path!r}")

    def exists(self, relative_path: str) -> bool:
        normalized = _normalize_relative(relative_path)
        if normalized in self._files:
            return True
        return self._base.exists(normalized) if self._base is not None else False

    def files(self) -> dict[str, str]:
        """overlay 内容的浅拷贝；materialize / apply 只读这里。"""
        return dict(self._files)

    def changed_paths(self) -> list[str]:
        return sorted(self._files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_root": str(self._base.root) if self._base is not None else None,
            "files": dict(self._files),
            "changed_paths": self.changed_paths(),
        }

    # -- patch 解析 -------------------------------------------------------

    def apply_patch(self, patch_text: str) -> list[str]:
        """应用最小 patch 子集；格式错误 / 冲突时不修改 overlay 并抛异常。"""
        if not isinstance(patch_text, str):
            raise TypeError("patch_text must be str")
        changes = self._parse_patch(patch_text)
        if not changes:
            raise UnsupportedPatchError("patch does not contain any file change")
        # 先全量校验，再一次性提交，避免半应用状态。
        staged: dict[str, str] = {}
        for path, content in changes:
            if path in staged:
                raise UnsupportedPatchError(
                    f"patch changes the same path more than once: {path!r}"
                )
            staged[path] = content
        self._files.update(staged)
        return sorted(staged)

    def _known_content(self, path: str) -> str | None:
        if path in self._files:
            return self._files[path]
        if self._base is not None and self._base.exists(path):
            return self._base.read(path)
        return None

    def _parse_patch(self, patch_text: str) -> list[tuple[str, str]]:
        lines = patch_text.splitlines()
        first = next((line for line in lines if line.strip()), "")
        if first.startswith(_BEGIN_PATCH):
            return self._parse_star_patch(lines)
        if first.startswith("--- ") or first.startswith("diff --git "):
            return self._parse_unified_diff(lines)
        raise UnsupportedPatchError(
            "unsupported patch format: expected '*** Begin Patch' or a unified diff "
            "starting with '--- a/<path>'"
        )

    def _parse_star_patch(self, lines: Sequence[str]) -> list[tuple[str, str]]:
        index = 0
        # 跳过 Begin Patch 之前的空行
        while index < len(lines) and not lines[index].strip():
            index += 1
        if index >= len(lines) or not lines[index].startswith(_BEGIN_PATCH):
            raise UnsupportedPatchError("missing '*** Begin Patch' marker")
        index += 1
        changes: list[tuple[str, str]] = []
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                index += 1
                continue
            if line.startswith(_END_PATCH):
                return changes
            is_add = line.startswith(_ADD_FILE)
            is_update = line.startswith(_UPDATE_FILE)
            if not (is_add or is_update):
                raise UnsupportedPatchError(
                    f"unsupported '***' directive: {line!r}; only Add File / Update File "
                    "are supported"
                )
            marker = _ADD_FILE if is_add else _UPDATE_FILE
            raw_path = line[len(marker) :].strip()
            if not raw_path:
                raise UnsupportedPatchError(f"missing path after {marker!r}")
            path = _normalize_relative(raw_path)
            index += 1
            content_lines: list[str] = []
            while index < len(lines):
                body = lines[index]
                if body.startswith("***"):
                    break
                if body.startswith("+"):
                    content_lines.append(body[1:])
                elif not body.strip():
                    # 空行只是分段分隔，不进入内容（内容空行必须写成 '+'）
                    pass
                else:
                    raise UnsupportedPatchError(
                        f"unsupported line in {marker!r} section (only '+' content "
                        f"lines are allowed): {body!r}"
                    )
                index += 1
            current = self._known_content(path)
            if is_add:
                if current is not None:
                    raise PatchConflictError(
                        f"'*** Add File' target already exists: {path!r}"
                    )
            elif current is None:
                raise PatchConflictError(
                    f"'*** Update File' target does not exist: {path!r}"
                )
            changes.append((path, _join_lines(content_lines)))
        raise UnsupportedPatchError("missing '*** End Patch' marker")

    def _parse_unified_diff(self, lines: Sequence[str]) -> list[tuple[str, str]]:
        index = 0
        total = len(lines)
        changes: list[tuple[str, str]] = []
        while index < total:
            line = lines[index]
            if not line.strip():
                index += 1
                continue
            if line.startswith("diff --git "):
                index += 1
                continue
            if line.startswith(("index ", "new file mode ")):
                index += 1
                continue
            if line.startswith(
                ("rename from ", "rename to ", "deleted file mode ", "Binary files ")
            ):
                raise UnsupportedPatchError(
                    f"rename/delete/binary patches are not supported: {line!r}"
                )
            if not line.startswith("--- "):
                raise UnsupportedPatchError(
                    f"unexpected line outside a unified diff file section: {line!r}"
                )
            if index + 1 >= total or not lines[index + 1].startswith("+++ "):
                raise UnsupportedPatchError(
                    "unified diff '---' header is not followed by a '+++' header"
                )
            old_header = line[4:].strip()
            new_header = lines[index + 1][4:].strip()
            index += 2
            if new_header == "/dev/null":
                raise UnsupportedPatchError("file deletion is not supported")
            new_path = _normalize_relative(_strip_diff_path(new_header, "b"))
            old_path = (
                None
                if old_header == "/dev/null"
                else _normalize_relative(_strip_diff_path(old_header, "a"))
            )
            if old_path is not None and old_path != new_path:
                raise UnsupportedPatchError(
                    "rename/move patches are not supported: "
                    f"{old_path!r} -> {new_path!r}"
                )
            content, index = self._parse_unified_hunk(
                lines, index, path=new_path, is_add=old_path is None
            )
            changes.append((new_path, content))
        return changes

    def _parse_unified_hunk(
        self,
        lines: Sequence[str],
        index: int,
        *,
        path: str,
        is_add: bool,
    ) -> tuple[str, int]:
        total = len(lines)
        if index >= total or not lines[index].startswith("@@"):
            raise UnsupportedPatchError(f"file section {path!r} has no hunk")
        match = _HUNK_RE.match(lines[index])
        if match is None:
            raise UnsupportedPatchError(f"malformed hunk header: {lines[index]!r}")
        old_start = int(match.group(1))
        old_count = int(match.group(2) or 1)
        new_start = int(match.group(3))
        new_count = int(match.group(4) or 1)
        if old_start not in (0, 1) or new_start not in (0, 1):
            raise UnsupportedPatchError(
                "only whole-file hunks starting at line 1 are supported"
            )
        if old_start == 0 and old_count != 0:
            raise UnsupportedPatchError(
                "'@@ -0,0' requires an empty old side"
            )
        index += 1
        old_side: list[str] = []
        new_side: list[str] = []
        while index < total:
            body = lines[index]
            if body.startswith(("@@", "--- ", "+++ ", "diff --git ")):
                break
            if body.startswith("\\"):
                # "\ No newline at end of file"：本子集统一规范成带结尾换行，跳过。
                index += 1
                continue
            if body.startswith("+"):
                new_side.append(body[1:])
            elif body.startswith("-"):
                old_side.append(body[1:])
            elif body.startswith(" "):
                old_side.append(body[1:])
                new_side.append(body[1:])
            elif body == "":
                # 标准 diff 的空行应写作 " "；这里宽容地当作空上下文行。
                old_side.append("")
                new_side.append("")
            else:
                raise UnsupportedPatchError(f"unsupported hunk line: {body!r}")
            index += 1
        if index < total and lines[index].startswith("@@"):
            raise UnsupportedPatchError(
                "only one whole-file hunk per file is supported"
            )
        if len(old_side) != old_count:
            raise UnsupportedPatchError(
                f"hunk old side has {len(old_side)} line(s), header says {old_count}"
            )
        if len(new_side) != new_count:
            raise UnsupportedPatchError(
                f"hunk new side has {len(new_side)} line(s), header says {new_count}"
            )
        if is_add:
            if old_side:
                raise UnsupportedPatchError(
                    "'--- /dev/null' patches must not remove old lines"
                )
            if self._known_content(path) is not None:
                raise PatchConflictError(
                    f"new-file patch target already exists: {path!r}"
                )
        else:
            current = self._known_content(path)
            if current is None:
                raise PatchConflictError(
                    f"update patch target does not exist: {path!r}"
                )
            existing = _content_lines(current)
            if old_start != 1 or existing != old_side:
                raise UnsupportedPatchError(
                    "only whole-file replacement is supported: the hunk old side must "
                    f"match the entire current file {path!r}"
                )
        return _join_lines(new_side), index


# ---------------------------------------------------------------------------
# TestSandbox
# ---------------------------------------------------------------------------


class TestSandbox:
    """只在 overlay materialize 出来的临时目录里执行测试（绝不在真实工作区）。"""

    # pytest 会把以 Test 开头的名字当作测试类收集；这是执行世界组件，不是测试类。
    __test__ = False

    def __init__(self, provider: SandboxProvider, overlay: PatchOverlay) -> None:
        if not isinstance(overlay, PatchOverlay):
            raise TypeError("overlay must be a PatchOverlay")
        self._provider = provider
        self._overlay = overlay

    async def run(self, *, target: str, command: list[str]) -> CommandResult:
        # 先校验 target：非 patch_overlay 直接 ValueError（复用 K6 的策略判定）。
        ensure_test_target(target)
        directory = Path(tempfile.mkdtemp(prefix="codehive-test-sandbox-")).resolve()
        try:
            for relative_path, content in self._overlay.files().items():
                destination = _resolve_in_root(directory, relative_path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8")
            return await self._provider.run_tests(
                target=target, command=command, cwd=str(directory)
            )
        finally:
            shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# ApplyGate
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ApplyFailureReport:
    """写入失败后的可观测状态；``partial=True`` 表示磁盘可能不是原状。"""

    written: tuple[str, ...] = ()
    rolled_back: tuple[str, ...] = ()
    dangling: tuple[str, ...] = ()
    error: str = ""

    @property
    def partial(self) -> bool:
        return bool(self.dangling)


class ApplyGate:
    """审批后的唯一真实工作区写入口（I7 的 Apply 半侧）。

    前置条件按**零副作用优先**顺序检查：``decision is None``、outcome 不是
    ``allowed-once``、``human_gate_passed=False`` 任一命中都抛
    ``ApplyRejectedError``，此时不会创建目录、不会写任何文件。
    """

    def __init__(self, overlay: PatchOverlay, *, workspace_root: Path) -> None:
        if not isinstance(overlay, PatchOverlay):
            raise TypeError("overlay must be a PatchOverlay")
        root = Path(workspace_root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"workspace_root is not a directory: {workspace_root}")
        self._overlay = overlay
        self._workspace_root = root
        self._last_failure: ApplyFailureReport | None = None

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    @property
    def last_failure(self) -> ApplyFailureReport | None:
        return self._last_failure

    def apply(
        self,
        decision: ApprovalDecision | None,
        *,
        human_gate_passed: bool,
    ) -> list[str]:
        """把 overlay 写入真实 workspace；返回成功写入的相对路径（排序后）。

        拒绝（零副作用）抛 ``ApplyRejectedError``；写入中途失败抛
        ``ApplyFailedError``（``report`` 说明已写 / 已回滚 / 回滚失败）。
        """
        self._last_failure = None
        if decision is None:
            raise ApplyRejectedError(
                "apply rejected: an allowed-once ApprovalDecision is required; "
                "no approval decision means zero side effects"
            )
        outcome = getattr(decision, "outcome", None)
        if outcome is not ApprovalOutcome.ALLOWED_ONCE:
            value = getattr(outcome, "value", repr(outcome))
            raise ApplyRejectedError(
                f"apply rejected: approval outcome is {value!r}; only 'allowed-once' "
                "may write the workspace"
            )
        if not human_gate_passed:
            raise ApplyRejectedError(
                "apply rejected: human gate has not passed; zero files were written"
            )

        files = self._overlay.files()
        if not files:
            return []

        # 所有目标路径先预检（含 symlink 逃逸），任何一条越界都一个字节也不写。
        targets: dict[str, Path] = {}
        for relative_path in sorted(files):
            try:
                targets[relative_path] = _resolve_in_root(
                    self._workspace_root, relative_path
                )
            except PathEscapeError as exc:
                raise ApplyPathEscapeError(
                    f"apply rejected: overlay path escapes workspace_root: "
                    f"{relative_path!r} ({exc})"
                ) from exc

        backups: dict[str, tuple[Path, bytes | None]] = {}
        written: list[str] = []
        try:
            for relative_path, target in targets.items():
                existed = target.exists()
                if existed and target.is_dir():
                    raise IsADirectoryError(
                        f"cannot apply file over an existing directory: {relative_path!r}"
                    )
                original = target.read_bytes() if existed else None
                # 先登记备份，再写：即使写到一半失败也能回滚。
                backups[relative_path] = (target, original)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(files[relative_path], encoding="utf-8")
                written.append(relative_path)
        except Exception as exc:  # noqa: BLE001 - 失败必须回滚并显式报告
            report = self._rollback(backups, written=written, error=exc)
            self._last_failure = report
            dangling = (
                f"; rollback failed for {list(report.dangling)}, disk may be partial"
                if report.dangling
                else ""
            )
            raise ApplyFailedError(
                f"apply failed while writing (written before failure: "
                f"{list(report.written)}; rolled back: {list(report.rolled_back)}; "
                f"cause: {type(exc).__name__}: {exc}){dangling}",
                report=report,
            ) from exc

        return written

    def _rollback(
        self,
        backups: dict[str, tuple[Path, bytes | None]],
        *,
        written: Sequence[str],
        error: BaseException,
    ) -> ApplyFailureReport:
        rolled_back: list[str] = []
        dangling: list[str] = []
        for relative_path in reversed(list(backups)):
            target, original = backups[relative_path]
            try:
                if original is None:
                    if target.exists() and not target.is_dir():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
                rolled_back.append(relative_path)
            except Exception:  # noqa: BLE001 - 回滚是尽力而为，失败必须被记录
                dangling.append(relative_path)
        return ApplyFailureReport(
            written=tuple(written),
            rolled_back=tuple(rolled_back),
            dangling=tuple(dangling),
            error=f"{type(error).__name__}: {error}",
        )

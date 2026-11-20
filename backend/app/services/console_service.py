from __future__ import annotations

import asyncio
import locale
import os
import re
import shutil
import subprocess
import time
from collections.abc import AsyncIterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.core.security import PathEscapeError, resolve_within
from app.harness.sandbox import sanitized_environment

READ_CHUNK = 4096
_CD_PATTERN = re.compile(r"^\s*cd(?:\s+(?P<target>.*?))?\s*$", re.IGNORECASE)


def default_shell() -> str:
    """The shell a terminal session starts with.

    Windows prefers PowerShell 7 (pwsh), then Windows PowerShell, and finally
    the system command interpreter. Other platforms use $SHELL.
    """
    if os.name == "nt":
        for name in ("pwsh.exe", "pwsh", "powershell.exe", "powershell"):
            path = shutil.which(name)
            if path:
                return path
        return os.environ.get("COMSPEC") or "cmd.exe"
    return os.environ.get("SHELL") or "/bin/sh"


def shell_label(shell: str | None = None) -> str:
    name = Path(shell or default_shell()).stem.lower()
    if name in ("pwsh", "powershell"):
        return "PowerShell"
    if name == "cmd":
        return "cmd"
    return Path(shell or default_shell()).name


@lru_cache(maxsize=4)
def _version_of(shell: str) -> str:
    if not os.name == "nt" or Path(shell).stem.lower() not in ("pwsh", "powershell"):
        return ""
    try:
        result = subprocess.run(
            [shell, "-NoLogo", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def shell_version(shell: str | None = None) -> str:
    return _version_of(shell or default_shell())


def build_argv(shell: str, command: str, *, windows: bool | None = None) -> list[str]:
    is_windows = os.name == "nt" if windows is None else windows
    if is_windows:
        name = Path(shell).stem.lower()
        if name == "cmd":
            # Plain cmd.exe writes its built-ins in the OEM code page; switching
            # the console to UTF-8 first keeps Chinese output readable.
            command = f"chcp 65001>nul & {command}"
        elif name in ("pwsh", "powershell"):
            return [shell, "-NoLogo", "-NoProfile", "-Command", command]
        return [shell, "/d", "/c", command]
    return [shell, "-c", command]



def child_env() -> dict[str, str]:
    """构造终端子进程环境：脱敏后传入，避免密钥随命令泄漏。

    审计发现 9：这里原先用 ``os.environ.copy()``，导致 API_TOKEN、数据库口令
    与供应商密钥被继承进可执行任意命令的终端会话。改为复用统一的
    ``sanitized_environment()``（丢弃键名含 KEY/TOKEN/SECRET/PASSWORD/
    CREDENTIAL 的变量），仅保留终端需要的编码相关补充。
    """
    env = sanitized_environment()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env["PYTHONIOENCODING"] = "utf-8"
    if os.name == "nt":
        env.setdefault("PYTHONUTF8", "1")
    return env


def fallback_encoding() -> str:
    """OEM code page used by cmd.exe built-ins when output is piped."""
    if os.name != "nt":
        return "utf-8"
    try:
        import ctypes

        return f"cp{ctypes.windll.kernel32.GetOEMCP()}"
    except Exception:  # pragma: no cover - exotic Windows setups
        return locale.getpreferredencoding(False) or "utf-8"


class ChunkDecoder:
    """Decode UTF-8 when possible, falling back to the OEM code page per chunk.

    Console tools mix encodings: modern tools emit UTF-8, cmd built-ins emit the
    OEM code page. A UTF-8 sequence split across chunks is buffered instead of
    being turned into replacement characters.
    """

    def __init__(self, fallback: str | None = None) -> None:
        self._buffer = b""
        self._fallback = fallback or fallback_encoding()

    def decode(self, chunk: bytes, *, final: bool = False) -> str:
        self._buffer += chunk
        if not self._buffer:
            return ""
        try:
            text = self._buffer.decode("utf-8")
        except UnicodeDecodeError as exc:
            if not final and exc.reason == "unexpected end of data":
                return ""
            text = self._buffer.decode(self._fallback, errors="replace")
        self._buffer = b""
        return text


def parse_cd(command: str) -> str | None:
    """Return the target of a bare ``cd`` command, or None if it is not one."""
    match = _CD_PATTERN.match(command)
    if not match:
        return None
    target = (match.group("target") or "").strip()
    if any(char in target for char in "&|;<>"):
        return None
    if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'":
        target = target[1:-1]
    return target


def resolve_cwd(root: Path, cwd: str | None) -> Path:
    root = root.expanduser().resolve()
    candidate = (cwd or "").strip()
    if not candidate:
        return root
    try:
        path = resolve_within(root, candidate)
    except PathEscapeError as exc:
        raise AppError(400, "console_cwd_invalid", str(exc)) from exc
    if not path.is_dir():
        raise AppError(400, "console_cwd_invalid", "console directory does not exist")
    return path


def change_directory(root: Path, current: Path, target: str) -> Path:
    if not target:
        return current
    candidate = Path(target).expanduser()
    if not candidate.is_absolute():
        candidate = current / candidate
    try:
        path = resolve_within(root, candidate)
    except PathEscapeError as exc:
        raise AppError(400, "console_cd_failed", str(exc)) from exc
    if not path.is_dir():
        raise AppError(400, "console_cd_failed", f"not a directory: {target}")
    return path


async def _pump(
    stream: asyncio.StreamReader,
    name: str,
    decoder: ChunkDecoder,
    queue: "asyncio.Queue[tuple[str, str] | None]",
) -> None:
    while True:
        chunk = await stream.read(READ_CHUNK)
        if not chunk:
            break
        text = decoder.decode(chunk)
        if text:
            await queue.put((name, text))
    tail = decoder.decode(b"", final=True)
    if tail:
        await queue.put((name, tail))


async def _terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
            )
        else:
            process.terminate()
    except OSError:
        pass
    try:
        await asyncio.wait_for(process.wait(), timeout=3)
    except asyncio.TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass


async def stream_command(
    root: Path,
    command: str,
    cwd: str | None = None,
    timeout_seconds: int = 120,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Run *command* in the workspace with the OS default shell and stream output."""
    workdir = resolve_cwd(root, cwd)
    shell = default_shell()
    started = time.perf_counter()
    yield "meta", {
        "shell": shell_label(shell),
        "version": await shell_version_async(shell),
        "cwd": str(workdir),
    }

    from app.skills.commands import is_dangerous_command
    if is_dangerous_command(command):
        yield "error", {"message": f"危险命令已被安全策略拦截: {command}"}
        return

    target = parse_cd(command)
    if target is not None:
        new_dir = change_directory(root, workdir, target)
        yield "done", {
            "exit_code": 0,
            "cwd": str(new_dir),
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "timed_out": False,
        }
        return

    try:
        process = await asyncio.create_subprocess_exec(
            *build_argv(shell, command),
            cwd=str(workdir),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=child_env(),
        )
    except OSError as exc:
        yield "error", {"message": str(exc)}
        return

    queue: asyncio.Queue[tuple[str, str] | None] = asyncio.Queue()
    fallback = fallback_encoding()
    pumps = [
        asyncio.create_task(
            _pump(process.stdout, "stdout", ChunkDecoder(fallback), queue)
        ),
        asyncio.create_task(
            _pump(process.stderr, "stderr", ChunkDecoder(fallback), queue)
        ),
    ]

    async def finish_pumps() -> None:
        await asyncio.gather(*pumps)
        await queue.put(None)

    watcher = asyncio.create_task(finish_pumps())
    deadline = time.monotonic() + max(1, timeout_seconds)
    timed_out = False

    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                await _terminate(process)
                break
            try:
                item = await asyncio.wait_for(queue.get(), timeout=remaining)
            except asyncio.TimeoutError:
                timed_out = True
                await _terminate(process)
                break
            if item is None:
                break
            yield item[0], {"text": item[1]}
    finally:
        if process.returncode is None:
            await _terminate(process)
        await process.wait()
        watcher.cancel()
        for task in pumps:
            task.cancel()

    yield "done", {
        "exit_code": process.returncode,
        "cwd": str(workdir),
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "timed_out": timed_out,
    }


def console_info(root: Path) -> dict[str, str]:
    shell = default_shell()
    return {
        "shell": shell_label(shell),
        "version": shell_version(shell),
        "cwd": str(root.expanduser().resolve()),
    }


async def shell_version_async(shell: str | None = None) -> str:
    """版本探测走线程池：pwsh 首启可能要数秒，别卡事件循环（CR-06）。"""
    return await asyncio.to_thread(shell_version, shell)


async def console_info_async(root: Path) -> dict[str, str]:
    shell = default_shell()
    return {
        "shell": shell_label(shell),
        "version": await shell_version_async(shell),
        "cwd": str(root.expanduser().resolve()),
    }

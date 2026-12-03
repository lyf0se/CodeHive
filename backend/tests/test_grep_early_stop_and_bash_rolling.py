"""审计 #13：grep 流式早停（达上限/取消即杀）与 bash 实时滚动落盘。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import kb_tools_ext
from app.agent.sandbox.execution import ExecutionOrigin, ExecutionRequest, ExecutionService
from app.services.chat.tools import default_chat_registry


class _FakeRgStdout:
    def __init__(self, lines: list[bytes], proc: _FakeRgProc) -> None:
        self._lines = list(lines)
        self._proc = proc

    async def readline(self) -> bytes:
        if self._proc.block_forever and not self._proc.killed.is_set():
            await self._proc.killed.wait()
            return b""
        if not self._lines:
            return b""
        self._proc.lines_read += 1
        return self._lines.pop(0)


class _FakeRgStderr:
    async def read(self) -> bytes:
        return b""


class _FakeRgProc:
    def __init__(self, lines: list[bytes], *, block_forever: bool = False) -> None:
        self.returncode: int | None = None
        self.block_forever = block_forever
        self.killed = asyncio.Event()
        self.lines_read = 0
        self.stdout = _FakeRgStdout(lines, self)
        self.stderr = _FakeRgStderr()
        self._lines = lines

    async def wait(self) -> int:
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9
        self.killed.set()


def _match_line(path: str, line: int) -> bytes:
    return (
        json.dumps(
            {
                "type": "match",
                "data": {
                    "path": {"text": path},
                    "line_number": line,
                    "lines": {"text": f"needle {line}\n"},
                },
            }
        ).encode("utf-8")
        + b"\n"
    )


async def test_grep_kills_ripgrep_once_match_limit_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")
    proc = _FakeRgProc([_match_line("a.py", i) for i in range(1, 51)])

    async def _fake_exec(*_cmd: Any, **_kwargs: Any) -> _FakeRgProc:
        return proc

    monkeypatch.setattr(kb_tools_ext.asyncio, "create_subprocess_exec", _fake_exec)

    result = await kb_tools_ext._grep_with_ripgrep(
        rg_bin="rg",
        root=tmp_path,
        target=tmp_path,
        pattern="needle",
        include_glob="",
        max_results=2,
        output_mode="content",
        case_sensitive=True,
        context_lines=0,
    )

    assert result is not None
    assert result["engine"] == "ripgrep"
    assert result["count"] == 2
    assert result["truncated"] is True
    assert proc.killed.is_set() is True  # 读到第 max+1 条后立即杀进程
    # 恰好 max_results 时还不能判定截断，必须多读一条来证明“还有更多”。
    assert proc.lines_read == 3


async def test_grep_abort_kills_ripgrep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc = _FakeRgProc([], block_forever=True)

    async def _fake_exec(*_cmd: Any, **_kwargs: Any) -> _FakeRgProc:
        return proc

    monkeypatch.setattr(kb_tools_ext.asyncio, "create_subprocess_exec", _fake_exec)
    abort_event = asyncio.Event()

    task = asyncio.create_task(
        kb_tools_ext._grep_with_ripgrep(
            rg_bin="rg",
            root=tmp_path,
            target=tmp_path,
            pattern="needle",
            include_glob="",
            max_results=10,
            output_mode="content",
            case_sensitive=True,
            context_lines=0,
            abort_event=abort_event,
        )
    )
    await asyncio.sleep(0.05)
    abort_event.set()
    result = await asyncio.wait_for(task, timeout=3.0)

    assert proc.killed.is_set() is True
    assert result is not None
    assert result["count"] == 0
    assert result["aborted"] is True


async def test_grep_cancelled_task_kills_ripgrep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asyncio.CancelledError 必须杀掉 rg 子进程，杜绝孤儿进程（S2-P1-6）。"""
    proc = _FakeRgProc([], block_forever=True)

    async def _fake_exec(*_cmd: Any, **_kwargs: Any) -> _FakeRgProc:
        return proc

    monkeypatch.setattr(kb_tools_ext.asyncio, "create_subprocess_exec", _fake_exec)

    task = asyncio.create_task(
        kb_tools_ext._grep_with_ripgrep(
            rg_bin="rg",
            root=tmp_path,
            target=tmp_path,
            pattern="needle",
            include_glob="",
            max_results=10,
            output_mode="content",
            case_sensitive=True,
            context_lines=0,
        )
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert proc.killed.is_set() is True


async def test_grep_exact_limit_is_not_reported_as_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text("needle\n", encoding="utf-8")
    proc = _FakeRgProc([_match_line("a.py", i) for i in range(1, 3)])

    async def _fake_exec(*_cmd: Any, **_kwargs: Any) -> _FakeRgProc:
        return proc

    monkeypatch.setattr(kb_tools_ext.asyncio, "create_subprocess_exec", _fake_exec)

    result = await kb_tools_ext._grep_with_ripgrep(
        rg_bin="rg",
        root=tmp_path,
        target=tmp_path,
        pattern="needle",
        include_glob="",
        max_results=2,
        output_mode="content",
        case_sensitive=True,
        context_lines=0,
    )

    assert result is not None
    assert result["count"] == 2
    # 恰好 2 条命中且 EOF 先到：没有证据表明还有更多结果。
    assert result["truncated"] is False
    assert proc.killed.is_set() is False
    assert proc.lines_read == 2


async def test_bash_rolling_log_is_written_while_command_runs(tmp_path: Path) -> None:
    script = (
        "import time;"
        "print('EARLY_ROLL_MARKER_' + 'X' * 6000, flush=True);"
        "time.sleep(1.2);"
        "print('LATE_ROLL_MARKER', flush=True)"
    )
    svc = ExecutionService(sandbox_mode="subprocess")
    task = asyncio.create_task(
        svc.execute(
            ExecutionRequest(
                command=[sys.executable, "-c", script],
                cwd=tmp_path,
                origin=ExecutionOrigin.COMMAND,
            )
        )
    )

    log_dir = tmp_path / ".codehive" / "cache" / "cmd_logs"
    live_log: Path | None = None
    for _ in range(150):
        candidates = sorted(log_dir.glob("*.log")) if log_dir.is_dir() else []
        if candidates:
            live_log = candidates[0]
            break
        if task.done():
            break
        await asyncio.sleep(0.02)

    assert live_log is not None, "命令仍在运行时应已开始滚动写入日志"
    assert task.done() is False, "日志必须在命令结束前就可见"
    mid_run_text = live_log.read_text(encoding="utf-8")
    assert "EARLY_ROLL_MARKER_" in mid_run_text

    result = await asyncio.wait_for(task, timeout=20.0)
    assert result.ok is True
    assert result.log_path is not None
    assert Path(result.log_path) == live_log
    full_text = Path(result.log_path).read_text(encoding="utf-8")
    assert "EARLY_ROLL_MARKER_" in full_text
    assert "LATE_ROLL_MARKER" in full_text
    assert result.log_path in result.stdout


async def test_bash_tool_returns_full_output_path_and_keeps_location_hint(
    tmp_path: Path,
) -> None:
    reg = default_chat_registry()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-roll-log")
    marker = "HEAD_MARKER_" + ("A" * 6000) + "_TAIL_MARKER"

    res = await reg.get("bash").execute(  # type: ignore[union-attr]
        {"command": [sys.executable, "-c", f"print('{marker}')"]},
        ctx,
    )
    payload = json.loads(res.content)

    assert payload["ok"] is True
    assert payload["fullOutputPath"]
    assert payload["fullOutputPath"] == payload["log_path"]
    assert payload["fullOutputComplete"] is True
    log_file = Path(payload["fullOutputPath"])
    assert log_file.is_file()
    assert marker in log_file.read_text(encoding="utf-8")
    # core_tools 不得二次硬切片吞掉“完整日志见”的定位提示。
    assert payload["fullOutputPath"] in payload["stdout"]
    assert payload["fullOutputPath"] in payload["output"]


def test_rolling_log_can_mark_incomplete(tmp_path: Path) -> None:
    from app.agent.sandbox.sandbox import _RollingOutputLog

    rolling = _RollingOutputLog(tmp_path / "logs")
    rolling.append("stdout", "X" * 5000)
    rolling.mark_incomplete()
    path = rolling.finalize()

    assert path is not None
    text = Path(path).read_text(encoding="utf-8")
    assert "X" * 5000 in text
    assert "日志未完整落盘" in text


async def test_grep_files_mode_exact_limit_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = _FakeRgProc([b"a.py\n", b"b.py\n"])

    async def _fake_exec(*_cmd: Any, **_kwargs: Any) -> _FakeRgProc:
        return proc

    monkeypatch.setattr(kb_tools_ext.asyncio, "create_subprocess_exec", _fake_exec)

    result = await kb_tools_ext._grep_with_ripgrep(
        rg_bin="rg",
        root=tmp_path,
        target=tmp_path,
        pattern="needle",
        include_glob="",
        max_results=2,
        output_mode="files_with_matches",
        case_sensitive=True,
        context_lines=0,
    )

    assert result is not None
    assert result["files"] == ["a.py", "b.py"]
    assert result["truncated"] is False
    assert proc.killed.is_set() is False


# ----------------------------------------------------------------------
# S2-P2-2：跨块解码、日志脱敏与 finalize 幂等
# ----------------------------------------------------------------------
def test_incremental_decoder_keeps_multibyte_char_across_chunks() -> None:
    """UTF-8 三字节中文字符被 64 KiB 边界切开时不得乱码。"""
    from app.agent.sandbox.sandbox import _IncrementalTextDecoder

    text = "中文测试" * 100
    raw = text.encode("utf-8")
    # 刻意在第一字符的中间字节处切块。
    split = 1
    decoder = _IncrementalTextDecoder()
    decoded = decoder.decode(raw[:split]) + decoder.decode(raw[split:]) + decoder.finalize()
    assert decoded == text


def test_incremental_decoder_handles_gbk_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """系统编码为 GBK 的输出跨块解码同样不乱码。"""
    from app.agent.sandbox import sandbox as sandbox_module
    from app.agent.sandbox.sandbox import _IncrementalTextDecoder

    # Linux CI 默认 locale 为 UTF-8，显式模拟 GBK 系统编码以确保跨平台确定性。
    monkeypatch.setattr(
        sandbox_module.locale, "getpreferredencoding", lambda *_args, **_kwargs: "gbk"
    )

    text = "中文测试" * 50
    raw = text.encode("gbk")
    decoder = _IncrementalTextDecoder()
    # 首块含完整 GBK 双字节字符，使编码探测可判定 UTF-8 不适用；
    # 后续块在第二字节处再次切断，验证跨块的字节缓冲。
    decoded = (
        decoder.decode(raw[:2])
        + decoder.decode(raw[2:5])
        + decoder.decode(raw[5:])
        + decoder.finalize()
    )
    assert decoded == text


def test_incremental_decoder_ascii_prefix_does_not_lock_utf8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """纯 ASCII 英文前导不得锁定解码器，后续 GBK 输出仍正确解码。

    构建工具常先打印英文头（如 "Starting build..."），若首块据此锁定 UTF-8，
    同一流随后的 GBK 中文会全部变成替换符。
    """
    from app.agent.sandbox import sandbox as sandbox_module
    from app.agent.sandbox.sandbox import _IncrementalTextDecoder

    # Linux CI 默认 locale 为 UTF-8，显式模拟 GBK 系统编码以确保跨平台确定性。
    monkeypatch.setattr(
        sandbox_module.locale, "getpreferredencoding", lambda *_args, **_kwargs: "gbk"
    )

    decoder = _IncrementalTextDecoder()
    raw = "构建失败：权限不足\n".encode("gbk")
    decoded = (
        decoder.decode(b"Starting build...\n")
        # 首块故意只给半个 GBK 字符，验证非 ASCII 分块触发的编码探测
        # 能接受"块尾截断"并锁定 GBK。
        + decoder.decode(raw[:1])
        + decoder.decode(raw[1:])
        + decoder.finalize()
    )
    assert decoded == "Starting build...\n构建失败：权限不足\n"


def test_incremental_decoder_ascii_prefix_then_utf8() -> None:
    """ASCII 前导之后的首个 UTF-8 分块无论是否切断多字节字符都正确解码。"""
    from app.agent.sandbox.sandbox import _IncrementalTextDecoder

    decoder = _IncrementalTextDecoder()
    raw = "首个非 ASCII 分块".encode("utf-8")
    decoded = (
        decoder.decode(b"> build\n")
        + decoder.decode(raw[:2])
        + decoder.decode(raw[2:])
        + decoder.finalize()
    )
    assert decoded == "> build\n首个非 ASCII 分块"


def test_drain_process_pipe_ignores_value_error_on_closed_pipe() -> None:
    """主线程超时关闭管道后，排空线程 read 抛 ValueError 必须静默退出。"""
    from app.agent.sandbox import sandbox

    class _ClosedPipe:
        def __init__(self) -> None:
            self.close_calls = 0

        def read(self, _size: int) -> bytes:
            raise ValueError("read of closed file")

        def close(self) -> None:
            self.close_calls += 1

    pipe = _ClosedPipe()
    sandbox._drain_process_pipe(
        pipe,
        [],
        "stdout",
        sandbox._IncrementalTextDecoder(),
        None,
        sandbox._ThrottledOutputEmitter(None),
    )

    assert pipe.close_calls == 1


def test_rolling_log_redacts_secrets_before_writing(tmp_path: Path) -> None:
    """滚动日志落盘前脱敏密钥，避免磁盘日志泄露凭据。"""
    from app.agent.sandbox.sandbox import _RollingOutputLog

    rolling = _RollingOutputLog(tmp_path / "logs")
    secret = "sk-" + "a" * 24  # 匹配 redact_secrets 的 sk-<20+ 字母数字> 模式
    rolling.append("stdout", ("api_key=" + secret + "\n") * 200)
    path = rolling.finalize()

    assert path is not None
    text = Path(path).read_text(encoding="utf-8")
    assert secret not in text
    assert "[REDACTED]" in text


def test_rolling_log_finalize_is_idempotent(tmp_path: Path) -> None:
    """try/finally 二次 finalize 不得重复关闭或抛异常。"""
    from app.agent.sandbox.sandbox import _RollingOutputLog

    rolling = _RollingOutputLog(tmp_path / "logs")
    rolling.append("stdout", "Y" * 5000)
    first = rolling.finalize()
    second = rolling.finalize()

    assert first is not None
    assert second is None
    assert rolling.is_closed is True

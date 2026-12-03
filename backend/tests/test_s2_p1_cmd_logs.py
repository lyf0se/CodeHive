"""S2-P1-4/P1-5 回归：cmd_logs 符号链接防护、单文件/目录/内存上限。"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

import app.agent.sandbox.execution as execution_module
import app.agent.sandbox.sandbox as sandbox_module
from app.agent.sandbox.sandbox import (
    OUTPUT_BUFFER_MAX_BYTES,
    _drain_process_pipe,
    _IncrementalTextDecoder,
    _RollingOutputLog,
    _ThrottledOutputEmitter,
    _sanitize_utf8_chunk,
    _truncate_utf8_head,
    prune_cmd_logs,
    safe_cmd_log_dir,
)
from app.core.security import PathEscapeError


def _make_dir_link(link: Path, target: Path) -> None:
    """平台无关的目录链接：Windows 用 junction（无需管理员权限），POSIX 用 symlink。"""
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            pytest.skip(f"无法创建目录联接：{result.stderr.strip()}")
    else:
        link.symlink_to(target, target_is_directory=True)


def test_safe_cmd_log_dir_rejects_symlinked_component(tmp_path: Path) -> None:
    """cmd_logs 路径链中任一 symlink/junction 都必须拒绝，防止宿主机写越界。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".codehive").mkdir()
    (workspace / ".codehive" / "cache").mkdir()
    _make_dir_link(workspace / ".codehive" / "cache" / "cmd_logs", outside)

    with pytest.raises(PathEscapeError):
        safe_cmd_log_dir(workspace / ".codehive" / "cache" / "cmd_logs")


def test_safe_cmd_log_dir_accepts_plain_dir(tmp_path: Path) -> None:
    plain = tmp_path / "cmd_logs"
    plain.mkdir()
    assert safe_cmd_log_dir(plain) == plain.resolve()


def test_rolling_log_rejects_symlink_dir(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    logs = tmp_path / "logs"
    _make_dir_link(logs, outside)

    rolling = _RollingOutputLog(logs)
    rolling.append("stdout", "X" * 5000)
    assert rolling.finalize() is None
    assert list(outside.iterdir()) == []


def test_rolling_log_truncates_at_max_bytes(tmp_path: Path) -> None:
    """单文件超过上限后停写并留下截断标记，防止磁盘打爆。"""
    import app.agent.sandbox.sandbox as sandbox_module

    original = sandbox_module.CMD_LOG_MAX_BYTES
    sandbox_module.CMD_LOG_MAX_BYTES = 200
    try:
        rolling = _RollingOutputLog(tmp_path / "logs")
        rolling.append("stdout", "A" * 5000)  # 超过默认 4000 字符激活阈值
        path = rolling.finalize()
        assert path is not None
        text = Path(path).read_text(encoding="utf-8")
        assert "已截断" in text
        assert text.count("A") < 300
    finally:
        sandbox_module.CMD_LOG_MAX_BYTES = original


def test_prune_cmd_logs_keeps_recent_count(tmp_path: Path) -> None:
    """cmd_logs 目录只保留最近 N 个日志文件。"""
    log_dir = tmp_path / "cmd_logs"
    log_dir.mkdir()
    for i in range(30):
        path = log_dir / f"log-{i:02d}.log"
        path.write_text("x", encoding="utf-8")
        os.utime(path, (i, i))  # 越大的 i 越新

    prune_cmd_logs(log_dir)

    remaining = sorted(p.name for p in log_dir.glob("*.log"))
    assert len(remaining) == 20
    assert "log-29.log" in remaining
    assert "log-00.log" not in remaining


@pytest.mark.asyncio
async def test_bash_large_output_bounded_in_memory_with_truncation_notice(
    tmp_path: Path,
) -> None:
    """超大输出不得全量驻留内存：原始 stdout 出现内存截断提示，且长度受限。"""
    from app.agent.sandbox.sandbox import SubprocessSandbox

    payload = "Z" * (OUTPUT_BUFFER_MAX_BYTES + 200_000)
    script = tmp_path / "huge_output.py"
    script.write_text(f"import sys; sys.stdout.write('{payload}')", encoding="utf-8")
    result = await SubprocessSandbox().run_command(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout_s=30.0,
        log_dir=str(tmp_path / "cmd_logs"),
    )

    assert result.returncode == 0
    assert "output truncated in memory" in result.stdout
    # 头尾预览总量受 2 MiB 上限约束，远小于原始 2.2 MiB 输出。
    assert len(result.stdout) < OUTPUT_BUFFER_MAX_BYTES
    assert result.log_path is not None


# ---------------------------------------------------------------------------
# R3-1：二次满载状态机、UTF-8 安全截断、落盘脱敏与上限、finally 覆盖
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bash_output_second_overflow_does_not_grow_past_cap(tmp_path: Path) -> None:
    """超过 3 MiB 触发二次满载后不得再次累积：截断状态一旦进入就只保留尾窗。"""
    from app.agent.sandbox.sandbox import SubprocessSandbox

    total = OUTPUT_BUFFER_MAX_BYTES + 3 * 1024 * 1024
    script = tmp_path / "second_overflow.py"
    script.write_text(f"import sys; sys.stdout.write('Z' * {total})", encoding="utf-8")
    result = await SubprocessSandbox().run_command(
        [sys.executable, str(script)],
        cwd=str(tmp_path),
        timeout_s=60.0,
        log_dir=str(tmp_path / "cmd_logs"),
    )

    assert result.returncode == 0
    assert "output truncated in memory" in result.stdout
    # 新实现只剩“头预览 1 MiB + 提示 + 最近一块尾窗”，远小于 2 MiB；
    # 旧实现会在 notice 之后再次累积到约 2 MiB。
    assert len(result.stdout.encode("utf-8")) <= OUTPUT_BUFFER_MAX_BYTES // 2 + 200_000


def test_truncate_utf8_head_backs_off_to_character_boundary() -> None:
    """头部截断落在汉字/emoji 中间时必须回退到完整字符边界。"""
    chinese = "中中中".encode("utf-8")  # 每个 3 字节
    assert _truncate_utf8_head(chinese, 4) == chinese[:3]
    assert _truncate_utf8_head(chinese, 5) == chinese[:3]
    assert _truncate_utf8_head(chinese, 6) == chinese[:6]

    emoji = "😀😀".encode("utf-8")  # 每个 4 字节
    assert _truncate_utf8_head(emoji, 5) == emoji[:4]
    assert _truncate_utf8_head(emoji, 7) == emoji[:4]
    assert _truncate_utf8_head(emoji, 8) == emoji

    # 任意截断点都必须能严格解码，且不丢失已完整的前缀字符。
    for limit in range(1, len(chinese) + 1):
        head = _truncate_utf8_head(chinese, limit)
        head.decode("utf-8")  # 不抛 UnicodeDecodeError 即位于字符边界
        assert head == chinese[: len(head)]


class _ChunkPipe:
    """按固定块大小返回字节的假管道，模拟子进程 read(65536)。"""

    def __init__(self, data: bytes, chunk_size: int = 65535) -> None:
        self._data = data
        self._chunk_size = chunk_size
        self._pos = 0
        self.closed = False

    def read(self, _size: int) -> bytes:
        if self._pos >= len(self._data):
            return b""
        end = min(self._pos + self._chunk_size, len(self._data))
        chunk = self._data[self._pos : end]
        self._pos = end
        return chunk

    def close(self) -> None:
        self.closed = True


def test_drain_process_pipe_keeps_multibyte_boundary_on_overflow() -> None:
    """> 2 MiB 中文输出截断后，拼接结果仍可严格按 UTF-8 解码（Windows 不乱码）。"""
    data = "中".encode("utf-8") * ((OUTPUT_BUFFER_MAX_BYTES // 3) + 1000)
    pipe = _ChunkPipe(data, chunk_size=65535)  # 65535 是 3 的倍数，块边界对齐
    bucket: list[bytes] = []
    emitter = _ThrottledOutputEmitter(None)

    _drain_process_pipe(pipe, bucket, "stdout", _IncrementalTextDecoder(), None, emitter)

    merged = b"".join(bucket)
    text = merged.decode("utf-8")  # 严格解码，旧实现会在头部切断汉字而抛错
    assert "output truncated in memory" in text
    assert "中" in text
    assert len(merged) <= OUTPUT_BUFFER_MAX_BYTES


def test_sanitize_utf8_chunk_strips_orphan_head_and_incomplete_tail() -> None:
    """首部孤立续字节与尾部残缺多字节序列应被裁除，完整内容保持不变。"""
    # 首部包含汉字“中”（\xe4\xb8\xad）被切断后的后两字节续字节
    assert _sanitize_utf8_chunk(b"\xb8\xad" + "中文".encode("utf-8")) == "中文".encode("utf-8")
    # 尾部保留残缺 3 字节与 4 字节序列
    assert _sanitize_utf8_chunk("中文".encode("utf-8") + b"\xe4\xb8") == "中文".encode("utf-8")
    assert _sanitize_utf8_chunk(b"abc\xf0\x9f\x98") == b"abc"
    # 全为续字节或空字节串时应返回空
    assert _sanitize_utf8_chunk(b"\x80\x81") == b""
    assert _sanitize_utf8_chunk(b"") == b""
    # 完整 UTF-8 原样返回
    valid = "混合ascii与Emoji🎉".encode("utf-8")
    assert _sanitize_utf8_chunk(valid) == valid


def test_drain_process_pipe_sanitizes_unaligned_65536_multibyte_tail() -> None:
    """真实 read(65536) 非 3 倍数分块溢出时，尾块仍可严格按 UTF-8 解码。"""
    data = "中".encode("utf-8") * ((OUTPUT_BUFFER_MAX_BYTES // 3) + 1000)
    pipe = _ChunkPipe(data, chunk_size=65536)  # 65536 % 3 == 1，尾块首尾均可能切半个汉字
    bucket: list[bytes] = []
    emitter = _ThrottledOutputEmitter(None)

    _drain_process_pipe(pipe, bucket, "stdout", _IncrementalTextDecoder(), None, emitter)

    merged = b"".join(bucket)
    text = merged.decode("utf-8")
    assert "output truncated in memory" in text
    assert "中" in text
    assert len(merged) <= OUTPUT_BUFFER_MAX_BYTES


def test_summarize_command_output_redacts_secret_before_persisting(tmp_path: Path) -> None:
    """回退落盘前必须脱敏，完整日志中不得出现明文密钥。"""
    secret = "sk-" + "A" * 30
    stdout = f"token={secret}\n" + "X" * 5000
    _, _, log_path = execution_module.summarize_command_output(
        stdout, "", max_stdout=100, max_stderr=100, log_dir=tmp_path
    )

    assert log_path is not None
    text = Path(log_path).read_text(encoding="utf-8")
    assert secret not in text
    assert "[REDACTED]" in text


def test_summarize_command_output_respects_max_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回退落盘必须遵守 CMD_LOG_MAX_BYTES，超出后写截断标记并停止膨胀。"""
    monkeypatch.setattr(execution_module, "CMD_LOG_MAX_BYTES", 200)
    _, _, log_path = execution_module.summarize_command_output(
        "中" * 5000, "", max_stdout=100, max_stderr=100, log_dir=tmp_path
    )

    assert log_path is not None
    raw = Path(log_path).read_bytes()
    assert len(raw) <= 300
    assert "已截断" in raw.decode("utf-8")


class _FakeRolling:
    """记录 finalize 调用的滚动日志替身，用于验证异常路径也会关闭句柄。"""

    instances: list["_FakeRolling"] = []

    def __init__(self, _log_dir: str | Path) -> None:
        self.closed = False
        self.finalized = False
        _FakeRolling.instances.append(self)

    def append(self, _stream: str, _text: str) -> None:
        pass

    def mark_incomplete(self, _detail: str = "") -> None:
        pass

    def finalize(self) -> str | None:
        self.finalized = True
        self.closed = True
        return None

    @property
    def is_closed(self) -> bool:
        return self.closed


def test_execute_finalizes_rolling_log_when_decode_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """解码阶段抛异常时，扩大的 try/finally 仍必须 finalize 滚动日志。"""
    _FakeRolling.instances.clear()
    monkeypatch.setattr(sandbox_module, "_RollingOutputLog", _FakeRolling)

    def _boom(_data: Any) -> str:
        raise RuntimeError("decode boom")

    monkeypatch.setattr(sandbox_module, "_decode_process_bytes", _boom)

    with pytest.raises(RuntimeError, match="decode boom"):
        sandbox_module._execute(
            [sys.executable, "-c", "pass"],
            cwd=str(tmp_path),
            timeout_s=10.0,
            enforcement=sandbox_module.Enforcement.PARTIAL,
            cancel_event=threading.Event(),
            log_dir=str(tmp_path / "logs"),
        )

    assert _FakeRolling.instances
    assert _FakeRolling.instances[0].finalized is True


def test_execute_finalizes_rolling_log_when_thread_start_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """排空线程启动阶段抛异常时，try/except 仍必须关闭滚动日志句柄。"""
    _FakeRolling.instances.clear()
    monkeypatch.setattr(sandbox_module, "_RollingOutputLog", _FakeRolling)

    real_thread_cls = threading.Thread
    start_calls = 0

    class _FailSecondStartThread(real_thread_cls):
        def start(self) -> None:
            nonlocal start_calls
            start_calls += 1
            if start_calls == 2:
                raise RuntimeError("thread start boom")
            super().start()

    class _ThreadProxy:
        def __getattr__(self, name: str) -> Any:
            if name == "Thread":
                return _FailSecondStartThread
            return getattr(threading, name)

    monkeypatch.setattr(sandbox_module, "threading", _ThreadProxy())

    with pytest.raises(RuntimeError, match="thread start boom"):
        sandbox_module._execute(
            [sys.executable, "-c", "pass"],
            cwd=str(tmp_path),
            timeout_s=10.0,
            enforcement=sandbox_module.Enforcement.PARTIAL,
            cancel_event=threading.Event(),
            log_dir=str(tmp_path / "logs"),
        )

    assert _FakeRolling.instances
    assert _FakeRolling.instances[0].finalized is True


# ---------------------------------------------------------------------------
# R3-2：可信基准根（macOS /var）与悬空 junction
# ---------------------------------------------------------------------------


def test_safe_cmd_log_dir_allows_symlinked_trusted_root(tmp_path: Path) -> None:
    """可信基准根本身是 symlink 时应放行，仅校验其下相对子段。"""
    real = tmp_path / "real"
    (real / "work" / "cmd_logs").mkdir(parents=True)
    link = tmp_path / "link"
    _make_dir_link(link, real)

    resolved = safe_cmd_log_dir(link / "work" / "cmd_logs", trusted_root=link)
    assert resolved == (real / "work" / "cmd_logs").resolve()

    # 基准根之下的子段仍是 symlink 时必须拒绝。
    outside = tmp_path / "outside"
    outside.mkdir()
    _make_dir_link(real / "work" / "evil", outside)
    with pytest.raises(PathEscapeError):
        safe_cmd_log_dir(link / "work" / "evil", trusted_root=link)


@pytest.mark.skipif(os.name == "nt", reason="Windows 用 junction 用例覆盖悬空联接")
def test_safe_cmd_log_dir_rejects_dangling_symlink(tmp_path: Path) -> None:
    """指向不存在目标的悬空 symlink 同样必须拒绝。"""
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "missing", target_is_directory=True)
    with pytest.raises(PathEscapeError):
        safe_cmd_log_dir(link, trusted_root=tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="仅 Windows 支持 junction")
def test_safe_cmd_log_dir_rejects_dangling_junction(tmp_path: Path) -> None:
    """目标已删除的悬空 junction 的 exists() 为 False，仍必须被拦下。"""
    target = tmp_path / "junction_target"
    target.mkdir()
    link = tmp_path / "dangling_junction"
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        pytest.skip(f"无法创建目录联接：{result.stderr.strip()}")
    target.rmdir()  # 删除目标，留下悬空 junction

    assert link.exists() is False
    with pytest.raises(PathEscapeError):
        safe_cmd_log_dir(link, trusted_root=tmp_path)

"""S2-P1-4/P1-5 回归：cmd_logs 符号链接防护、单文件/目录/内存上限。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.agent.sandbox.sandbox import (
    OUTPUT_BUFFER_MAX_BYTES,
    _RollingOutputLog,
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

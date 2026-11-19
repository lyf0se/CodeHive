"""H3 第三刀：SandboxProvider / ReadOnlyView / PatchOverlay / TestSandbox / ApplyGate。

纯本地：不连数据库、不发网络、不依赖 Docker 存在、没有 skip。
所有“不可用时不执行”“overlay 不写真实工作区”的断言都用真实文件对比或调用计数器
证明，而不是只看返回字段：

- ``probe_sandbox`` 用注入 runner 覆盖成功 / 非 0 / 异常 / 超时；
- ``DockerSandbox`` 在不可用时的 runner 一旦被调用就 fail，证明没有降级执行；
- ``PatchOverlay`` apply 前后读取 ``tmp_path`` 里的真实文件内容做对比；
- ``TestSandbox`` 用假 provider 记录 cwd，并断言临时目录在结束后被删除；
- ``ApplyGate`` 逐种拒绝结果检查真实 workspace 文件未变，成功路径检查落盘内容。
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.security import PathEscapeError
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    Enforcement,
)
from app.harness.sandbox import (
    ApplyFailedError,
    ApplyGate,
    ApplyPathEscapeError,
    ApplyRejectedError,
    CommandResult,
    DockerSandbox,
    PatchConflictError,
    PatchOverlay,
    ReadOnlyView,
    SandboxAvailability,
    SandboxUnavailableError,
    SubprocessSandbox,
    TestSandbox,
    UnsupportedPatchError,
    probe_sandbox,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def _decision(outcome: ApprovalOutcome = ApprovalOutcome.ALLOWED_ONCE) -> ApprovalDecision:
    return ApprovalDecision(
        request_id="req-sandbox-1",
        outcome=outcome,
        decided_seq=1,
        actor=Actor.HUMAN,
        reason="focused sandbox test",
        decided_at=NOW,
    )


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _make_outside_link(link: Path, target: Path) -> None:
    """在本机创建一个指向 root 之外的链接（Windows 无 symlink 权限时退回 junction）。

    两个都是真实的重解析点，``Path.resolve()`` 都会落到 root 之外，因此能真实触发
    越界检查，不需要 skip。
    """
    try:
        link.symlink_to(target, target_is_directory=True)
        return
    except (OSError, NotImplementedError):
        if os.name != "nt":
            raise
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        pytest.fail(
            "cannot create a symlink or junction for the escape test: "
            f"{completed.stderr or completed.stdout}"
        )


# ---------------------------------------------------------------------------
# 1. probe_sandbox：真实探测语义（注入 runner）
# ---------------------------------------------------------------------------


def test_probe_sandbox_success_reports_full() -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(argv)
        assert kwargs["capture_output"] is True
        assert kwargs["timeout"] == 5
        return _completed(0, stdout="Docker version 27.0.0")

    availability = probe_sandbox(runner=runner)

    assert availability == SandboxAvailability(
        full=True, partial=True, reason="docker version succeeded"
    )
    assert availability.enforcement is Enforcement.FULL
    assert calls == [["docker", "version"]]


@pytest.mark.parametrize("returncode", [1, 125, 127])
def test_probe_sandbox_non_zero_is_fail_closed(returncode: int) -> None:
    availability = probe_sandbox(
        runner=lambda *args, **kwargs: _completed(returncode, stderr="daemon down")
    )

    assert availability.full is False
    assert availability.partial is True
    assert str(returncode) in availability.reason
    assert availability.enforcement is Enforcement.PARTIAL


def test_probe_sandbox_exception_is_fail_closed_and_does_not_raise() -> None:
    def runner(*args: Any, **kwargs: Any) -> SimpleNamespace:
        raise FileNotFoundError("docker is not installed")

    availability = probe_sandbox(runner=runner)

    assert availability.full is False
    assert availability.partial is True
    assert "FileNotFoundError" in availability.reason


def test_probe_sandbox_timeout_is_fail_closed_and_does_not_raise() -> None:
    def runner(*args: Any, **kwargs: Any) -> SimpleNamespace:
        raise subprocess.TimeoutExpired(cmd=["docker", "version"], timeout=5)

    availability = probe_sandbox(runner=runner)

    assert availability.full is False
    assert "timed out" in availability.reason
    assert availability.partial is True


def test_probe_sandbox_malformed_runner_result_is_fail_closed() -> None:
    availability = probe_sandbox(runner=lambda *args, **kwargs: object())

    assert availability.full is False
    assert "returncode" in availability.reason


# ---------------------------------------------------------------------------
# 2/3. SubprocessSandbox：partial enforcement、argv 列表、超时转换
# ---------------------------------------------------------------------------


async def test_subprocess_sandbox_runs_argv_list_without_shell() -> None:
    sandbox = SubprocessSandbox()
    availability = sandbox.availability()
    assert availability.full is False
    assert availability.partial is True

    result = await sandbox.run_command(
        [sys.executable, "-c", "print(1)"], timeout_s=20.0
    )

    assert result.returncode == 0
    assert "1" in result.stdout
    assert result.enforcement is Enforcement.PARTIAL
    assert result.timed_out is False
    assert result.duration_s > 0

    # 一段 shell 字符串会诱导 shell=True；必须显式拒绝，而不是拼接执行。
    with pytest.raises(TypeError):
        await sandbox.run_command(f"{sys.executable} -c 'print(1)'")  # type: ignore[arg-type]


async def test_subprocess_sandbox_timeout_is_a_result_not_an_exception() -> None:
    sandbox = SubprocessSandbox()

    result = await sandbox.run_command(
        [sys.executable, "-c", "import time; time.sleep(5)"], timeout_s=0.2
    )

    assert result.timed_out is True
    assert result.returncode == -1
    assert result.enforcement is Enforcement.PARTIAL
    assert "timed out" in result.stderr


# ---------------------------------------------------------------------------
# 4. DockerSandbox：不可用时 fail-closed，绝不回退到 subprocess
# ---------------------------------------------------------------------------


async def test_docker_sandbox_unavailable_refuses_without_calling_runner(
    tmp_path: Path,
) -> None:
    probe_calls: list[list[str]] = []

    def probe_runner(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        probe_calls.append(argv)
        return _completed(1, stderr="Cannot connect to the Docker daemon")

    def runner(*args: Any, **kwargs: Any) -> SimpleNamespace:
        pytest.fail("docker runner must not be called when the sandbox is unavailable")

    sandbox = DockerSandbox(probe_runner=probe_runner, runner=runner)

    availability = sandbox.availability()
    assert availability.full is False
    assert "Cannot connect to the Docker daemon" in availability.reason

    with pytest.raises(SandboxUnavailableError, match="sandbox_unavailable"):
        await sandbox.run_command([sys.executable, "-c", "print(1)"], cwd=str(tmp_path))
    with pytest.raises(SandboxUnavailableError, match="sandbox_unavailable"):
        await sandbox.run_tests(
            target="patch_overlay", command=[sys.executable, "-m", "pytest"], cwd=str(tmp_path)
        )

    # 每次入口都真实探测一次（availability 一次 + 两个入口各一次）；runner 一次
    # 也没被调用（没有静默降级到 subprocess）。
    assert probe_calls == [["docker", "version"]] * 3


async def test_docker_sandbox_uses_network_none_and_full_enforcement(
    tmp_path: Path,
) -> None:
    captured: list[list[str]] = []

    def runner(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        captured.append(argv)
        assert kwargs["capture_output"] is True
        return _completed(0, stdout="ok")

    sandbox = DockerSandbox(
        image="codehive-tests:local",
        probe_runner=lambda *args, **kwargs: _completed(0),
        runner=runner,
    )

    result = await sandbox.run_command(
        [sys.executable, "-c", "print(1)"], cwd=str(tmp_path), timeout_s=9.0
    )

    assert result.returncode == 0
    assert result.enforcement is Enforcement.FULL
    assert len(captured) == 1
    argv = captured[0]
    assert argv[:3] == ["docker", "run", "--rm"]
    assert argv[argv.index("--network") + 1] == "none"
    assert f"{Path(tmp_path).resolve()}:/workspace" in argv
    assert argv[argv.index("-w") + 1] == "/workspace"
    assert "codehive-tests:local" in argv


async def test_subprocess_sandbox_timeout_kills_child_process_tree(
    tmp_path: Path,
) -> None:
    lock_file = tmp_path / "held_by_grandchild.txt"
    grandchild_script = tmp_path / "grandchild.py"
    grandchild_script.write_text(
        "import pathlib, sys, time\n"
        "f = pathlib.Path(sys.argv[1]).open('w', encoding='utf-8')\n"
        "f.write('locked')\n"
        "f.flush()\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    parent_script = tmp_path / "parent.py"
    parent_script.write_text(
        "import pathlib, subprocess, sys, time\n"
        "lock = pathlib.Path(sys.argv[2])\n"
        "p = subprocess.Popen([sys.executable, sys.argv[1], str(lock)])\n"
        "while not (lock.exists() and lock.stat().st_size > 0):\n"
        "    time.sleep(0.02)\n"
        "print(f'CHILD_PID={p.pid}', flush=True)\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    sandbox = SubprocessSandbox()
    result = await sandbox.run_command(
        [sys.executable, str(parent_script), str(grandchild_script), str(lock_file)],
        cwd=str(tmp_path),
        timeout_s=1.0,
    )

    assert result.timed_out is True
    assert result.returncode == -1
    assert result.duration_s < 5.0
    assert "CHILD_PID=" in result.stdout
    # 孙进程必须已被整棵树清理，Windows 下已释放文件独占句柄可立即 unlink。
    assert lock_file.exists()
    lock_file.unlink()


async def test_docker_sandbox_injects_env_flags_only_when_provided(
    tmp_path: Path,
) -> None:
    captured: list[tuple[list[str], dict[str, Any]]] = []

    def runner(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        captured.append((argv, kwargs))
        return _completed(0, stdout="ok")

    sandbox = DockerSandbox(
        image="codehive-tests:local",
        probe_runner=lambda *args, **kwargs: _completed(0),
        runner=runner,
    )

    await sandbox.run_command(
        ["python", "-c", "print(1)"],
        cwd=str(tmp_path),
        env={"CI": "true", "CUSTOM_KEY": "val"},
    )
    assert len(captured) == 1
    argv, kwargs = captured[0]
    image_idx = argv.index("codehive-tests:local")
    prefix = argv[:image_idx]
    assert "-e" in prefix
    assert "CI=true" in prefix
    assert "CUSTOM_KEY=val" in prefix
    assert kwargs["env"] == {"CI": "true", "CUSTOM_KEY": "val"}


# ---------------------------------------------------------------------------
# 5. ReadOnlyView：只读 + 路径守卫（绝对路径 / .. / symlink 逃逸）
# ---------------------------------------------------------------------------


def test_read_only_view_reads_and_lists_real_files(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("readme\n", encoding="utf-8")
    view = ReadOnlyView(tmp_path)

    assert view.read("src/app.py") == "print('hi')\n"
    assert view.read("src\\app.py") == "print('hi')\n"
    assert view.exists("README.md") is True
    assert view.exists("missing.txt") is False
    assert view.list_files() == ["README.md", "src/app.py"]
    stat = view.stat("src/app.py")
    assert stat.is_file is True
    assert stat.size > 0
    assert stat.path == "src/app.py"

    # 关键不变量：ReadOnlyView 不提供任何写方法。
    for forbidden in ("write", "write_text", "delete", "unlink", "mkdir"):
        assert not hasattr(view, forbidden)


def test_read_only_view_rejects_parent_escape(tmp_path: Path) -> None:
    view = ReadOnlyView(tmp_path)

    with pytest.raises(PathEscapeError):
        view.read("../outside.txt")
    with pytest.raises(PathEscapeError):
        view.read("sub/../../outside.txt")


def test_read_only_view_rejects_absolute_path(tmp_path: Path) -> None:
    view = ReadOnlyView(tmp_path)

    with pytest.raises(PathEscapeError):
        view.read(str(tmp_path / "inside.txt"))
    with pytest.raises(PathEscapeError):
        view.read(str(tmp_path.parent / "outside.txt"))


def test_read_only_view_rejects_symlink_escape(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret\n", encoding="utf-8")
    (workspace / "visible.txt").write_text("ok\n", encoding="utf-8")
    _make_outside_link(workspace / "leak", outside)

    view = ReadOnlyView(workspace)

    with pytest.raises(PathEscapeError):
        view.read("leak/secret.txt")
    with pytest.raises(PathEscapeError):
        view.stat("leak/secret.txt")
    # 越界内容不出现在文件列表里。
    assert "leak/secret.txt" not in view.list_files()


# ---------------------------------------------------------------------------
# 6. PatchOverlay：内存覆盖、最小 patch 子集、真实文件不被修改
# ---------------------------------------------------------------------------


def test_patch_overlay_write_reads_overlay_and_base(tmp_path: Path) -> None:
    base_file = tmp_path / "src" / "app.py"
    base_file.parent.mkdir()
    base_file.write_text("base\n", encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(tmp_path))

    assert overlay.read("src/app.py") == "base\n"
    overlay.write("src/app.py", "overlay\n")
    overlay.write("src/new.py", "new\n")

    assert overlay.read("src/app.py") == "overlay\n"
    assert overlay.read("src/new.py") == "new\n"
    assert overlay.changed_paths() == ["src/app.py", "src/new.py"]
    payload = overlay.to_dict()
    assert payload["files"] == {"src/app.py": "overlay\n", "src/new.py": "new\n"}
    assert payload["changed_paths"] == ["src/app.py", "src/new.py"]
    # I7：overlay 只写内存，真实文件保持原样。
    assert base_file.read_text(encoding="utf-8") == "base\n"
    assert not (tmp_path / "src" / "new.py").exists()


def test_patch_overlay_star_patch_never_touches_disk(tmp_path: Path) -> None:
    base_file = tmp_path / "src" / "app.py"
    base_file.parent.mkdir()
    base_file.write_text("old\n", encoding="utf-8")
    before = base_file.read_text(encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(tmp_path))

    changed = overlay.apply_patch(
        """*** Begin Patch
*** Update File: src/app.py
+new
+second
*** Add File: src/added.py
+print("added")
*** End Patch
"""
    )

    assert changed == ["src/added.py", "src/app.py"]
    assert overlay.read("src/app.py") == "new\nsecond\n"
    assert overlay.read("src/added.py") == 'print("added")\n'
    assert base_file.read_text(encoding="utf-8") == before
    assert not (tmp_path / "src" / "added.py").exists()


def test_patch_overlay_unified_diff_whole_file_replacement(tmp_path: Path) -> None:
    base_file = tmp_path / "src" / "app.py"
    base_file.parent.mkdir()
    base_file.write_text("old\n", encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(tmp_path))

    changed = overlay.apply_patch(
        """diff --git a/src/app.py b/src/app.py
--- a/src/app.py
+++ b/src/app.py
@@ -1,1 +1,2 @@
-old
+new
+more
--- /dev/null
+++ b/src/added.py
@@ -0,0 +1,1 @@
+hello
"""
    )

    assert changed == ["src/added.py", "src/app.py"]
    assert overlay.read("src/app.py") == "new\nmore\n"
    assert overlay.read("src/added.py") == "hello\n"
    assert base_file.read_text(encoding="utf-8") == "old\n"


def test_patch_overlay_multi_hunk_partial_patch(tmp_path: Path) -> None:
    base_file = tmp_path / "calc.py"
    base_file.write_text("def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n", encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(tmp_path))

    patch = """--- a/calc.py
+++ b/calc.py
@@ -1,2 +1,3 @@
 def add(a, b):
+    # add comment
     return a + b
@@ -4,2 +5,3 @@
 def sub(a, b):
+    # sub comment
     return a - b
"""
    changed = overlay.apply_patch(patch)
    assert changed == ["calc.py"]
    expected = "def add(a, b):\n    # add comment\n    return a + b\n\ndef sub(a, b):\n    # sub comment\n    return a - b\n"
    assert overlay.read("calc.py") == expected
    # verify base not touched
    assert "add comment" not in base_file.read_text(encoding="utf-8")

def test_patch_overlay_rejects_unsupported_patch_atomically(tmp_path: Path) -> None:
    overlay = PatchOverlay()
    overlay.write("keep.txt", "keep\n")

    with pytest.raises(UnsupportedPatchError):
        overlay.apply_patch("this is not a patch")
    with pytest.raises(UnsupportedPatchError):
        overlay.apply_patch(
            """*** Begin Patch
*** Delete File: keep.txt
*** End Patch
"""
        )
    with pytest.raises(UnsupportedPatchError):
        overlay.apply_patch(
            """*** Begin Patch
*** Update File: keep.txt
+changed
*** Delete File: other.txt
*** End Patch
"""
        )

    # 失败的 patch 不留下半应用状态。
    assert overlay.changed_paths() == ["keep.txt"]
    assert overlay.read("keep.txt") == "keep\n"


def test_patch_overlay_rejects_conflicting_add(tmp_path: Path) -> None:
    (tmp_path / "exists.txt").write_text("base\n", encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(tmp_path))

    with pytest.raises(PatchConflictError):
        overlay.apply_patch(
            """*** Begin Patch
*** Add File: exists.txt
+overwrite
*** End Patch
"""
        )
    assert overlay.changed_paths() == []


# ---------------------------------------------------------------------------
# 7. TestSandbox：target 校验、临时目录执行、结束后清理
# ---------------------------------------------------------------------------


class _RecordingProvider:
    """记录 cwd 与命令的假 provider；在调用当下检查 materialize 结果。"""

    name = "recording"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
    ) -> CommandResult:
        self.calls.append({"target": target, "command": list(command), "cwd": cwd})
        assert cwd is not None
        materialized = Path(cwd) / "src" / "app.py"
        assert materialized.read_text(encoding="utf-8") == "overlay\n"
        return CommandResult(
            returncode=0,
            stdout="",
            stderr="",
            duration_s=0.0,
            enforcement=Enforcement.PARTIAL,
            timed_out=False,
        )


async def test_test_sandbox_rejects_non_overlay_target(tmp_path: Path) -> None:
    overlay = PatchOverlay(ReadOnlyView(tmp_path))
    overlay.write("src/app.py", "overlay\n")
    provider = _RecordingProvider()
    sandbox = TestSandbox(provider, overlay)  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        await sandbox.run(target="workspace", command=["pytest"])
    with pytest.raises(ValueError):
        await sandbox.run(target=str(tmp_path), command=["pytest"])

    assert provider.calls == []


async def test_test_sandbox_runs_in_temp_dir_and_cleans_it_up(tmp_path: Path) -> None:
    real_workspace = tmp_path / "real-workspace"
    real_workspace.mkdir()
    real_file = real_workspace / "src" / "app.py"
    real_file.parent.mkdir()
    real_file.write_text("real\n", encoding="utf-8")
    overlay = PatchOverlay(ReadOnlyView(real_workspace))
    overlay.write("src/app.py", "overlay\n")
    provider = _RecordingProvider()
    sandbox = TestSandbox(provider, overlay)  # type: ignore[arg-type]

    result = await sandbox.run(target="patch_overlay", command=["pytest", "-q"])

    assert result.returncode == 0
    assert len(provider.calls) == 1
    cwd = Path(provider.calls[0]["cwd"])
    assert cwd != real_workspace.resolve()
    assert cwd.name.startswith("codehive-test-sandbox-")
    assert provider.calls[0]["target"] == "patch_overlay"
    assert provider.calls[0]["command"] == ["pytest", "-q"]
    # finally 清理；真实工作区文件不受影响。
    assert not cwd.exists()
    assert real_file.read_text(encoding="utf-8") == "real\n"


# ---------------------------------------------------------------------------
# 8/9. ApplyGate：零副作用前置、allowed-once + human gate、路径越界
# ---------------------------------------------------------------------------


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    keep = workspace / "keep.txt"
    keep.write_text("original\n", encoding="utf-8")
    return workspace, keep


def _ready_overlay(workspace: Path) -> PatchOverlay:
    overlay = PatchOverlay(ReadOnlyView(workspace))
    overlay.write("keep.txt", "changed\n")
    overlay.write("nested/new.txt", "created\n")
    return overlay


@pytest.mark.parametrize(
    "outcome",
    [
        ApprovalOutcome.REJECTED,
        ApprovalOutcome.CANCELLED,
        ApprovalOutcome.UNAVAILABLE,
    ],
)
def test_apply_gate_rejects_non_allowed_outcome_without_writes(
    tmp_path: Path, outcome: ApprovalOutcome
) -> None:
    workspace, keep = _workspace(tmp_path)
    gate = ApplyGate(_ready_overlay(workspace), workspace_root=workspace)

    with pytest.raises(ApplyRejectedError):
        gate.apply(_decision(outcome), human_gate_passed=True)

    assert keep.read_text(encoding="utf-8") == "original\n"
    assert not (workspace / "nested").exists()


def test_apply_gate_rejects_missing_decision_without_writes(tmp_path: Path) -> None:
    workspace, keep = _workspace(tmp_path)
    gate = ApplyGate(_ready_overlay(workspace), workspace_root=workspace)

    with pytest.raises(ApplyRejectedError, match="ApprovalDecision"):
        gate.apply(None, human_gate_passed=True)

    assert keep.read_text(encoding="utf-8") == "original\n"
    assert not (workspace / "nested").exists()


def test_apply_gate_rejects_when_human_gate_not_passed(tmp_path: Path) -> None:
    workspace, keep = _workspace(tmp_path)
    gate = ApplyGate(_ready_overlay(workspace), workspace_root=workspace)

    with pytest.raises(ApplyRejectedError, match="human gate"):
        gate.apply(_decision(), human_gate_passed=False)

    assert keep.read_text(encoding="utf-8") == "original\n"
    assert not (workspace / "nested").exists()


def test_apply_gate_writes_only_after_allowed_once_and_human_gate(tmp_path: Path) -> None:
    workspace, keep = _workspace(tmp_path)
    gate = ApplyGate(_ready_overlay(workspace), workspace_root=workspace)

    written = gate.apply(_decision(), human_gate_passed=True)

    assert written == ["keep.txt", "nested/new.txt"]
    assert keep.read_text(encoding="utf-8") == "changed\n"
    assert (workspace / "nested" / "new.txt").read_text(encoding="utf-8") == "created\n"
    assert gate.last_failure is None


def test_apply_gate_rolls_back_when_a_later_write_fails(tmp_path: Path) -> None:
    workspace, keep = _workspace(tmp_path)
    (workspace / "zblocked.txt").mkdir()  # 目标被目录占住 → 第二次写入失败
    overlay = PatchOverlay(ReadOnlyView(workspace))
    overlay.write("keep.txt", "changed\n")
    overlay.write("zblocked.txt", "cannot\n")
    gate = ApplyGate(overlay, workspace_root=workspace)

    with pytest.raises(ApplyFailedError) as excinfo:
        gate.apply(_decision(), human_gate_passed=True)

    assert keep.read_text(encoding="utf-8") == "original\n"
    report = excinfo.value.report
    assert report.written == ("keep.txt",)
    assert report.rolled_back == ("keep.txt",)
    assert report.partial is False
    assert "rolled back" in str(excinfo.value)


@pytest.mark.parametrize(
    "hostile_path",
    ["../escape.txt", "safe/../../escape.txt"],
)
def test_apply_gate_rejects_overlay_path_escape(
    tmp_path: Path, hostile_path: str
) -> None:
    workspace, keep = _workspace(tmp_path)
    overlay = PatchOverlay(ReadOnlyView(workspace))
    # 模拟一个被篡改 / 反序列化绕过的 overlay：write() 本身会拒绝这些路径。
    overlay._files[hostile_path] = "nope\n"

    gate = ApplyGate(overlay, workspace_root=workspace)

    with pytest.raises(ApplyPathEscapeError, match="escapes workspace_root") as excinfo:
        gate.apply(_decision(), human_gate_passed=True)

    # 同时满足两种调用方的捕获语义：apply 拒绝 + 路径守卫。
    assert isinstance(excinfo.value, ApplyRejectedError)
    assert isinstance(excinfo.value, PathEscapeError)
    assert isinstance(excinfo.value.__cause__, PathEscapeError)
    assert keep.read_text(encoding="utf-8") == "original\n"
    assert not (tmp_path / "escape.txt").exists()

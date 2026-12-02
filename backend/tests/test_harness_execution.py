from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.agent.sandbox.execution import (
    NON_INTERACTIVE_ENV,
    CommandRiskLevel,
    ExecutionOrigin,
    ExecutionRequest,
    ExecutionResult,
    ExecutionService,
    classify_command,
    normalize_command,
    summarize_command_output,
)
from app.agent.sandbox.sandbox import (
    CommandResult,
    DockerSandbox,
    Enforcement,
    SandboxAvailability,
    SandboxUnavailableError,
    SubprocessSandbox,
)


def test_normalize_command() -> None:
    assert normalize_command("python -m pytest") == ["python", "-m", "pytest"]
    assert normalize_command(["pytest", "-v"]) == ["pytest", "-v"]
    assert normalize_command('["python", "-m", "pytest", "test_app.py", "-q"]') == [
        "python",
        "-m",
        "pytest",
        "test_app.py",
        "-q",
    ]
    assert classify_command('["rm", "-rf", "/"]') == CommandRiskLevel.DANGEROUS
    with pytest.raises(ValueError):
        normalize_command("[]")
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
    monkeypatch.setattr("app.agent.sandbox.execution._is_windows", lambda: True)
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


def test_execution_origin_command_exists() -> None:
    assert ExecutionOrigin.COMMAND.value == "command"
    res = ExecutionResult(
        ok=True,
        returncode=0,
        stdout="ok",
        stderr="",
        duration_s=0.1,
        timed_out=False,
        enforcement=Enforcement.PARTIAL,
        sandbox_mode="subprocess",
    )
    payload = res.to_dict()
    assert payload["log_path"] is None
    assert payload["risk_level"] == "standard"


@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git diff HEAD~1",
        "git log -n 10 --oneline",
        "git show HEAD",
        "git branch",
        "git branch -a",
        "git rev-parse --abbrev-ref HEAD",
        "git ls-files",
        "git describe --tags",
        "git -C backend status",
        "ruff check app/",
        ["python", "-m", "ruff", "check", "app/"],
        "mypy app",
        "pyright",
        "tsc --noEmit",
        "eslint src/",
        "pytest --collect-only -q",
        ["python", "-m", "pytest", "--collect-only"],
        "ls -la",
        "dir",
        "pwd",
        "cat README.md",
        "head -n 20 app/main.py",
        "tail -n 20 app/main.py",
        "wc -l app/main.py",
        "which python",
        "where python",
        'rg "foo|bar" backend/',
        "grep -rn hello .",
        'find . -name "*.py"',
        "python --version",
        "python3 --version",
        "node --version",
        "uv --version",
        "npm --version",
    ],
)
def test_classify_command_read_only_whitelist(command: list[str] | str) -> None:
    assert classify_command(command) == CommandRiskLevel.READ_ONLY


@pytest.mark.parametrize(
    "command",
    [
        "ruff check --fix app/",
        "ruff check --unsafe-fixes app/",
        "eslint --fix src/",
        "tsc",
        "git branch -D feat-x",
        "git branch -d feat-x",
        "git branch -m old new",
        "git branch new-feature",
        "pytest",
        "uv run pytest",
        "npm test",
        "npm run build",
        "mvn test",
        "python script.py",
        ["python", "-c", "print('a && b')"],
    ],
)
def test_classify_command_standard_and_downgraded(command: list[str] | str) -> None:
    level = classify_command(command)
    assert level != CommandRiskLevel.READ_ONLY
    assert level == CommandRiskLevel.STANDARD


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp/test",
        "rm temp.txt",
        "rmdir old_dir",
        "del temp.txt",
        "find . -name *.tmp -delete",
        "find . -exec rm {} ;",
        "git push origin main",
        "git reset --hard HEAD~1",
        "git reset HEAD~1",
        "git clean -fd",
        "git checkout -- README.md",
        "ls && pwd",
        "ls || echo fail",
        "ls; pwd",
        "cat a.txt | grep x",
        "echo hi > out.txt",
        "echo hi >> out.txt",
        "echo $(whoami)",
        "echo `id`",
        ["cat", "a.txt", "|", "grep", "x"],
        ["ls", "&&", "pwd"],
        ["echo", "$(id)"],
        "uv run rm -rf /tmp/test",
    ],
)
def test_classify_command_dangerous(command: list[str] | str) -> None:
    assert classify_command(command) == CommandRiskLevel.DANGEROUS


@pytest.mark.asyncio
async def test_execution_service_injects_non_interactive_env_and_sanitizes_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CODEHIVE_TEST_SECRET_KEY", "top_secret_value")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-pass")

    script = (
        "import json, os; "
        "keys = ['CI', 'GIT_TERMINAL_PROMPT', 'PIP_NO_INPUT', 'NPM_CONFIG_YES', "
        "'CODEHIVE_TEST_SECRET_KEY', 'OPENAI_API_KEY', 'CUSTOM_EXEC_FLAG']; "
        "print(json.dumps({k: os.environ.get(k) for k in keys}))"
    )
    svc = ExecutionService(sandbox_mode="subprocess")
    result = await svc.execute(
        ExecutionRequest(
            command=[sys.executable, "-c", script],
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
            extra_env={"CUSTOM_EXEC_FLAG": "enabled"},
        )
    )
    assert result.ok is True
    assert result.risk_level == CommandRiskLevel.STANDARD
    env_seen = json.loads(result.stdout.strip())
    for key, expected_value in NON_INTERACTIVE_ENV.items():
        assert env_seen[key] == expected_value
    assert env_seen["CUSTOM_EXEC_FLAG"] == "enabled"
    assert env_seen["CODEHIVE_TEST_SECRET_KEY"] is None
    assert env_seen["OPENAI_API_KEY"] is None


@pytest.mark.asyncio
async def test_execution_service_compatible_with_legacy_provider_without_env(
    tmp_path: Path,
) -> None:
    class LegacySubprocessProvider(SubprocessSandbox):
        async def run_command(self, command, *, cwd=None, timeout_s=30.0):
            return CommandResult(
                returncode=0,
                stdout="legacy_ok",
                stderr="",
                duration_s=0.01,
                enforcement=Enforcement.PARTIAL,
                timed_out=False,
            )

    svc = ExecutionService(
        sandbox_mode="subprocess",
        subprocess_provider=LegacySubprocessProvider(),
    )
    result = await svc.execute(
        ExecutionRequest(
            command=["git", "status"],
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
        )
    )
    assert result.ok is True
    assert result.stdout == "legacy_ok"
    assert result.risk_level == CommandRiskLevel.READ_ONLY


def test_summarize_command_output_no_file_when_within_limit(tmp_path: Path) -> None:
    log_dir = tmp_path / "cmd_logs"
    out, err, log_path = summarize_command_output(
        "short stdout",
        "short stderr",
        max_stdout=4000,
        max_stderr=2500,
        log_dir=log_dir,
    )
    assert out == "short stdout"
    assert err == "short stderr"
    assert log_path is None
    assert not log_dir.exists()


def test_summarize_command_output_truncates_and_persists_full_log(tmp_path: Path) -> None:
    log_dir = tmp_path / "cmd_logs"
    raw_stdout = "HEAD_START_" + ("A" * 5000) + "_TAIL_END_SUMMARY"
    raw_stderr = "ERR_HEAD_" + ("E" * 3500) + "_ERR_TAIL_TRACE"

    out, err, log_path = summarize_command_output(
        raw_stdout,
        raw_stderr,
        max_stdout=1000,
        max_stderr=800,
        log_dir=log_dir,
    )
    assert log_path is not None
    log_file = Path(log_path)
    assert log_file.is_file()
    persisted = log_file.read_text(encoding="utf-8")
    assert raw_stdout in persisted
    assert raw_stderr in persisted

    assert len(out) <= 1000
    assert out.startswith("HEAD_START_")
    assert out.endswith("_TAIL_END_SUMMARY")
    assert log_path in out
    assert str(len(raw_stdout)) in out

    assert len(err) <= 800
    assert err.startswith("ERR_HEAD_")
    assert err.endswith("_ERR_TAIL_TRACE")
    assert log_path in err


@pytest.mark.asyncio
async def test_execution_service_persists_oversized_output_and_sets_log_path(
    tmp_path: Path,
) -> None:
    script = "print('BEGIN_MARKER_' + ('X' * 7000) + '_END_FAILURE_MARKER')"
    svc = ExecutionService(sandbox_mode="subprocess")
    result = await svc.execute(
        ExecutionRequest(
            command=[sys.executable, "-c", script],
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
        )
    )
    assert result.ok is True
    assert result.log_path is not None
    log_file = Path(result.log_path)
    assert log_file.is_file()
    assert ".codehive" in log_file.parts
    assert "cmd_logs" in log_file.parts
    full_log = log_file.read_text(encoding="utf-8")
    assert "BEGIN_MARKER_" + ("X" * 7000) + "_END_FAILURE_MARKER" in full_log
    assert "BEGIN_MARKER_" in result.stdout
    assert "_END_FAILURE_MARKER" in result.stdout
    assert result.log_path in result.stdout
    payload = result.to_dict()
    assert payload["log_path"] == result.log_path
    assert payload["risk_level"] == CommandRiskLevel.STANDARD.value


@pytest.mark.asyncio
async def test_execution_service_timeout_terminates_process(tmp_path: Path) -> None:
    svc = ExecutionService(sandbox_mode="subprocess")
    result = await svc.execute(
        ExecutionRequest(
            command=[
                sys.executable,
                "-c",
                "import time; print('STARTED', flush=True); time.sleep(20)",
            ],
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
            timeout_s=1.0,
        )
    )
    assert result.ok is False
    assert result.timed_out is True
    assert result.returncode == -1
    assert result.duration_s < 8.0
    assert "STARTED" in result.stdout


def test_resolve_host_executable_prefers_workspace_venv_and_env_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """宿主机执行裸命令时应优先命中工作区虚拟环境，其次按 env PATH 解析。"""
    import os

    from app.agent.sandbox.sandbox import _resolve_host_executable

    venv_bin = tmp_path / ".venv" / ("Scripts" if os.name == "nt" else "bin")
    venv_bin.mkdir(parents=True)
    exe_name = "mytool.exe" if os.name == "nt" else "mytool"
    venv_tool = venv_bin / exe_name
    venv_tool.write_text("", encoding="utf-8")
    if os.name != "nt":
        venv_tool.chmod(0o755)

    fallback_dir = tmp_path / "fallback"
    fallback_dir.mkdir()
    fallback_tool = fallback_dir / exe_name
    fallback_tool.write_text("", encoding="utf-8")
    if os.name != "nt":
        fallback_tool.chmod(0o755)

    # 1. 有工作区 .venv 时，优先选中 .venv 下可执行文件
    resolved_venv = _resolve_host_executable(
        ["mytool", "--version"],
        cwd=str(tmp_path),
        env={"PATH": str(fallback_dir)},
    )
    assert Path(resolved_venv[0]).resolve() == venv_tool.resolve()
    assert resolved_venv[1:] == ["--version"]

    # 2. 无工作区 .venv 时，按 env["PATH"] 解析
    plain_cwd = tmp_path / "no_venv"
    plain_cwd.mkdir()
    resolved_env = _resolve_host_executable(
        ["mytool", "--check"],
        cwd=str(plain_cwd),
        env={"PATH": str(fallback_dir)},
    )
    assert Path(resolved_env[0]).resolve() == fallback_tool.resolve()
    assert resolved_env[1:] == ["--check"]

    # 3. 已含路径分隔符或不存在的命令保持原样返回
    explicit_cmd = [str(fallback_tool), "--flag"]
    assert (
        _resolve_host_executable(explicit_cmd, cwd=str(tmp_path), env={"PATH": ""}) == explicit_cmd
    )
    missing_cmd = ["definitely_missing_binary_xyz"]
    assert (
        _resolve_host_executable(missing_cmd, cwd=str(plain_cwd), env={"PATH": ""}) == missing_cmd
    )

"""Phase 4 Docker 强隔离与信任门路由单元测试。"""

from __future__ import annotations

import logging
import typing
from pathlib import Path

import pytest

from app.agent.sandbox.execution import (
    ExecutionOrigin,
    ExecutionRequest,
    ExecutionService,
)
from app.agent.sandbox.sandbox import (
    CommandResult,
    Enforcement,
    SandboxAvailability,
    SandboxProvider,
    SandboxUnavailableError,
)
from app.core.config import settings
from app.core.security import trust_marker_content


class FakeDockerProvider(SandboxProvider):
    """可控可用性与执行结果的假 DockerSandbox。"""

    name = "docker"

    def __init__(self, *, full: bool = True, reason: str | None = None) -> None:
        self.full = full
        self.reason = reason or (
            "docker version succeeded" if full else "docker daemon unavailable"
        )
        self.availability_calls = 0
        self.run_calls: list[dict[str, object]] = []

    def availability(self) -> SandboxAvailability:
        self.availability_calls += 1
        return SandboxAvailability(full=self.full, partial=True, reason=self.reason)

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        self.run_calls.append(
            {
                "command": list(command),
                "cwd": cwd,
                "timeout_s": timeout_s,
                "stdin": stdin,
                "env": dict(env) if env is not None else None,
            }
        )
        if not self.full:
            raise SandboxUnavailableError(
                f"sandbox_unavailable: {self.reason}; refusing to downgrade"
            )
        return CommandResult(
            returncode=0,
            stdout="docker_ok",
            stderr="",
            duration_s=0.05,
            enforcement=Enforcement.FULL,
            timed_out=False,
        )

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
    ) -> CommandResult:
        del target
        return await self.run_command(command, cwd=cwd)


class SpySubprocessProvider(SandboxProvider):
    """记录调用次数的假 SubprocessSandbox，用于断言强隔离场景绝不降级调用宿主机进程。"""

    name = "subprocess"

    def __init__(self) -> None:
        self.availability_calls = 0
        self.run_calls: list[dict[str, object]] = []

    @property
    def call_count(self) -> int:
        return len(self.run_calls)

    def availability(self) -> SandboxAvailability:
        self.availability_calls += 1
        return SandboxAvailability(
            full=False,
            partial=True,
            reason="subprocess runs on host (partial)",
        )

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        self.run_calls.append(
            {
                "command": list(command),
                "cwd": cwd,
                "timeout_s": timeout_s,
                "stdin": stdin,
                "env": dict(env) if env is not None else None,
            }
        )
        return CommandResult(
            returncode=0,
            stdout="subprocess_ok",
            stderr="",
            duration_s=0.02,
            enforcement=Enforcement.PARTIAL,
            timed_out=False,
        )

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
    ) -> CommandResult:
        del target
        return await self.run_command(command, cwd=cwd)


def _mark_trusted(workspace_root: Path) -> None:
    """在工作区下创建签名信任标记 `.codehive/TRUSTED`。"""
    marker_dir = workspace_root / ".codehive"
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / "TRUSTED").write_text(trust_marker_content(workspace_root), encoding="utf-8")


@pytest.fixture
def deny_exec_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """显式将全局信任门切回 deny，绕开 conftest 的测试放行 fixture。"""
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")


def test_execution_request_type_hints_resolve_at_runtime() -> None:
    """验证 ExecutionRequest 中的 Literal 等类型注解在运行时可被正常解析。"""
    hints = typing.get_type_hints(ExecutionRequest)
    assert "sandbox_mode_override" in hints
    assert "workspace_root" in hints
    assert "require_isolation" in hints


@pytest.mark.asyncio
async def test_untrusted_workspace_forces_docker_even_in_subprocess_mode(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """未信任仓库 + 默认 subprocess 模式 + Docker 可用 → 强制路由到 DockerSandbox。"""
    docker = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker,
        subprocess_provider=subproc,
    )

    result = await svc.execute(
        ExecutionRequest(
            command=["pytest", "-q"],
            cwd=tmp_path,
            origin=ExecutionOrigin.TEST,
        )
    )

    assert result.ok is True
    assert result.stdout == "docker_ok"
    assert result.sandbox_mode == "docker"
    assert result.enforcement == Enforcement.FULL
    assert result.isolation_reason == "untrusted_workspace"
    assert result.warning is None
    assert result.to_dict()["isolation_reason"] == "untrusted_workspace"
    assert len(docker.run_calls) == 1
    assert subproc.call_count == 0


@pytest.mark.asyncio
async def test_untrusted_workspace_fail_closed_when_docker_unavailable(
    tmp_path: Path,
    deny_exec_config: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """未信任仓库 + Docker 不可用 → fail-closed 抛 SandboxUnavailableError，绝不降级。"""
    docker = FakeDockerProvider(full=False, reason="docker daemon not running")
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker,
        subprocess_provider=subproc,
    )

    with caplog.at_level(logging.ERROR):
        with pytest.raises(SandboxUnavailableError) as exc_info:
            await svc.execute(
                ExecutionRequest(
                    command=["python", "-c", "print(1)"],
                    cwd=tmp_path,
                    origin=ExecutionOrigin.AGENT_TOOL,
                )
            )

    msg = str(exc_info.value)
    assert "fail-closed" in msg
    assert "untrusted_workspace" in msg
    assert "untrusted workspace" in msg
    assert "docker daemon not running" in msg
    assert any("untrusted_workspace" in rec.message for rec in caplog.records)
    assert len(docker.run_calls) == 0
    assert subproc.call_count == 0


@pytest.mark.asyncio
async def test_untrusted_workspace_cannot_be_bypassed_by_subprocess_override(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """未信任仓库 + 显式传 sandbox_mode_override='subprocess' → 仍强制 Docker，禁止绕过。"""
    docker_ok = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_ok,
        subprocess_provider=subproc,
    )

    result = await svc.execute(
        ExecutionRequest(
            command=["echo", "hello"],
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
            sandbox_mode_override="subprocess",
        )
    )
    assert result.sandbox_mode == "docker"
    assert result.enforcement == Enforcement.FULL
    assert result.isolation_reason == "untrusted_workspace"
    assert len(docker_ok.run_calls) == 1
    assert subproc.call_count == 0

    # Docker 不可用时，即使传 sandbox_mode_override='subprocess' 依然 fail-closed
    docker_down = FakeDockerProvider(full=False)
    svc_down = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_down,
        subprocess_provider=subproc,
    )
    with pytest.raises(SandboxUnavailableError, match="untrusted_workspace"):
        await svc_down.execute(
            ExecutionRequest(
                command=["echo", "hello"],
                cwd=tmp_path,
                origin=ExecutionOrigin.COMMAND,
                sandbox_mode_override="subprocess",
            )
        )
    assert subproc.call_count == 0


@pytest.mark.asyncio
async def test_trusted_workspace_and_worktree_trust_root_routing(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """已信任主工作区与 Worktree 联合校验：以 workspace_root 为信任门准绳。"""
    main_repo = tmp_path / "main_repo"
    worktree_dir = tmp_path / "worktree_run"
    main_repo.mkdir()
    worktree_dir.mkdir()

    docker = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker,
        subprocess_provider=subproc,
    )

    # 1. 为主工作区创建 .codehive/TRUSTED 后，直接在主工作区运行 → 允许 subprocess
    _mark_trusted(main_repo)
    res_main = await svc.execute(
        ExecutionRequest(
            command=["pytest"],
            cwd=main_repo,
            origin=ExecutionOrigin.TEST,
        )
    )
    assert res_main.sandbox_mode == "subprocess"
    assert res_main.enforcement == Enforcement.PARTIAL
    assert res_main.isolation_reason is None
    assert res_main.to_dict()["isolation_reason"] is None
    assert subproc.call_count == 1
    assert len(docker.run_calls) == 0

    # 2. cwd 指向未放标记的隔离 Worktree，但 workspace_root 指向已信任主工作区 → 信任通过
    res_wt = await svc.execute(
        ExecutionRequest(
            command=["pytest"],
            cwd=worktree_dir,
            workspace_root=main_repo,
            origin=ExecutionOrigin.TEST,
        )
    )
    assert res_wt.sandbox_mode == "subprocess"
    assert res_wt.enforcement == Enforcement.PARTIAL
    assert res_wt.isolation_reason is None
    assert subproc.call_count == 2
    assert len(docker.run_calls) == 0

    # 3. 相反场景：主工作区未信任，即便 Worktree 目录里误存在 TRUSTED 标记也必须拦截进 Docker
    untrusted_main = tmp_path / "untrusted_main"
    untrusted_main.mkdir()
    _mark_trusted(worktree_dir)

    res_blocked = await svc.execute(
        ExecutionRequest(
            command=["pytest"],
            cwd=worktree_dir,
            workspace_root=untrusted_main,
            origin=ExecutionOrigin.TEST,
        )
    )
    assert res_blocked.sandbox_mode == "docker"
    assert res_blocked.enforcement == Enforcement.FULL
    assert res_blocked.isolation_reason == "untrusted_workspace"
    assert len(docker.run_calls) == 1
    assert subproc.call_count == 2  # 未新增任何 subprocess 调用


@pytest.mark.asyncio
async def test_trusted_workspace_require_isolation_and_docker_override(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """已信任工作区下传 require_isolation=True 或 sandbox_mode_override='docker' 强制 Docker 且 fail-closed。"""
    _mark_trusted(tmp_path)
    docker_ok = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc_ok = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_ok,
        subprocess_provider=subproc,
    )

    # require_isolation=True（即使同时指定 subprocess override 也不能绕过）
    res_req = await svc_ok.execute(
        ExecutionRequest(
            command=["python", "script.py"],
            cwd=tmp_path,
            origin=ExecutionOrigin.AGENT_TOOL,
            require_isolation=True,
            sandbox_mode_override="subprocess",
        )
    )
    assert res_req.sandbox_mode == "docker"
    assert res_req.enforcement == Enforcement.FULL
    assert res_req.isolation_reason == "require_isolation"

    # sandbox_mode_override='docker'
    res_ovr = await svc_ok.execute(
        ExecutionRequest(
            command=["python", "script.py"],
            cwd=tmp_path,
            origin=ExecutionOrigin.AGENT_TOOL,
            sandbox_mode_override="docker",
        )
    )
    assert res_ovr.sandbox_mode == "docker"
    assert res_ovr.enforcement == Enforcement.FULL
    assert res_ovr.isolation_reason == "override_docker"
    assert len(docker_ok.run_calls) == 2
    assert subproc.call_count == 0

    # Docker 不可用时两者均 fail-closed 抛 SandboxUnavailableError
    docker_down = FakeDockerProvider(full=False, reason="no docker socket")
    svc_down = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_down,
        subprocess_provider=subproc,
    )
    with pytest.raises(SandboxUnavailableError, match="require_isolation"):
        await svc_down.execute(
            ExecutionRequest(
                command=["python", "script.py"],
                cwd=tmp_path,
                origin=ExecutionOrigin.AGENT_TOOL,
                require_isolation=True,
            )
        )
    with pytest.raises(SandboxUnavailableError, match="override_docker"):
        await svc_down.execute(
            ExecutionRequest(
                command=["python", "script.py"],
                cwd=tmp_path,
                origin=ExecutionOrigin.AGENT_TOOL,
                sandbox_mode_override="docker",
            )
        )
    assert subproc.call_count == 0


@pytest.mark.asyncio
async def test_trusted_workspace_docker_mode_allows_subprocess_override_only_without_require_isolation(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """服务本身为 docker 模式且仓库已信任时：默认走 docker(sandbox_mode_docker)，可显式 override subprocess。"""
    _mark_trusted(tmp_path)
    docker = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="docker",
        docker_provider=docker,
        subprocess_provider=subproc,
    )

    res_default = await svc.execute(
        ExecutionRequest(
            command=["pytest"],
            cwd=tmp_path,
            origin=ExecutionOrigin.TEST,
            sandbox_mode_override="auto",
        )
    )
    assert res_default.sandbox_mode == "docker"
    assert res_default.isolation_reason == "sandbox_mode_docker"
    assert len(docker.run_calls) == 1
    assert subproc.call_count == 0

    res_sub = await svc.execute(
        ExecutionRequest(
            command=["pytest"],
            cwd=tmp_path,
            origin=ExecutionOrigin.TEST,
            sandbox_mode_override="subprocess",
        )
    )
    assert res_sub.sandbox_mode == "subprocess"
    assert res_sub.enforcement == Enforcement.PARTIAL
    assert res_sub.isolation_reason is None
    assert subproc.call_count == 1


def test_probe_respects_untrusted_workspace_root(
    tmp_path: Path,
    deny_exec_config: None,
) -> None:
    """probe(workspace_root=...) 在未信任工作区始终返回 Docker 可用性。"""
    untrusted_dir = tmp_path / "untrusted"
    trusted_dir = tmp_path / "trusted"
    untrusted_dir.mkdir()
    trusted_dir.mkdir()
    _mark_trusted(trusted_dir)

    docker_up = FakeDockerProvider(full=True, reason="docker ready")
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_up,
        subprocess_provider=subproc,
    )

    # 无参 probe 返回当前 subprocess 模式可用性
    avail_default = svc.probe()
    assert avail_default.full is False
    assert avail_default.enforcement == Enforcement.PARTIAL

    # 传入未信任 workspace_root 返回 Docker 可用性
    avail_untrusted = svc.probe(workspace_root=untrusted_dir)
    assert avail_untrusted.full is True
    assert avail_untrusted.enforcement == Enforcement.FULL
    assert avail_untrusted.reason == "docker ready"

    # 传入已信任 workspace_root 返回 subprocess 可用性
    avail_trusted = svc.probe(workspace_root=trusted_dir)
    assert avail_trusted.full is False
    assert avail_trusted.enforcement == Enforcement.PARTIAL

    # Docker 不可用时，未信任工作区 probe 也应如实反馈 full=False 与 Docker 原因
    docker_down = FakeDockerProvider(full=False, reason="docker missing")
    svc_down = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_down,
        subprocess_provider=subproc,
    )
    avail_down = svc_down.probe(workspace_root=untrusted_dir)
    assert avail_down.full is False
    assert avail_down.reason == "docker missing"


@pytest.mark.asyncio
async def test_run_tests_and_bash_unpack_json_array_and_adapt_docker_shell_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    deny_exec_config: None,
) -> None:
    """已信任工作区未开沙箱跑本地 Host，开启隔离在 Windows 上自动切换为 sh -c，且自动解包 JSON 字符串命令。"""
    import json

    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.builtin import test_web_tools_ext
    from app.agent.tools import core_tools

    _mark_trusted(tmp_path)
    docker = FakeDockerProvider(full=True)
    subproc = SpySubprocessProvider()
    svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker,
        subprocess_provider=subproc,
    )
    monkeypatch.setattr(test_web_tools_ext, "get_execution_service", lambda: svc)
    monkeypatch.setattr(core_tools, "get_execution_service", lambda: svc)
    monkeypatch.setattr("app.agent.extensions.builtin.test_web_tools_ext._is_windows", lambda: True)
    monkeypatch.setattr("app.agent.tools.core_tools._is_windows", lambda: True)
    monkeypatch.setattr("app.agent.sandbox.execution._is_windows", lambda: True)

    assert svc.will_use_docker(cwd=tmp_path, require_isolation=False) is False
    assert svc.will_use_docker(cwd=tmp_path, require_isolation=True) is True

    # 1. 未开启沙箱：JSON 数组字符串被正确解包并路由到本地 subprocess，绝不进 Docker
    ctx_local = ExtensionContext(workspace_root=tmp_path, require_isolation=False)
    res_local = await test_web_tools_ext._exec_run_tests(
        {"command": '["python", "-m", "pytest", "test_app.py", "-q"]'},
        ctx_local,
    )
    payload_local = json.loads(res_local.content)
    assert payload_local["ok"] is True
    assert payload_local["sandbox_mode"] == "subprocess"
    assert len(docker.run_calls) == 0
    assert len(subproc.run_calls) == 1
    assert subproc.run_calls[0]["command"] == ["python", "-m", "pytest", "test_app.py", "-q"]

    # 2. 开启容器强隔离：即便宿主是 Windows，含链式符的命令也必须使用 sh -c 而非 powershell
    ctx_docker = ExtensionContext(
        workspace_root=tmp_path,
        require_isolation=True,
        allow_dangerous_commands=True,
    )
    res_docker_test = await test_web_tools_ext._exec_run_tests(
        {"command": "python -m pytest -q && echo done"},
        ctx_docker,
    )
    assert json.loads(res_docker_test.content)["sandbox_mode"] == "docker"
    assert docker.run_calls[0]["command"] == ["sh", "-c", "python -m pytest -q && echo done"]

    res_docker_bash = await core_tools._exec_bash({"command": "echo docker_bash"}, ctx_docker)
    assert json.loads(res_docker_bash.content)["sandbox_mode"] == "docker"
    assert docker.run_calls[1]["command"] == ["sh", "-c", "echo docker_bash"]

    # 3. bash 同样支持解包 JSON 数组字符串，并在未开沙箱时走本地 subprocess
    res_local_bash = await core_tools._exec_bash(
        {"command": '["python", "-c", "print(123)"]'},
        ctx_local,
    )
    assert json.loads(res_local_bash.content)["sandbox_mode"] == "subprocess"
    assert subproc.run_calls[1]["command"] == ["python", "-c", "print(123)"]

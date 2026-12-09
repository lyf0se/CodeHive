from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.sandbox.execution import ExecutionService, get_execution_service
from app.agent.sandbox.sandbox import SandboxAvailability
from app.agent.sandbox.test_runner import DockerRunner, SubprocessRunner, get_runner
from app.core.config import settings
from app.core.errors import AppError
from app.core.sandbox_settings import (
    get_effective_sandbox_mode,
    load_saved_sandbox_mode,
    set_sandbox_mode,
)
from app.main import app


@pytest.fixture
def isolated_sandbox_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离本地沙箱配置持久化文件与模式环境变量。"""
    monkeypatch.setattr(settings, "clone_root", tmp_path / "clones")
    monkeypatch.setattr(settings, "workspace_mode", "local")
    monkeypatch.setattr(settings, "sandbox_mode", "subprocess")
    return tmp_path


def test_sandbox_settings_persist_validate_and_server_guard(
    isolated_sandbox_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert load_saved_sandbox_mode() is None
    assert get_effective_sandbox_mode() == "subprocess"

    # 本地模式下切换到 docker 并持久化
    assert set_sandbox_mode("docker") == "docker"
    assert load_saved_sandbox_mode() == "docker"
    assert get_effective_sandbox_mode() == "docker"

    # 非法模式应拒绝
    with pytest.raises(AppError) as bad_err:
        set_sandbox_mode("invalid_mode")
    assert bad_err.value.code == "invalid_sandbox_mode"

    # server 模式下忽略持久化文件且拒绝界面修改
    monkeypatch.setattr(settings, "workspace_mode", "server")
    monkeypatch.setattr(settings, "sandbox_mode", "subprocess")
    assert load_saved_sandbox_mode() is None
    assert get_effective_sandbox_mode() == "subprocess"

    with pytest.raises(AppError) as server_err:
        set_sandbox_mode("docker")
    assert server_err.value.status_code == 403
    assert server_err.value.code == "server_mode_forbidden"


def test_explicit_execution_service_mode_not_overridden_by_saved_settings(
    isolated_sandbox_settings: Path,
) -> None:
    set_sandbox_mode("docker")
    explicit = ExecutionService(sandbox_mode="subprocess")
    dynamic = ExecutionService()
    assert explicit.sandbox_mode == "subprocess"
    assert dynamic.sandbox_mode == "docker"


def test_sandbox_status_and_hot_switch_endpoints(
    isolated_sandbox_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = get_execution_service()
    monkeypatch.setattr(
        svc._docker,
        "availability",
        lambda: SandboxAvailability(
            full=True,
            partial=True,
            reason="docker ok",
        ),
    )

    client = TestClient(app)

    # 初始状态应为 subprocess，同时暴露 docker_available 与 can_switch
    status_resp = client.get("/api/sandbox/status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["mode"] == "subprocess"
    assert body["can_switch"] is True
    assert body["docker_available"] is True
    assert body["docker_reason"] == "docker ok"

    # 热切换到 docker：立即反映到 get_execution_service() 和 test_runner.get_runner()
    put_docker = client.put("/api/sandbox/mode", json={"mode": "docker"})
    assert put_docker.status_code == 200
    docker_body = put_docker.json()
    assert docker_body["mode"] == "docker"
    assert docker_body["full"] is True
    assert docker_body["warning"] is None
    assert svc.sandbox_mode == "docker"

    monkeypatch.setattr(
        "app.agent.sandbox.test_runner.probe_sandbox",
        lambda: SandboxAvailability(
            full=True,
            partial=True,
            reason="docker ok",
        ),
    )
    assert isinstance(get_runner(), DockerRunner)

    # 切回 subprocess
    put_host = client.put("/api/sandbox/mode", json={"mode": "subprocess"})
    assert put_host.status_code == 200
    assert put_host.json()["mode"] == "subprocess"
    assert svc.sandbox_mode == "subprocess"
    assert isinstance(get_runner(), SubprocessRunner)

    # server 模式下拒绝切换并标记 can_switch=False
    monkeypatch.setattr(settings, "workspace_mode", "server")
    server_status = client.get("/api/sandbox/status")
    assert server_status.status_code == 200
    assert server_status.json()["can_switch"] is False

    blocked = client.put("/api/sandbox/mode", json={"mode": "docker"})
    assert blocked.status_code == 403

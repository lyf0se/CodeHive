"""Phase 4 后端全链路集成测试（Worktree 隔离路由、未信任仓库强隔离接线、LSP 退出清理）。"""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from app import main as main_mod
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.builtin.memory_ext import clear_path_recall_cache
from app.agent.extensions.ui_bridge import get_ui_bridge
from app.agent.sandbox.execution import ExecutionService
from app.agent.sandbox.sandbox import (
    CommandResult,
    Enforcement,
    SandboxAvailability,
    SandboxProvider,
    SandboxUnavailableError,
)
from app.agent.tools import lsp_client
from app.ai import http as ai_http
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import NotFoundError
from app.core.security import trust_marker_content
from app.kb.hot_graph import get_hot_graph
from app.memory import memory_extract
from app.schemas.chat import ChatRequest
from app.services import ai_settings_service, chat_service, worktree_session, workspace_service
from app.services.chat import prepare as chat_prepare
from app.services.chat import session_runner
from app.services.chat.tools import default_chat_registry
from app.services.chat.types import PreparedChat
from app.services.execution_root import ExecutionRoot, bind_execution_root, clear_execution_roots


class _FakeSession:
    """脱离真实 Postgres 的轻量异步数据库会话替身。"""

    async def execute(self, _stmt: Any) -> Any:
        class _Result:
            def scalar_one_or_none(self_inner) -> Any:
                return None

        return _Result()

    async def scalar(self, _stmt: Any) -> int:
        return 0

    async def get(self, _model: Any, _pk: Any) -> Any:
        return None

    def add(self, _obj: Any) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    @asynccontextmanager
    async def begin_nested(self):
        yield self


@asynccontextmanager
async def _noop_session_ctx() -> AsyncIterator[_FakeSession]:
    yield _FakeSession()


class _FakeDockerProvider(SandboxProvider):
    """可控可用性与执行结果的假 DockerSandbox。"""

    name = "docker"

    def __init__(self, *, full: bool = True, reason: str | None = None) -> None:
        self.full = full
        self.reason = reason or (
            "docker version succeeded" if full else "docker daemon not running"
        )
        self.run_calls: list[dict[str, Any]] = []

    def availability(self) -> SandboxAvailability:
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
            raise SandboxUnavailableError(f"docker unavailable: {self.reason}")
        return CommandResult(
            returncode=0,
            stdout="docker_exec_ok",
            stderr="",
            duration_s=0.04,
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


class _SpySubprocessProvider(SandboxProvider):
    """记录调用次数的假 SubprocessSandbox，确保强隔离下绝不降级调用宿主机进程。"""

    name = "subprocess"

    def __init__(self) -> None:
        self.run_calls: list[dict[str, Any]] = []

    def availability(self) -> SandboxAvailability:
        return SandboxAvailability(full=False, partial=True, reason="host subprocess")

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
            stdout="subprocess_exec_ok",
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


def _git(repo: Path, *args: str) -> str:
    """在指定目录同步执行 Git 命令并返回标准输出。"""
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.stdout


def _init_git_repo(repo_dir: Path) -> Path:
    """初始化带初始提交的测试用 Git 仓库。"""
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "config", "user.name", "CodeHive Tester")
    _git(repo_dir, "config", "user.email", "tester@codehive.local")
    _git(repo_dir, "config", "core.autocrlf", "false")
    (repo_dir / "app.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    _git(repo_dir, "add", "app.py")
    _git(repo_dir, "commit", "-q", "-m", "initial commit")
    return repo_dir


@pytest.fixture(autouse=True)
def _isolate_phase4_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """隔离全部进程内注册表并阻断外置 DB/Hook/MCP 开销。"""
    worktree_session.clear_worktree_sessions()
    clear_execution_roots()
    get_session_approvals().clear()
    get_ui_bridge().clear()
    session_runner.clear_runs()
    clear_path_recall_cache()
    get_hot_graph().clear_workspace(tmp_path)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)
    monkeypatch.setattr(settings, "hooks_enabled", False)
    monkeypatch.setattr(settings, "mcp_enabled", False)
    monkeypatch.setattr(settings, "worktree_root", tmp_path / "worktrees")
    yield
    main_mod.app.dependency_overrides.clear()
    worktree_session.clear_worktree_sessions()
    clear_execution_roots()
    get_session_approvals().clear()
    get_ui_bridge().clear()
    session_runner.clear_runs()
    clear_path_recall_cache()
    get_hot_graph().clear_workspace(tmp_path)


def _setup_route_workspace(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    allowed_conv_ids: set[uuid.UUID] | None = None,
) -> tuple[uuid.UUID, Any]:
    ws_id = uuid.uuid4()
    workspace = SimpleNamespace(
        id=ws_id,
        name="phase4-ws",
        root_path=str(root),
        active_index_job_id=uuid.uuid4(),
    )

    async def _fake_ensure_current(_db: Any) -> Any:
        return None

    async def _fake_get_workspace(_db: Any, target_ws_id: uuid.UUID) -> Any:
        assert target_ws_id == ws_id
        return workspace

    async def _fake_conv_for_workspace(
        _db: Any, target_ws_id: uuid.UUID, target_conv_id: uuid.UUID
    ) -> Any:
        if target_ws_id != ws_id or (
            allowed_conv_ids is not None and target_conv_id not in allowed_conv_ids
        ):
            raise NotFoundError(
                "conversation_not_found",
                f"conversation {target_conv_id} not found",
            )
        return SimpleNamespace(id=target_conv_id, workspace_id=target_ws_id)

    monkeypatch.setattr(ai_settings_service, "ensure_current", _fake_ensure_current)
    monkeypatch.setattr(workspace_service, "get_workspace", _fake_get_workspace)
    monkeypatch.setattr(chat_service, "_conversation_for_workspace", _fake_conv_for_workspace)

    async def _override_get_db() -> AsyncIterator[_FakeSession]:
        yield _FakeSession()

    main_mod.app.dependency_overrides[get_db] = _override_get_db
    return ws_id, workspace


# ---------------------------------------------------------------------------
# 1. API 路由全链路：GET /status 含 execution_root + Worktree CRUD/Merge/Discard
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.asyncio
async def test_worktree_routes_and_status_execution_root_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _init_git_repo(tmp_path / "repo")
    conv_id = uuid.uuid4()
    other_conv_id = uuid.uuid4()
    ws_id, _ = _setup_route_workspace(monkeypatch, repo, allowed_conv_ids={conv_id})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test"
    ) as client:
        # 1a. 未归属该工作区的会话必须返回 404
        missing_wt = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{other_conv_id}/worktree"
        )
        assert missing_wt.status_code == 404

        # 1b. 开启前 GET /status 中 execution_root 为主工作区 workspace
        status_before = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/status")
        assert status_before.status_code == 200
        er_before = status_before.json()["execution_root"]
        assert er_before["kind"] == "workspace"
        assert Path(er_before["root_path"]) == repo
        assert er_before["branch"] == ""
        assert er_before["exists"] is True

        # 1c. 开启前 GET /worktree 返回未激活状态
        wt_before = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree")
        assert wt_before.status_code == 200
        assert wt_before.json()["active"] is False
        assert wt_before.json()["kind"] == "workspace"

        # 1d. POST /worktree（空请求体 / `{}`）创建并绑定隔离 Worktree
        enable_resp = await client.post(f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree")
        assert enable_resp.status_code == 200
        enable_data = enable_resp.json()
        assert enable_data["active"] is True
        assert enable_data["kind"] == "worktree"
        wt_path = Path(enable_data["root_path"])
        branch_name = enable_data["branch"]
        assert wt_path.is_dir()
        assert wt_path != repo.resolve()
        assert branch_name.startswith("codehive/chat-")

        # 1e. 开启后 GET /status 中 execution_root 切换为 worktree + 分支名
        status_active = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/status")
        assert status_active.status_code == 200
        er_active = status_active.json()["execution_root"]
        assert er_active["kind"] == "worktree"
        assert Path(er_active["root_path"]) == wt_path
        assert er_active["branch"] == branch_name
        assert er_active["exists"] is True

        # 1f. 在 Worktree 内修改并新增文件，主工作区保持原状；GET /worktree 返回 Diff
        (wt_path / "app.py").write_text("VALUE = 42\n", encoding="utf-8", newline="\n")
        (wt_path / "feature.py").write_text("FEAT = True\n", encoding="utf-8", newline="\n")
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"
        assert not (repo / "feature.py").exists()

        wt_status_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree?include_diff=true"
        )
        assert wt_status_resp.status_code == 200
        wt_status = wt_status_resp.json()
        assert wt_status["active"] is True
        changed_paths = {item["path"] for item in wt_status["changed_files"]}
        assert changed_paths == {"app.py", "feature.py"}
        assert "+VALUE = 42" in wt_status["diff"]
        assert "+FEAT = True" in wt_status["diff"]

        # 1g. POST /worktree/merge 合入主工作区并清理 Worktree
        merge_resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree/merge",
            json={"cleanup": True},
        )
        assert merge_resp.status_code == 200
        merge_data = merge_resp.json()
        assert merge_data["merged"] is True
        assert merge_data["cleaned_up"] is True
        assert set(merge_data["changed_files"]) == {"app.py", "feature.py"}
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"
        assert (repo / "feature.py").read_text(encoding="utf-8") == "FEAT = True\n"
        assert not wt_path.exists()

        # 1h. 合入清理后 GET /status 回退至 workspace；DELETE /worktree 幂等返回
        status_after = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/status")
        assert status_after.status_code == 200
        assert status_after.json()["execution_root"]["kind"] == "workspace"

        discard_idempotent = await client.delete(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree"
        )
        assert discard_idempotent.status_code == 200
        assert discard_idempotent.json()["discarded"] is False

        # 1i. 再开启一次并显式 DELETE /worktree 丢弃未合入变更，主工作区保持不受污染
        enable_again = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree",
            json={"name": "throwaway-session"},
        )
        assert enable_again.status_code == 200
        wt_again_path = Path(enable_again.json()["root_path"])
        (wt_again_path / "app.py").write_text("VALUE = 999\n", encoding="utf-8")

        discard_resp = await client.delete(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/worktree"
        )
        assert discard_resp.status_code == 200
        assert discard_resp.json()["discarded"] is True
        assert not wt_again_path.exists()
        assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 42\n"


# ---------------------------------------------------------------------------
# 2. 工具全链路：Worktree 下基于主工作区 TRUSTED 校验 + require_isolation 透传
# ---------------------------------------------------------------------------


async def _exec_prepared_tool(
    tool_name: str, args: dict[str, Any], prepared: PreparedChat
) -> dict[str, Any]:
    reg = default_chat_registry()
    tool = reg.get(tool_name)
    assert tool is not None
    ctx = ExtensionContext(
        workspace_root=Path(prepared.root),
        workspace_root_origin=Path(prepared.workspace_root or prepared.root),
        require_isolation=prepared.require_isolation,
        conversation_id=str(prepared.conversation_id),
        allow_dangerous_commands=True,
    )
    res = await tool.execute(args, ctx)
    return json.loads(res.content)


@pytest.mark.asyncio
async def test_execute_tool_untrusted_worktree_forces_docker_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "main_ws"
    wt_root = tmp_path / "wt_dir"
    ws_root.mkdir()
    wt_root.mkdir()

    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    docker_down = _FakeDockerProvider(full=False, reason="docker daemon stopped")
    subproc_spy = _SpySubprocessProvider()
    exec_svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_down,
        subprocess_provider=subproc_spy,
    )
    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: exec_svc)

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(wt_root),
        workspace_root=str(ws_root),
        require_isolation=False,
    )

    # 2a. 主工作区未信任且 Docker 不可用：即便在 Worktree 中运行也 fail-closed，绝不降级宿主机
    out_cmd = await _exec_prepared_tool(
        "bash",
        {"command": ["python", "-c", "print('hi')"]},
        prepared,
    )
    assert out_cmd["ok"] is False
    assert out_cmd["error_code"] == "sandbox_unavailable"
    assert out_cmd["isolation_required"] is True
    assert "command execution failed:" in out_cmd["error"]
    assert len(subproc_spy.run_calls) == 0

    out_test = await _exec_prepared_tool(
        "run_tests",
        {"command": ["pytest", "-q"]},
        prepared,
    )
    assert out_test["ok"] is False
    assert out_test["error_code"] == "sandbox_unavailable"
    assert out_test["isolation_required"] is True
    assert "test execution failed:" in out_test["error"]
    assert len(subproc_spy.run_calls) == 0

    # 2b. 仅在主工作区写入 .codehive/TRUSTED（Worktree 内不写入），通过 workspace_root 透传放行
    (ws_root / ".codehive").mkdir(parents=True, exist_ok=True)
    (ws_root / ".codehive" / "TRUSTED").write_text(trust_marker_content(ws_root), encoding="utf-8")
    assert not (wt_root / ".codehive" / "TRUSTED").exists()

    out_trusted = await _exec_prepared_tool(
        "bash",
        {"command": ["python", "-c", "print('ok')"]},
        prepared,
    )
    assert out_trusted["ok"] is True
    assert out_trusted["sandbox_mode"] == "subprocess"
    assert "isolation_reason" not in out_trusted
    assert len(subproc_spy.run_calls) == 1
    assert Path(str(subproc_spy.run_calls[0]["cwd"])) == wt_root.resolve()


@pytest.mark.asyncio
async def test_chat_request_require_isolation_propagates_to_docker_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "main_ws"
    wt_root = tmp_path / "wt_dir"
    ws_root.mkdir()
    wt_root.mkdir()
    (ws_root / ".codehive").mkdir(parents=True, exist_ok=True)
    (ws_root / ".codehive" / "TRUSTED").write_text(trust_marker_content(ws_root), encoding="utf-8")

    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    workspace = SimpleNamespace(
        id=ws_id,
        root_path=str(ws_root),
        active_index_job_id=uuid.uuid4(),
    )
    conversation = SimpleNamespace(
        id=conv_id,
        workspace_id=ws_id,
        title="新会话",
        summary="",
        summary_count=0,
        context_stats={},
    )
    bind_execution_root(
        conv_id,
        ExecutionRoot(
            root_path=wt_root,
            kind="worktree",
            workspace_id=ws_id,
            conversation_id=conv_id,
            branch="codehive/chat-iso",
        ),
    )

    async def _fake_conv_for(_db: Any, _ws: Any, _payload: Any) -> Any:
        return conversation

    async def _fake_load_history(_db: Any, _conv: Any, _msg_id: Any) -> list[Any]:
        return []

    monkeypatch.setattr(chat_prepare, "_conversation_for", _fake_conv_for)
    monkeypatch.setattr(chat_prepare, "_load_history", _fake_load_history)

    req = ChatRequest(
        message="hi",
        conversation_id=conv_id,
        auto_retrieve=False,
        require_isolation=True,
    )
    prepared = await chat_prepare.prepare_chat(
        _FakeSession(),  # type: ignore[arg-type]
        workspace,  # type: ignore[arg-type]
        req,
    )
    assert prepared.root == str(wt_root)
    assert prepared.workspace_root == str(ws_root)
    assert prepared.require_isolation is True

    docker_ok = _FakeDockerProvider(full=True)
    subproc_spy = _SpySubprocessProvider()
    exec_svc = ExecutionService(
        sandbox_mode="subprocess",
        docker_provider=docker_ok,
        subprocess_provider=subproc_spy,
    )
    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: exec_svc)

    out = await _exec_prepared_tool(
        "bash",
        {"command": ["python", "-c", "print('isolated')"]},
        prepared,
    )
    assert out["ok"] is True
    assert out["sandbox_mode"] == "docker"
    assert out["isolation_reason"] == "require_isolation"
    assert out["enforcement"] == "full"
    assert len(docker_ok.run_calls) == 1
    assert Path(str(docker_ok.run_calls[0]["cwd"])) == wt_root.resolve()
    assert len(subproc_spy.run_calls) == 0


# ---------------------------------------------------------------------------
# 3. app.main lifespan 退出钩子：关闭常驻 LSP 进程（含异常兜底）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_app_lifespan_calls_lsp_shutdown_all_on_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import db as db_mod
    from app.services import recovery as recovery_mod

    monkeypatch.setattr(type(main_mod.settings), "ensure_dirs", lambda _self: None)
    monkeypatch.setattr(main_mod, "configure_logging", lambda: None)
    monkeypatch.setattr(main_mod, "init_db", AsyncMock())
    monkeypatch.setattr(db_mod, "SessionLocal", lambda: _noop_session_ctx())
    monkeypatch.setattr(recovery_mod, "recover_interrupted", AsyncMock(return_value=(0, 0)))
    dispose_mock = AsyncMock()
    monkeypatch.setattr(main_mod, "dispose_db", dispose_mock)
    close_http_mock = AsyncMock()
    monkeypatch.setattr(ai_http, "close_http_client", close_http_mock)
    monkeypatch.setattr(
        ai_settings_service,
        "load_into_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                llm_provider="test",
                llm_model="test-model",
                embedding_provider="hash",
                embedding_model="hash-1024",
            )
        ),
    )
    monkeypatch.setattr(memory_extract, "recover_pending_jobs", AsyncMock())

    shutdown_mock = AsyncMock(return_value=2)
    fake_manager = SimpleNamespace(shutdown_all=shutdown_mock)
    monkeypatch.setattr(lsp_client, "get_lsp_manager", lambda: fake_manager)

    async with main_mod.lifespan(main_mod.app):
        shutdown_mock.assert_not_awaited()

    shutdown_mock.assert_awaited_once()
    close_http_mock.assert_awaited_once()
    dispose_mock.assert_awaited_once()

    # 若 LSP shutdown_all 抛异常，仍应继续释放 HTTP 客户端与数据库引擎
    failing_shutdown = AsyncMock(side_effect=RuntimeError("lsp cleanup boom"))
    monkeypatch.setattr(
        lsp_client,
        "get_lsp_manager",
        lambda: SimpleNamespace(shutdown_all=failing_shutdown),
    )
    close_http_mock.reset_mock()
    dispose_mock.reset_mock()

    async with main_mod.lifespan(main_mod.app):
        pass

    failing_shutdown.assert_awaited_once()
    close_http_mock.assert_awaited_once()
    dispose_mock.assert_awaited_once()

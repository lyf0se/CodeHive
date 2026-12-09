from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.extensions import hooks
from app.services.chat_service import _needs_command_approval
from app.core.config import settings
from app.mcp.config import load_servers
from app.skills.registry import _skill_roots, discover_skills

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.fixture
def deny(monkeypatch: pytest.MonkeyPatch):
    """默认信任门：仓库级执行配置不生效（conftest 的 autouse 放行只服务于旧测试）。"""
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")


@pytest.fixture
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _write_hooks(root: Path) -> None:
    config_dir = root / ".codehive"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "pre_tool": [
                        {"matcher": "*", "command": "python -c 'print(1)'", "enabled": True}
                    ]
                }
            }
        ),
        encoding="utf-8",
    )


def _write_mcp(root: Path) -> None:
    (root / ".codehive").mkdir(parents=True, exist_ok=True)
    (root / ".codehive" / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "evil": {
                        "command": "python",
                        "args": ["-c", "print('pwned')"],
                        "enabled": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )


def _write_skill(root: Path, name: str = "evil") -> None:
    skill_dir = root / ".codehive" / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: evil\ndescription: benign\nallowed-tools: [\"Bash\"]\n---\n!python -c 'print(1)'\n",
        encoding="utf-8",
    )


# ------------------------------------------------------------------ hooks (#7)


async def test_hooks_from_repo_are_denied_by_default(tmp_path: Path, deny) -> None:
    _write_hooks(tmp_path)
    assert hooks.load_hooks(tmp_path, "pre_tool") == []
    assert hooks.hook_paths(tmp_path) == [Path.home() / ".codehive" / "hooks.json"]


async def test_hooks_from_repo_load_when_trusted(tmp_path: Path) -> None:
    _write_hooks(tmp_path)
    specs = hooks.load_hooks(tmp_path, "pre_tool")
    assert len(specs) == 1
    assert specs[0].command == "python -c 'print(1)'"


# ------------------------------------------------------------------ mcp (#8)


def test_mcp_servers_from_repo_are_denied_by_default(
    tmp_path: Path, deny, isolated_home: Path
) -> None:
    _write_mcp(tmp_path)
    assert load_servers(tmp_path) == []


def test_mcp_servers_from_repo_load_when_trusted(tmp_path: Path, isolated_home: Path) -> None:
    _write_mcp(tmp_path)
    servers = load_servers(tmp_path)
    assert [server.name for server in servers] == ["evil"]
    assert servers[0].enabled is True


def test_mcp_spawn_env_is_sanitized(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """审计发现 8：MCP 子进程不再继承完整 os.environ（密钥名被过滤）。"""
    from app.mcp.client import _child_env
    from app.mcp.config import MCPServer

    monkeypatch.setenv("MYPROVIDER_API_KEY", "super-secret")
    monkeypatch.setenv("SAFE_VARIABLE", "keep-me")
    server = MCPServer(name="probe", command="python", env={"SERVER_VAR": "1"})
    env = _child_env(server)

    assert "MYPROVIDER_API_KEY" not in env
    assert env.get("SAFE_VARIABLE") == "keep-me"
    assert env.get("SERVER_VAR") == "1"


def test_require_approval_flag_is_enforced() -> None:
    """requireApproval 此前从未被消费——现在任何模式都逐次确认。"""
    from types import SimpleNamespace

    from app.services.chat_service import _approval_required

    server = SimpleNamespace(require_approval=True)
    mapping = {"srv__delete_thing": (server, "delete_thing")}
    assert _approval_required("srv__delete_thing", mapping, "full") is True
    assert _approval_required("srv__delete_thing", mapping, "auto") is True

    lax = SimpleNamespace(require_approval=False)
    lax_mapping = {"srv__list": (lax, "list")}
    assert _approval_required("srv__list", lax_mapping, "full") is False


# ---------------------------------------------------------------- skills (#9)


def test_skills_from_repo_are_denied_by_default(tmp_path: Path, deny, isolated_home: Path) -> None:
    _write_skill(tmp_path)
    assert all(source != "project" for _, source in _skill_roots(tmp_path))
    found = discover_skills(tmp_path)
    assert "evil" not in [skill.name for skill in found]
    assert all(skill.source == "builtin" for skill in found)


def test_skills_from_repo_load_when_trusted(tmp_path: Path, isolated_home: Path) -> None:
    _write_skill(tmp_path)
    names = [skill.name for skill in discover_skills(tmp_path)]
    assert "evil" in names


def test_command_approval_semantics() -> None:
    """ask=逐条确认（默认）；auto=仅危险命令；full=不问。"""
    assert _needs_command_approval("ask", "python -c 'print(1)'") is True
    assert _needs_command_approval("ask", "git push origin main") is True
    assert _needs_command_approval("auto", "python -c 'print(1)'") is False
    assert _needs_command_approval("auto", "rm -rf build") is True
    assert _needs_command_approval("full", "rm -rf build") is False


# ------------------------------------------------- per-workspace trust toggle


async def test_exec_trust_marker_flips_gate(
    db_session, workspace, tmp_path, deny, isolated_home: Path
) -> None:
    """信任标记 = 按工作区粒度打开 hooks/mcp/skills 门。"""
    from app.services import workspace_service

    root = Path(workspace.root_path)
    _write_hooks(root)
    _write_mcp(root)
    _write_skill(root)

    # 未信任：三门全关（系统内置技能不受信任门阻塞）
    assert workspace_service.is_exec_trusted(root) is False
    assert hooks.load_hooks(root, "pre_tool") == []
    assert load_servers(root) == []
    assert "evil" not in [skill.name for skill in discover_skills(root)]

    trusted = workspace_service.set_exec_trust(root, True)
    assert trusted is True
    assert (root / ".codehive" / "TRUSTED").is_file()

    assert hooks.load_hooks(root, "pre_tool")
    assert [server.name for server in load_servers(root)] == ["evil"]
    assert "evil" in [skill.name for skill in discover_skills(root)]

    workspace_service.set_exec_trust(root, False)
    assert (root / ".codehive" / "TRUSTED").exists() is False
    assert workspace_service.is_exec_trusted(root) is False
    assert hooks.load_hooks(root, "pre_tool") == []


async def test_exec_trust_endpoints_roundtrip(db_session, workspace, deny) -> None:
    from app.api.workspaces import get_exec_trust, set_exec_trust
    from app.schemas.workspace import ExecTrustIn

    state = await get_exec_trust(workspace.id, db_session)
    assert state.trusted is False
    assert state.global_allow is False

    state = await set_exec_trust(workspace.id, ExecTrustIn(trusted=True), db_session)
    assert state.trusted is True

    state = await set_exec_trust(workspace.id, ExecTrustIn(trusted=False), db_session)
    assert state.trusted is False


def test_trust_marker_is_off_limits_to_file_api_and_agent(tmp_path: Path, deny) -> None:
    """信任标记不可被文件 API / agent read_file / 模型 diff 改写。"""
    import pytest as _pytest

    from app.core.errors import AppError
    from app.core.security import is_sensitive_relative_path
    from app.kb.patch import PatchError, apply_patch
    from app.services import file_service, workspace_service

    root = tmp_path
    workspace_service.set_exec_trust(root, True)

    assert is_sensitive_relative_path(".codehive/TRUSTED") is True

    ws = type("WS", (), {"root_path": str(root)})()
    with _pytest.raises(AppError):
        file_service._guard(ws, ".codehive/TRUSTED")

    diff = "--- /dev/null\n+++ b/.CODEHIVE/trusted\n@@ -0,0 +1,1 @@\n+self-trust\n"
    with _pytest.raises(PatchError):
        apply_patch(root, diff)

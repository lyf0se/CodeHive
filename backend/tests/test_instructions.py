from __future__ import annotations

from pathlib import Path

from app.agent.extensions.instructions import (
    MAX_TOTAL_CHARS,
    load_instructions,
    render_instructions,
    with_instructions,
)


def test_loads_global_and_project_files(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".codehive").mkdir(parents=True)
    (home / ".codehive" / "AGENT.md").write_text("全局规则", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)

    workspace = tmp_path / "ws"
    (workspace / ".codehive").mkdir(parents=True)
    (workspace / "AGENT.md").write_text("项目根规则", encoding="utf-8")
    (workspace / ".codehive" / "AGENT.md").write_text("应用规则", encoding="utf-8")

    data = load_instructions(workspace)

    assert [item.scope for item in data.files] == ["global", "project", "project"]
    rendered = render_instructions(workspace)
    assert rendered.index("全局规则") < rendered.index("项目根规则")
    assert rendered.index("项目根规则") < rendered.index("应用规则")


def test_ignores_global_agents_directory(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".agents").mkdir(parents=True)
    (home / ".agents" / "AGENT.md").write_text("不应读取", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    assert load_instructions(workspace).files == []


def test_loads_plural_agents_md(tmp_path: Path, monkeypatch) -> None:
    """审计 #15：兼容 AGENTS.md（复数）与跨工具 CLAUDE.md。"""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("复数 AGENTS 规则", encoding="utf-8")

    data = load_instructions(workspace)

    assert [item.text for item in data.files] == ["复数 AGENTS 规则"]


def test_total_size_is_capped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    (workspace / ".codehive").mkdir(parents=True)
    (workspace / "AGENT.md").write_text("a" * (MAX_TOTAL_CHARS - 10), encoding="utf-8")
    (workspace / ".codehive" / "AGENT.md").write_text("b" * 100, encoding="utf-8")

    data = load_instructions(workspace)

    assert sum(len(item.text) for item in data.files) <= MAX_TOTAL_CHARS


def test_with_instructions_appends_block(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENT.md").write_text("只改相关文件", encoding="utf-8")

    prompt = with_instructions(workspace, "系统提示")

    assert prompt.startswith("系统提示")
    assert "只改相关文件" in prompt


def test_with_instructions_keeps_prompt_when_empty(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    assert with_instructions(workspace, "系统提示") == "系统提示"


def test_nested_directories_pick_agent_md_upward(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    (workspace / "src" / "api").mkdir(parents=True)
    (workspace / "AGENT.md").write_text("根规则", encoding="utf-8")
    (workspace / "src" / "AGENT.md").write_text("src 规则", encoding="utf-8")
    (workspace / "src" / "api" / "AGENT.md").write_text("api 规则", encoding="utf-8")

    rendered = render_instructions(workspace, "src/api/routes.py")

    assert rendered.index("根规则") < rendered.index("src 规则")
    assert rendered.index("src 规则") < rendered.index("api 规则")
    assert [item.scope for item in load_instructions(workspace, "src/api").files] == [
        "project",
        "nested",
        "nested",
    ]


def test_agent_override_wins_inside_a_directory(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    (workspace / "src").mkdir(parents=True)
    (workspace / "AGENT.md").write_text("普通规则", encoding="utf-8")
    (workspace / "AGENT.override.md").write_text("覆盖规则", encoding="utf-8")
    (workspace / "src" / "AGENT.md").write_text("src 普通", encoding="utf-8")
    (workspace / "src" / "AGENT.override.md").write_text("src 覆盖", encoding="utf-8")

    rendered = render_instructions(workspace, "src/main.py")

    assert "覆盖规则" in rendered and "普通规则" not in rendered
    assert "src 覆盖" in rendered and "src 普通" not in rendered


def test_nested_ignores_paths_outside_the_workspace(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "AGENT.md").write_text("外部规则", encoding="utf-8")

    assert load_instructions(workspace, "../outside/AGENT.md").files == []


def test_repo_instructions_denied_until_trusted(tmp_path: Path, monkeypatch) -> None:
    """审计遗留：仓库自带 AGENT.md 是潜在的指令注入源，默认（deny）不加载。"""
    from app.core.config import settings
    from app.services import workspace_service

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home" / ".codehive").mkdir(parents=True)
    (tmp_path / "home" / ".codehive" / "AGENT.md").write_text("全局规则", encoding="utf-8")
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    workspace = tmp_path / "ws"
    (workspace / ".codehive").mkdir(parents=True)
    (workspace / "AGENT.md").write_text("注入的项目规则", encoding="utf-8")
    (workspace / ".codehive" / "AGENT.md").write_text("注入的应用规则", encoding="utf-8")
    (workspace / "src").mkdir()
    (workspace / "src" / "AGENT.md").write_text("注入的局部规则", encoding="utf-8")

    data = load_instructions(workspace, "src/api/routes.py")
    assert [item.scope for item in data.files] == ["global"]
    assert "注入" not in render_instructions(workspace)

    # 标记信任后恢复加载（项目级 + 嵌套级都回来）。
    workspace_service.set_exec_trust(workspace, True)
    rendered = render_instructions(workspace, "src/api/routes.py")
    assert "注入的项目规则" in rendered
    assert "注入的局部规则" in rendered


# ----------------------------------------------------------------------
# S2-P2-3：异常容错与 Worktree 信任根
# ----------------------------------------------------------------------
def test_nested_directories_tolerates_invalid_focus(tmp_path: Path) -> None:
    """非法 focus（含 NUL 等）不得抛异常，返回空列表。"""
    from app.agent.extensions.instructions import nested_directories

    root = tmp_path / "ws"
    root.mkdir()
    assert nested_directories(root, "\x00invalid") == []
    assert nested_directories(root, "") == []
    assert nested_directories(root, "../escape") == []


def test_load_instructions_uses_trust_root_for_worktree(tmp_path: Path, monkeypatch) -> None:
    """Worktree 路径未受信任，但主仓 trust_root 受信任时仍加载项目级指令。"""
    from app.agent.extensions import instructions as instructions_mod

    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    (tmp_path / "home" / ".codehive").mkdir(parents=True)

    main_repo = tmp_path / "main-repo"
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / "AGENT.md").write_text("Worktree 规则", encoding="utf-8")

    trusted_roots: list[Path] = []

    def fake_trust(root: Path) -> bool:
        trusted_roots.append(Path(root))
        return Path(root) == main_repo

    monkeypatch.setattr(instructions_mod, "is_repo_exec_config_trusted", fake_trust)

    # 不传 trust_root：按 worktree 判定 -> 未信任，项目级指令不加载。
    assert load_instructions(worktree).files == []
    # 传主仓 trust_root：按主仓判定 -> 受信任，项目级指令加载。
    data = load_instructions(worktree, trust_root=main_repo)
    assert [item.text for item in data.files] == ["Worktree 规则"]
    assert trusted_roots[-1] == main_repo

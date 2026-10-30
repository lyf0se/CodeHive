from __future__ import annotations

from pathlib import Path

from app.agents.instructions import (
    MAX_INSTRUCTION_CHARS,
    load_instructions,
    render_instructions,
    with_instructions,
)


def test_loads_project_and_global_files(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".agents").mkdir(parents=True)
    (home / ".agents" / "AGENTS.md").write_text("全局规则", encoding="utf-8")
    monkeypatch.setattr(Path, "home", lambda: home)

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("项目规则", encoding="utf-8")

    data = load_instructions(workspace)

    assert data.global_ is not None and data.global_.text == "全局规则"
    assert data.project is not None and data.project.text == "项目规则"
    rendered = render_instructions(workspace)
    assert rendered.index("全局规则") < rendered.index("项目规则")


def test_agent_md_wins_over_agents_md(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("复数版本", encoding="utf-8")
    (workspace / "AGENT.md").write_text("单数版本", encoding="utf-8")

    data = load_instructions(workspace)

    assert data.project is not None and data.project.text == "单数版本"


def test_instructions_are_truncated(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "AGENT.md").write_text("x" * (MAX_INSTRUCTION_CHARS + 100), encoding="utf-8")

    data = load_instructions(workspace)

    assert data.project is not None
    assert len(data.project.text) == MAX_INSTRUCTION_CHARS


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

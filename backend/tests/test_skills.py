from __future__ import annotations

from pathlib import Path

from app.skills.commands import (
    extract_mentions,
    load_mentions,
    parse_skill_command,
    render_mentions,
)
from app.skills.registry import discover_skills, find_skill


def _write_skill(root: Path, name: str, description: str, body: str) -> None:
    folder = root / ".codehive" / "skills" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "AGENT.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n",
        encoding="utf-8",
    )


def test_discovers_project_skills(tmp_path: Path) -> None:
    _write_skill(tmp_path, "reviewer", "Review a diff", "Check correctness.")

    skills = [skill for skill in discover_skills(tmp_path) if skill.source == "project"]

    assert [skill.name for skill in skills] == ["reviewer"]
    assert skills[0].description == "Review a diff"
    assert "Check correctness." in skills[0].body
    assert find_skill(tmp_path, "reviewer") is not None


def test_parse_skill_command_returns_question_and_skill(tmp_path: Path) -> None:
    _write_skill(tmp_path, "reviewer", "Review a diff", "Check correctness.")

    question, skill = parse_skill_command("/reviewer 看看这个 diff", tmp_path)

    assert question == "看看这个 diff"
    assert skill is not None and skill.name == "reviewer"


def test_parse_skill_command_keeps_unknown_commands(tmp_path: Path) -> None:
    question, skill = parse_skill_command("/unknown hello", tmp_path)

    assert question == "/unknown hello"
    assert skill is None


def test_extract_mentions_ignores_emails() -> None:
    text = "看 @app/service.py 和 @tests/test_x.py，联系 me@example.com"

    assert extract_mentions(text) == ["app/service.py", "tests/test_x.py"]


def test_load_mentions_reads_files_and_blocks_escapes(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text("print('hi')\nprint('bye')\n", encoding="utf-8")

    files = load_mentions(tmp_path, ["app/service.py", "../secret.txt", "app/missing.py"])

    assert [item.path for item in files] == ["app/service.py"]
    assert files[0].line_count == 3
    rendered = render_mentions(files)
    assert '<file path="app/service.py">' in rendered
    assert "print('hi')" in rendered


def test_codehive_directory_wins_over_agents(tmp_path: Path) -> None:
    _write_skill(tmp_path, "reviewer", "from codehive", "A")
    folder = tmp_path / ".agents" / "skills" / "reviewer"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "AGENT.md").write_text(
        "---\nname: reviewer\ndescription: from agents\n---\n\nB\n", encoding="utf-8"
    )

    skills = [skill for skill in discover_skills(tmp_path) if skill.source == "project"]
    reviewer = next(skill for skill in skills if skill.name == "reviewer")

    assert reviewer.description == "from codehive"

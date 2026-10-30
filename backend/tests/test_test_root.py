from __future__ import annotations

from pathlib import Path

from app.services.test_service import resolve_test_root


def test_keeps_root_when_it_is_a_python_project(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()

    assert resolve_test_root(tmp_path, "python", None) == tmp_path


def test_uses_the_single_nested_python_project(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (backend / "tests").mkdir()

    assert resolve_test_root(tmp_path, "python", None) == backend


def test_ambiguous_nested_projects_keep_the_root(tmp_path: Path) -> None:
    for name in ("backend", "services"):
        project = tmp_path / name
        project.mkdir()
        (project / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        (project / "tests").mkdir()

    assert resolve_test_root(tmp_path, "python", None) == tmp_path


def test_explicit_target_keeps_the_root(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (backend / "tests").mkdir()

    assert resolve_test_root(tmp_path, "python", "backend/tests") == tmp_path


def test_other_languages_keep_the_root(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (backend / "tests").mkdir()

    assert resolve_test_root(tmp_path, "java", None) == tmp_path

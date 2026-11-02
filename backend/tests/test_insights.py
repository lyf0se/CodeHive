from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.kb.insights import compute_insights, render_repo_map


def _file(name: str) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), path=name, language="python")


def _symbol(file, name: str, kind: str, **kwargs) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        file_id=file.id,
        name=name,
        qualified_name=kwargs.get("qualified_name", f"app.{name}"),
        kind=kind,
        start_line=kwargs.get("start_line", 1),
        signature=kwargs.get("signature"),
        meta=kwargs.get("meta") or {},
    )


def test_compute_insights_finds_entry_points_and_god_nodes() -> None:
    service = _file("app/service.py")
    api = _file("app/api.py")
    test_api = _file("tests/test_api.py")
    auth = _symbol(service, "AuthService", "class")
    login = _symbol(service, "login", "method", signature="def login(self):")
    route = _symbol(
        api,
        "login_route",
        "function",
        meta={"decorators": ['@router.post("/login")']},
    )
    test_login = _symbol(test_api, "test_login_route", "function")

    insights = compute_insights(
        [service, api, test_api],
        [
            SimpleNamespace(file_id=api.id, target_file_id=service.id),
            SimpleNamespace(file_id=test_api.id, target_file_id=api.id),
        ],
        [
            SimpleNamespace(source_symbol_id=route.id, target_symbol_id=login.id),
            SimpleNamespace(source_symbol_id=test_login.id, target_symbol_id=route.id),
        ],
        [auth, login, route, test_login],
    )

    assert insights["communities"]
    assert any(item["name"] == "login" for item in insights["god_nodes"])
    entry = next(item for item in insights["entry_points"] if item["name"] == "login_route")
    assert entry["route"] == "/login"
    assert insights["cycles"] == []


def test_compute_insights_detects_import_cycle() -> None:
    first = _file("app/a.py")
    second = _file("app/b.py")

    insights = compute_insights(
        [first, second],
        [
            SimpleNamespace(file_id=first.id, target_file_id=second.id),
            SimpleNamespace(file_id=second.id, target_file_id=first.id),
        ],
        [],
        [],
    )

    assert insights["cycles"]
    assert set(insights["cycles"][0]["files"]) == {"app/a.py", "app/b.py"}


def test_render_repo_map_is_compact_and_optional() -> None:
    assert render_repo_map(None) == ""

    text = render_repo_map(
        {
            "communities": [
                {"label": "app.services", "files": 3, "examples": ["AuthService"]}
            ],
            "entry_points": [
                {"name": "login_route", "path": "app/api.py", "line": 8, "route": "/login"}
            ],
            "god_nodes": [{"name": "AuthService", "degree": 7}],
        }
    )

    assert "仓库地图" in text
    assert "login_route" in text
    assert "AuthService" in text

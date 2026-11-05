from __future__ import annotations

import uuid
from types import SimpleNamespace

from app.services.index_service import (
    _absolute_python_import,
    _find_imported_symbol,
    _import_candidates,
    _module_keys,
)


def test_absolute_python_import_from_same_package() -> None:
    assert (
        _absolute_python_import(".models.Order", "app/services/auth.py")
        == "app.services.models.Order"
    )


def test_absolute_python_import_from_parent_package() -> None:
    assert (
        _absolute_python_import("..core.Token", "app/services/auth.py")
        == "app.core.Token"
    )
    assert (
        _absolute_python_import("..models", "app/services/auth.py")
        == "app.models"
    )


def test_absolute_python_import_inside_package_init() -> None:
    assert (
        _absolute_python_import(".models", "app/services/__init__.py")
        == "app.services.models"
    )


def test_import_candidates_prefers_longest_module_prefix() -> None:
    assert _import_candidates("app.services.models.Order") == [
        "app.services.models.Order",
        "app.services.models",
        "app.services",
        "app",
    ]


def test_module_keys_for_python_and_java() -> None:
    assert "app.service" in _module_keys("src/app/service.py", "python")
    assert "app.service" in _module_keys("backend/app/service.py", "python")
    assert "service" in _module_keys("backend/app/service.py", "python")
    assert _module_keys(
        "src/main/java/com/example/demo/OrderService.java", "java"
    ) == ["com.example.demo.OrderService"]


def test_find_imported_symbol_prefers_named_class() -> None:
    user = SimpleNamespace(
        id=uuid.uuid4(),
        name="User",
        qualified_name="app.models.User",
        kind="class",
        start_line=3,
    )
    helper = SimpleNamespace(
        id=uuid.uuid4(),
        name="helper",
        qualified_name="app.models.helper",
        kind="function",
        start_line=10,
    )

    symbol_id, qualified_name, kind = _find_imported_symbol(
        [user, helper],
        "User",
        SimpleNamespace(path="app/models.py"),
        "module",
    )

    assert symbol_id == user.id
    assert qualified_name == "app.models.User"
    assert kind == "type"


def test_find_imported_symbol_returns_module_for_ambiguous_names() -> None:
    first = SimpleNamespace(
        id=uuid.uuid4(),
        name="load",
        qualified_name="app.a.load",
        kind="function",
        start_line=1,
    )
    second = SimpleNamespace(
        id=uuid.uuid4(),
        name="load",
        qualified_name="app.b.load",
        kind="function",
        start_line=2,
    )

    symbol_id, qualified_name, kind = _find_imported_symbol(
        [first, second],
        "",
        SimpleNamespace(path="app/load.py"),
        "module",
    )

    assert symbol_id is None
    assert qualified_name is None
    assert kind == "module"

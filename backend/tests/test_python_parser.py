from __future__ import annotations

from app.kb.languages.python_lang import PythonLanguage

SOURCE = '''
import os
from pathlib import Path

from .models import Order


class OrderService:
    """Handles orders."""

    def __init__(self, repo):
        self.repo = repo

    def create(self, payload):
        order = Order(payload)
        self.repo.save(order)
        self._notify(order)
        return order

    def _notify(self, order):
        print(order)


def helper(path: str) -> Path:
    return Path(path)
'''


def test_python_symbols_and_qualnames() -> None:
    parsed = PythonLanguage().parse("app/service.py", SOURCE)
    names = {symbol.qualified_name for symbol in parsed.symbols}
    assert "app.service" in names
    assert "app.service.OrderService" in names
    assert "app.service.OrderService.create" in names
    assert "app.service.helper" in names

    create = next(s for s in parsed.symbols if s.name == "create")
    assert create.kind == "method"
    assert create.parent_qualified_name == "app.service.OrderService"
    assert create.signature and create.signature.startswith("def create")


def test_python_calls_and_imports() -> None:
    parsed = PythonLanguage().parse("app/service.py", SOURCE)
    calls = {(r.source_qualified_name, r.target_name) for r in parsed.relations}
    assert ("app.service.OrderService.create", "Order") in calls
    assert ("app.service.OrderService.create", "save") in calls
    assert ("app.service.OrderService.create", "_notify") in calls

    imports = {item.imported_name for item in parsed.imports}
    assert "os" in imports
    assert "pathlib.Path" in imports
    assert ".models.Order" in imports or "models.Order" in imports


def test_docstring_and_module() -> None:
    parsed = PythonLanguage().parse("app/service.py", SOURCE)
    service = next(s for s in parsed.symbols if s.name == "OrderService")
    assert service.docstring == "Handles orders."
    assert parsed.error is None


def test_python_relations_carry_call_site() -> None:
    parsed = PythonLanguage().parse("app/service.py", SOURCE)
    calls = [r for r in parsed.relations if r.type == "calls"]
    assert calls
    assert all(r.line > 0 for r in calls)
    assert all(r.column > 0 for r in calls)


def test_relative_import_names_do_not_double_the_dot() -> None:
    from app.kb.models import ParsedImport

    assert ParsedImport(module=".", name="models").imported_name == ".models"
    assert ParsedImport(module="..", name="models").imported_name == "..models"
    assert ParsedImport(module=".models", name="Order").imported_name == ".models.Order"

from __future__ import annotations

from pathlib import Path

from app.services import test_generation_service as service


class _Symbol:
    def __init__(self, name: str, qualified_name: str) -> None:
        self.name = name
        self.qualified_name = qualified_name
        self.language = "java"


def test_java_target_derives_package_and_path() -> None:
    symbol = _Symbol("cancel", "com.example.order.Order.cancel")
    package, class_name, path = service._java_test_target(symbol)  # type: ignore[arg-type]

    assert package == "com.example.order"
    assert class_name == "OrderGeneratedTest"
    assert path == "src/test/java/com/example/order/OrderGeneratedTest.java"


def test_java_source_adds_missing_package_and_class() -> None:
    code = service._java_test_source(
        "com.example.order", "OrderGeneratedTest", "import org.junit.jupiter.api.Test;"
    )

    assert code.startswith("package com.example.order;")
    assert "class OrderGeneratedTest" in code


def test_java_source_keeps_existing_package() -> None:
    body = "package com.example.order;\n\nclass OrderCancelTest {\n}\n"
    code = service._java_test_source("com.example.other", "OrderGeneratedTest", body)

    assert code.count("package ") == 1
    assert "com.example.order" in code


def test_java_class_name_follows_generated_class() -> None:
    code = "package x;\n\npublic final class OrderCancelTest {\n}\n"

    assert service._java_class_name(code, "OrderGeneratedTest") == "OrderCancelTest"
    assert service._java_class_name("import x.Y;\n", "Fallback") == "Fallback"


def test_python_test_path_is_sanitized() -> None:
    symbol = _Symbol("discount_for", "app.discount.PercentageDiscount.discount_for")

    assert service._python_test_path(symbol) == "tests/test_generated_discount_for.py"  # type: ignore[arg-type]


def test_strip_fence_removes_markdown_wrapper() -> None:
    raw = "```python\ndef test_x():\n    assert True\n```"

    assert service._strip_fence(raw).startswith("def test_x")


def test_file_context_prefers_whole_small_file(tmp_path: Path) -> None:
    path = tmp_path / "app" / "demo.py"
    path.parent.mkdir(parents=True)
    path.write_text("class Demo:\n    def run(self):\n        return 1\n", encoding="utf-8")

    context = service._read_file_context(tmp_path, "app/demo.py", 2, 3)

    assert "class Demo" in context
    assert "目标符号位于第 2-3 行" in context

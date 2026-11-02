from __future__ import annotations

from app.kb.languages.java_lang import JavaLanguage

SOURCE = '''
package com.example.demo;

import java.util.List;
import com.example.demo.repo.OrderRepository;

public class OrderService implements OrderUseCase {
    private final OrderRepository repository;

    public OrderService(OrderRepository repository) {
        this.repository = repository;
    }

    @Override
    public Order create(OrderRequest request) {
        Order order = new Order(request.id(), request.amount());
        repository.save(order);
        return order;
    }

    private void audit(Order order) {
        System.out.println(order);
    }
}
'''


def test_java_symbols() -> None:
    parsed = JavaLanguage().parse("src/main/java/com/example/demo/OrderService.java", SOURCE)
    names = {symbol.qualified_name for symbol in parsed.symbols}
    assert "com.example.demo.OrderService" in names
    assert "com.example.demo.OrderService.create" in names
    assert "com.example.demo.OrderService.OrderService" in names
    assert parsed.module_name == "com.example.demo"


def test_java_relations() -> None:
    parsed = JavaLanguage().parse("src/main/java/com/example/demo/OrderService.java", SOURCE)
    extends = [r for r in parsed.relations if r.type == "implements"]
    assert extends and extends[0].target_name == "OrderUseCase"

    overrides = [r for r in parsed.relations if r.type == "overrides"]
    assert overrides and overrides[0].target_name == "create"

    calls = {(r.source_qualified_name, r.target_name) for r in parsed.relations}
    assert ("com.example.demo.OrderService.create", "save") in calls


def test_java_imports() -> None:
    parsed = JavaLanguage().parse("src/main/java/com/example/demo/OrderService.java", SOURCE)
    imports = {item.module for item in parsed.imports}
    assert "java.util.List" in imports
    assert "com.example.demo.repo.OrderRepository" in imports

    repository = next(
        item for item in parsed.imports if item.module.endswith("OrderRepository")
    )
    assert repository.local_name == "OrderRepository"
    assert repository.imported_name == "com.example.demo.repo.OrderRepository"


def test_java_relations_carry_call_site() -> None:
    parsed = JavaLanguage().parse("src/main/java/com/example/demo/OrderService.java", SOURCE)
    calls = [r for r in parsed.relations if r.type == "calls"]
    assert calls
    assert all(r.line > 0 for r in calls)
    assert all(r.column > 0 for r in calls)

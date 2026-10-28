from __future__ import annotations

import pytest

from app.discount import BulkDiscount, PercentageDiscount
from app.models import OrderItem, OrderStatus
from app.repository import OrderRepository
from app.service import InvalidOrderError, OrderNotFoundError, OrderService


class FakeInventory:
    def __init__(self, available: bool = True) -> None:
        self.available = available
        self.reservations: list[tuple[str, int]] = []

    def reserve(self, sku: str, quantity: int) -> bool:
        self.reservations.append((sku, quantity))
        return self.available


@pytest.fixture
def repository() -> OrderRepository:
    return OrderRepository()


@pytest.fixture
def inventory() -> FakeInventory:
    return FakeInventory()


@pytest.fixture
def service(repository: OrderRepository, inventory: FakeInventory) -> OrderService:
    return OrderService(
        repository=repository,
        inventory=inventory,
        policies=[PercentageDiscount(0.1), BulkDiscount(threshold=5, rate=0.2)],
    )


def test_create_order_persists_and_prices(service: OrderService, repository: OrderRepository) -> None:
    items = [OrderItem("keyboard", 50.0, 2)]

    order = service.create_order("customer-1", items)

    assert order.id == 1
    assert order.status is OrderStatus.CREATED
    assert order.discount == pytest.approx(10.0)
    assert order.total == pytest.approx(90.0)
    assert repository.count() == 1


def test_bulk_discount_applies_to_large_orders(service: OrderService) -> None:
    items = [OrderItem("cable", 10.0, 3), OrderItem("adapter", 10.0, 3)]

    order = service.create_order("customer-2", items)

    assert order.subtotal == pytest.approx(60.0)
    assert order.discount == pytest.approx(12.0)
    assert order.total == pytest.approx(48.0)


def test_quote_does_not_reserve_inventory(service: OrderService, inventory: FakeInventory) -> None:
    price = service.quote([OrderItem("keyboard", 50.0, 2)])

    assert price == pytest.approx(90.0)
    assert inventory.reservations == []


def test_create_order_fails_when_inventory_is_short(
    service: OrderService, repository: OrderRepository, inventory: FakeInventory
) -> None:
    inventory.available = False

    with pytest.raises(InvalidOrderError):
        service.create_order("customer-3", [OrderItem("keyboard", 50.0, 1)])

    assert repository.count() == 0


def test_create_order_rejects_empty_items(service: OrderService) -> None:
    with pytest.raises(InvalidOrderError):
        service.create_order("customer-4", [])


def test_cancel_created_order(service: OrderService) -> None:
    order = service.create_order("customer-5", [OrderItem("mouse", 20.0, 1)])

    cancelled = service.cancel_order(order.id)

    assert cancelled.status is OrderStatus.CANCELLED


def test_cannot_cancel_shipped_order(service: OrderService) -> None:
    order = service.create_order("customer-6", [OrderItem("mouse", 20.0, 1)])
    order.status = OrderStatus.SHIPPED

    with pytest.raises(InvalidOrderError):
        service.cancel_order(order.id)


def test_cancel_unknown_order_raises(service: OrderService) -> None:
    with pytest.raises(OrderNotFoundError):
        service.cancel_order(999)


def test_list_orders_filters_by_customer(service: OrderService) -> None:
    service.create_order("alice", [OrderItem("mouse", 20.0, 1)])
    service.create_order("bob", [OrderItem("mouse", 20.0, 1)])
    service.create_order("alice", [OrderItem("cable", 10.0, 1)])

    assert len(service.list_orders("alice")) == 2
    assert len(service.list_orders("bob")) == 1

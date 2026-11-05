from __future__ import annotations

from typing import Protocol

from app.discount import DiscountPolicy, best_discount
from app.models import Order, OrderItem, OrderStatus
from app.repository import OrderRepository


class InventoryClient(Protocol):
    """Port for the remote inventory service."""

    def reserve(self, sku: str, quantity: int) -> bool:
        """Reserve stock. Returns False when the SKU cannot be fulfilled."""


class OrderNotFoundError(LookupError):
    pass


class InvalidOrderError(ValueError):
    pass


class OrderService:
    """Application service that coordinates pricing, inventory and storage."""

    def __init__(
        self,
        repository: OrderRepository,
        inventory: InventoryClient,
        policies: list[DiscountPolicy] | None = None,
    ) -> None:
        self.repository = repository
        self.inventory = inventory
        self.policies = policies or []

    def quote(self, items: list[OrderItem]) -> float:
        """Price an order without reserving inventory."""

        subtotal = self._subtotal(items)
        discount = best_discount(self.policies, items)
        return round(max(subtotal - discount, 0.0), 2)

    def _subtotal(self, items: list[OrderItem]) -> float:
        return sum(item.subtotal for item in items)

    def create_order(self, customer_id: str, items: list[OrderItem]) -> Order:
        if not customer_id:
            raise InvalidOrderError("customer_id is required")
        if not items:
            raise InvalidOrderError("an order needs at least one item")

        # Reserve first, persist later. If persistence fails there is no
        # compensation step, which is another deliberate demo flaw.
        for item in items:
            if not self.inventory.reserve(item.sku, item.quantity):
                raise InvalidOrderError(f"insufficient inventory for {item.sku}")

        order = Order(
            id=self.repository.next_id(),
            customer_id=customer_id,
            items=list(items),
            discount=best_discount(self.policies, items),
        )
        self.repository.add(order)
        return order

    def cancel_order(self, order_id: int) -> Order:
        order = self.repository.get(order_id)
        if order is None:
            raise OrderNotFoundError(f"order {order_id} not found")
        if order.status is OrderStatus.SHIPPED:
            raise InvalidOrderError("shipped orders cannot be cancelled")
        order.status = OrderStatus.CANCELLED
        return order

    def list_orders(self, customer_id: str) -> list[Order]:
        return self.repository.list_by_customer(customer_id)

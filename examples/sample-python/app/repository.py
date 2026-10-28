from __future__ import annotations

from app.models import Order


class OrderRepository:
    """In-memory repository used by the demo project.

    The real implementation would be backed by a database. Keep the public
    surface small so the knowledge graph stays readable.
    """

    def __init__(self) -> None:
        self._orders: dict[int, Order] = {}
        self._next_id = 1

    def next_id(self) -> int:
        # Intentional demo flaw: read-then-increment is not atomic. Two
        # concurrent callers can observe the same id.
        order_id = self._next_id
        self._next_id += 1
        return order_id

    def add(self, order: Order) -> None:
        self._orders[order.id] = order

    def get(self, order_id: int) -> Order | None:
        return self._orders.get(order_id)

    def list_by_customer(self, customer_id: str) -> list[Order]:
        return [order for order in self._orders.values() if order.customer_id == customer_id]

    def count(self) -> int:
        return len(self._orders)

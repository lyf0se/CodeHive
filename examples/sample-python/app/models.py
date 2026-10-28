from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum


class OrderStatus(StrEnum):
    CREATED = "created"
    CANCELLED = "cancelled"
    SHIPPED = "shipped"


@dataclass(frozen=True)
class OrderItem:
    """A single line item in an order."""

    sku: str
    unit_price: float
    quantity: int

    def __post_init__(self) -> None:
        if not self.sku:
            raise ValueError("sku must not be empty")
        if self.unit_price < 0:
            raise ValueError("unit_price must be non-negative")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")

    @property
    def subtotal(self) -> float:
        return round(self.unit_price * self.quantity, 2)


@dataclass
class Order:
    """An order aggregate with a computed total."""

    id: int
    customer_id: str
    items: list[OrderItem]
    status: OrderStatus = OrderStatus.CREATED
    discount: float = 0.0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def subtotal(self) -> float:
        return round(sum(item.subtotal for item in self.items), 2)

    @property
    def total(self) -> float:
        return round(max(self.subtotal - self.discount, 0.0), 2)

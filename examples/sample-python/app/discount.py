from __future__ import annotations

from abc import ABC, abstractmethod

from app.models import OrderItem


class DiscountPolicy(ABC):
    """A pluggable discount strategy."""

    @abstractmethod
    def discount_for(self, items: list[OrderItem]) -> float:
        """Return the absolute discount (in currency units) for the given items."""


class PercentageDiscount(DiscountPolicy):
    def __init__(self, rate: float) -> None:
        if not 0.0 <= rate <= 1.0:
            raise ValueError("rate must be between 0 and 1")
        self.rate = rate

    def discount_for(self, items: list[OrderItem]) -> float:
        subtotal = sum(item.subtotal for item in items)
        return round(subtotal * self.rate, 2)


class BulkDiscount(DiscountPolicy):
    """Applies a discount only when the total quantity reaches a threshold."""

    def __init__(self, threshold: int, rate: float) -> None:
        if threshold <= 0:
            raise ValueError("threshold must be positive")
        if not 0.0 <= rate <= 1.0:
            raise ValueError("rate must be between 0 and 1")
        self.threshold = threshold
        self.rate = rate

    def discount_for(self, items: list[OrderItem]) -> float:
        quantity = sum(item.quantity for item in items)
        if quantity < self.threshold:
            return 0.0
        subtotal = sum(item.subtotal for item in items)
        return round(subtotal * self.rate, 2)


def best_discount(policies: list[DiscountPolicy], items: list[OrderItem]) -> float:
    """Return the most favourable discount offered by any policy."""

    if not policies:
        return 0.0
    return max(policy.discount_for(items) for policy in policies)

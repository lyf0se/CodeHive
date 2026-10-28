import pytest

from app.discount import BulkDiscount, PercentageDiscount, best_discount
from app.models import OrderItem


def test_percentage_discount_applies_to_subtotal() -> None:
    items = [OrderItem("keyboard", 80.0, 2), OrderItem("mouse", 20.0, 1)]
    policy = PercentageDiscount(0.1)

    assert policy.discount_for(items) == pytest.approx(18.0)


def test_bulk_discount_requires_threshold() -> None:
    policy = BulkDiscount(threshold=5, rate=0.2)
    small = [OrderItem("cable", 10.0, 2)]

    assert policy.discount_for(small) == 0.0


def test_bulk_discount_uses_total_quantity() -> None:
    policy = BulkDiscount(threshold=5, rate=0.2)
    items = [OrderItem("cable", 10.0, 3), OrderItem("adapter", 15.0, 3)]

    assert policy.discount_for(items) == pytest.approx(15.0)


def test_best_discount_picks_largest() -> None:
    items = [OrderItem("monitor", 200.0, 2)]
    policies = [PercentageDiscount(0.05), BulkDiscount(threshold=2, rate=0.15)]

    assert best_discount(policies, items) == pytest.approx(60.0)


def test_invalid_percentage_rate_is_rejected() -> None:
    with pytest.raises(ValueError):
        PercentageDiscount(1.5)

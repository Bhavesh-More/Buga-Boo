import pytest

from invoicekit.discounts import apply_bp, bulk_discount_bp, coupon_bp, line_discount_cents
from invoicekit.items import LineItem


@pytest.mark.parametrize(("qty", "bp"), [(1, 0), (9, 0), (10, 500), (49, 500), (50, 1000)])
def test_bulk_tiers(qty: int, bp: int) -> None:
    assert bulk_discount_bp(qty) == bp


def test_coupons() -> None:
    assert coupon_bp(None) == 0
    assert coupon_bp(" welcome10 ") == 1000
    with pytest.raises(ValueError, match="unknown coupon"):
        coupon_bp("FREE")


def test_apply_bp_rounds_half_up() -> None:
    assert apply_bp(10, 5000) == 5
    assert apply_bp(1, 5000) == 1


def test_larger_discount_wins_no_stacking() -> None:
    item = LineItem("A", "Widget", 1000, quantity=10)
    assert line_discount_cents(item) == 500
    assert line_discount_cents(item, "WELCOME10") == 1000
    assert line_discount_cents(item, "LOYAL5") == 500

"""Discounts: coupon codes and quantity-based bulk discounts.

Percentages are in basis points (1% = 100 bp) so all arithmetic stays in integers.
"""

from invoicekit.items import LineItem

COUPONS_BP = {"WELCOME10": 1000, "LOYAL5": 500}

# (minimum quantity, discount in bp), highest threshold first.
BULK_TIERS_BP = ((50, 1000), (10, 500))


def bulk_discount_bp(quantity: int) -> int:
    """Discount for buying ``quantity`` of one item: 5% from 10, 10% from 50."""
    for minimum, bp in BULK_TIERS_BP:
        if quantity >= minimum:
            return bp
    return 0


def coupon_bp(code: str | None) -> int:
    if code is None:
        return 0
    try:
        return COUPONS_BP[code.strip().upper()]
    except KeyError:
        raise ValueError(f"unknown coupon: {code!r}") from None


def apply_bp(cents: int, bp: int) -> int:
    """Amount of a ``bp`` discount on ``cents``, rounded half up."""
    return (cents * bp + 5000) // 10000


def line_discount_cents(item: LineItem, coupon: str | None = None) -> int:
    """Bulk and coupon discounts do not stack: the larger one wins."""
    bp = max(bulk_discount_bp(item.quantity), coupon_bp(coupon))
    return apply_bp(item.gross_cents, bp)

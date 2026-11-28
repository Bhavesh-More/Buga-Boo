import pytest

from invoicekit import Invoice, LineItem
from invoicekit.tax import round_half_up, tax_cents


@pytest.mark.parametrize(("num", "den", "expected"), [(5, 10, 1), (4, 10, 0), (15, 10, 2), (0, 7, 0)])
def test_round_half_up(num: int, den: int, expected: int) -> None:
    assert round_half_up(num, den) == expected


@pytest.mark.parametrize(
    ("net", "region", "category", "expected"),
    [(1750, "DE", "standard", 333), (9500, "FR", "reduced", 523), (25, "UK", "standard", 5)],
)
def test_other_half_cent_amounts_round_up(net: int, region: str, category: str, expected: int) -> None:
    assert tax_cents(net, region, category) == expected


def test_multi_line_invoice_rounds_each_line() -> None:
    inv = Invoice("DE", "DE").add(LineItem("A", "Widget", 1250)).add(LineItem("B", "Gadget", 1750))
    assert inv.tax_cents == 238 + 333 + 94

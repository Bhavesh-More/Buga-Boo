import pytest

from invoicekit.items import LineItem


def test_gross_is_unit_times_quantity() -> None:
    assert LineItem("A1", "Widget", 250, quantity=4).gross_cents == 1000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sku": "", "description": "x", "unit_cents": 1},
        {"sku": "A", "description": "x", "unit_cents": -1},
        {"sku": "A", "description": "x", "unit_cents": 1, "quantity": 0},
        {"sku": "A", "description": "x", "unit_cents": 1, "category": "luxury"},
    ],
)
def test_invalid_items_are_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        LineItem(**kwargs)  # type: ignore[arg-type]

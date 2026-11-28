import pytest

from invoicekit.money import allocate, format_cents, to_cents


def test_to_cents_rounds_half_up() -> None:
    assert to_cents("1.005") == 101
    assert to_cents(" 12.34 ") == 1234


def test_to_cents_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="not an amount"):
        to_cents("twelve")


def test_format_cents() -> None:
    assert format_cents(123456) == "€1,234.56"
    assert format_cents(-5, "GBP") == "-£0.05"
    assert format_cents(100, "CHF") == "CHF 1.00"


def test_allocate_sums_exactly_and_is_fair() -> None:
    parts = allocate(1000, 3)
    assert parts == [334, 333, 333]
    assert sum(parts) == 1000
    with pytest.raises(ValueError):
        allocate(10, 0)

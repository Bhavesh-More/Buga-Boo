import pytest

from invoicekit.tax import is_reverse_charge, rate_bp, tax_cents


def test_rates() -> None:
    assert rate_bp("DE", "standard") == 1900
    assert rate_bp("UK", "zero") == 0
    with pytest.raises(ValueError, match="no VAT rate"):
        rate_bp("US", "standard")


def test_tax_exact() -> None:
    assert tax_cents(1000, "DE", "standard") == 190


def test_tax_rounds_half_up() -> None:
    # 12.50 at 19% is 2.375: an exact half cent rounds up.
    assert tax_cents(1250, "DE", "standard") == 238


def test_tax_rounds_down_below_half() -> None:
    assert tax_cents(1249, "DE", "standard") == 237


def test_negative_net_is_rejected() -> None:
    with pytest.raises(ValueError):
        tax_cents(-1, "DE", "standard")


def test_reverse_charge_needs_vat_id_and_cross_border() -> None:
    assert is_reverse_charge("DE", "FR", "FR123")
    assert not is_reverse_charge("DE", "DE", "DE123")
    assert not is_reverse_charge("DE", "FR", None)

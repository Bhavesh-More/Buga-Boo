"""VAT rates and tax calculation.

Rates are in basis points. Tax is computed per line on the discounted amount and rounded
half up to the cent, which is what the supported tax authorities expect on invoices.
"""

RATES_BP: dict[str, dict[str, int]] = {
    "DE": {"standard": 1900, "reduced": 700, "zero": 0},
    "FR": {"standard": 2000, "reduced": 550, "zero": 0},
    "UK": {"standard": 2000, "reduced": 500, "zero": 0},
}


def rate_bp(region: str, category: str) -> int:
    try:
        return RATES_BP[region][category]
    except KeyError:
        raise ValueError(f"no VAT rate for region={region!r} category={category!r}") from None


def round_half_up(numerator: int, denominator: int) -> int:
    """Integer division rounded half up (for non-negative numerators)."""
    return (numerator + denominator // 2) // denominator


def tax_cents(net_cents: int, region: str, category: str) -> int:
    """VAT on one line's net amount."""
    if net_cents < 0:
        raise ValueError("net amount cannot be negative")
    return round_half_up(net_cents * rate_bp(region, category), 10000)


def is_reverse_charge(seller_region: str, buyer_region: str, buyer_vat_id: str | None) -> bool:
    """Cross-border B2B sales with a buyer VAT ID are invoiced without VAT."""
    return bool(buyer_vat_id) and seller_region != buyer_region

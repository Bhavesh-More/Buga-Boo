"""Money helpers. Every amount in invoicekit is an integer number of cents."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY_SYMBOLS = {"EUR": "€", "GBP": "£", "USD": "$"}


def to_cents(amount: str) -> int:
    """Parse a decimal string such as ``"12.34"`` into cents, rounding half up."""
    try:
        value = Decimal(amount.strip())
    except InvalidOperation as exc:
        raise ValueError(f"not an amount: {amount!r}") from exc
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def format_cents(cents: int, currency: str = "EUR") -> str:
    """``1234`` -> ``"€12.34"``; negative amounts keep the sign in front of the symbol."""
    symbol = CURRENCY_SYMBOLS.get(currency, currency + " ")
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{symbol}{whole:,}.{frac:02d}"


def allocate(cents: int, parts: int) -> list[int]:
    """Split ``cents`` into ``parts`` amounts that differ by at most one cent and sum exactly."""
    if parts <= 0:
        raise ValueError("parts must be positive")
    base, remainder = divmod(cents, parts)
    return [base + 1 if i < remainder else base for i in range(parts)]

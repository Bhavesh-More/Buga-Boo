"""Invoice line items."""

from dataclasses import dataclass

CATEGORIES = ("standard", "reduced", "zero")


@dataclass(frozen=True)
class LineItem:
    sku: str
    description: str
    unit_cents: int
    quantity: int = 1
    category: str = "standard"

    def __post_init__(self) -> None:
        if not self.sku:
            raise ValueError("sku is required")
        if self.unit_cents < 0:
            raise ValueError("unit price cannot be negative")
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.category not in CATEGORIES:
            raise ValueError(f"unknown tax category: {self.category!r}")

    @property
    def gross_cents(self) -> int:
        """Unit price times quantity, before any discount or tax."""
        return self.unit_cents * self.quantity

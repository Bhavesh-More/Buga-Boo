"""Invoices: subtotal, discounts, shipping, VAT and total."""

from dataclasses import dataclass, field

from invoicekit.discounts import line_discount_cents
from invoicekit.items import LineItem
from invoicekit.money import format_cents
from invoicekit.tax import is_reverse_charge, tax_cents

SHIPPING_CENTS = 495
FREE_SHIPPING_FROM_CENTS = 10000


@dataclass
class Invoice:
    seller_region: str
    buyer_region: str
    items: list[LineItem] = field(default_factory=list)
    coupon: str | None = None
    buyer_vat_id: str | None = None
    currency: str = "EUR"

    def add(self, item: LineItem) -> "Invoice":
        self.items.append(item)
        return self

    @property
    def subtotal_cents(self) -> int:
        return sum(item.gross_cents for item in self.items)

    @property
    def discount_cents(self) -> int:
        return sum(line_discount_cents(item, self.coupon) for item in self.items)

    @property
    def net_cents(self) -> int:
        return self.subtotal_cents - self.discount_cents

    @property
    def shipping_cents(self) -> int:
        if not self.items or self.net_cents >= FREE_SHIPPING_FROM_CENTS:
            return 0
        return SHIPPING_CENTS

    @property
    def reverse_charge(self) -> bool:
        return is_reverse_charge(self.seller_region, self.buyer_region, self.buyer_vat_id)

    @property
    def tax_cents(self) -> int:
        """VAT per line on the discounted amount; shipping is taxed at the standard rate."""
        if self.reverse_charge:
            return 0
        total = 0
        for item in self.items:
            net = item.gross_cents - line_discount_cents(item, self.coupon)
            total += tax_cents(net, self.buyer_region, item.category)
        return total + tax_cents(self.shipping_cents, self.buyer_region, "standard")

    @property
    def total_cents(self) -> int:
        return self.net_cents + self.shipping_cents + self.tax_cents

    def render_text(self) -> str:
        fmt = lambda c: format_cents(c, self.currency)  # noqa: E731
        lines = [f"{i.quantity} x {i.description} ({i.sku})  {fmt(i.gross_cents)}" for i in self.items]
        lines += [
            f"Subtotal  {fmt(self.subtotal_cents)}",
            f"Discount  {fmt(-self.discount_cents)}",
            f"Shipping  {fmt(self.shipping_cents)}",
            "VAT       reverse charge" if self.reverse_charge else f"VAT       {fmt(self.tax_cents)}",
            f"Total     {fmt(self.total_cents)}",
        ]
        return "\n".join(lines)

from invoicekit import Invoice, LineItem


def test_empty_invoice_costs_nothing() -> None:
    inv = Invoice("DE", "DE")
    assert inv.shipping_cents == 0
    assert inv.total_cents == 0


def test_total_with_half_cent_tax() -> None:
    inv = Invoice("DE", "DE").add(LineItem("A", "Widget", 1250))
    # net 12.50 + shipping 4.95 + VAT 2.38 (half up) + VAT on shipping 0.94
    assert inv.total_cents == 2077


def test_shipping_charged_below_threshold() -> None:
    inv = Invoice("DE", "DE").add(LineItem("A", "Widget", 9999))
    assert inv.shipping_cents == 495
    assert inv.total_cents == 9999 + 495 + 1900 + 94


def test_free_shipping_at_threshold() -> None:
    inv = Invoice("DE", "DE").add(LineItem("A", "Widget", 10000))
    assert inv.shipping_cents == 0
    assert inv.total_cents == 11900


def test_bulk_discount_reduced_rate() -> None:
    inv = Invoice("DE", "DE").add(LineItem("B", "Book", 1000, quantity=10, category="reduced"))
    assert inv.discount_cents == 500
    assert inv.total_cents == 9500 + 495 + 665 + 94


def test_reverse_charge_has_no_vat() -> None:
    inv = Invoice("DE", "FR", buyer_vat_id="FR123").add(LineItem("A", "Widget", 20000))
    assert inv.tax_cents == 0
    assert inv.total_cents == 20000
    assert "reverse charge" in inv.render_text()


def test_render_text_lists_items_and_total() -> None:
    text = Invoice("UK", "UK", currency="GBP").add(LineItem("A", "Widget", 500, 2)).render_text()
    assert "2 x Widget (A)  £10.00" in text
    assert text.splitlines()[-1].startswith("Total")

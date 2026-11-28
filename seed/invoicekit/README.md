# invoicekit

Small invoicing library: line items, discounts, VAT and totals, all in integer cents.
It is the demo repository for Bugaboo: bootstrap pushes this directory to the local Gitea
as `main`, and each scenario patch as a `scenario/<id>` branch with an open pull request.

```bash
python -m pytest -q
```

## Layout

| Module | What |
| --- | --- |
| `invoicekit/money.py` | parse and format amounts, split an amount fairly |
| `invoicekit/items.py` | `LineItem` with validation |
| `invoicekit/discounts.py` | coupons and quantity-based bulk discounts |
| `invoicekit/tax.py` | VAT rates per region and category, rounding, reverse charge |
| `invoicekit/invoice.py` | `Invoice`: subtotal, discounts, shipping, tax, total, text rendering |

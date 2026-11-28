from invoicekit.money import to_cents


def test_to_cents_rounds_half_up() -> None:
    assert to_cents("1.005") == 101
    assert to_cents("12.34") == 1234

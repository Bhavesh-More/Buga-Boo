"""Caution levels. Higher means more cautious; combining two levels always takes the maximum."""

from __future__ import annotations

from enum import IntEnum


class Caution(IntEnum):
    """Higher = more cautious. Merges always take max(); nothing may lower a value."""

    PROCEED = 0
    PROCEED_HIGH_RISK = 1
    NEEDS_APPROVAL = 2
    REFUSE = 3


def raise_caution(current: Caution, proposed: Caution) -> Caution:
    """The only way to combine cautions: max. Never returns less than ``current``."""
    return max(current, proposed)

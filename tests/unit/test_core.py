"""Feature 0.4: caution levels and the outcome re-export."""

from __future__ import annotations

import itertools

from bugaboo.core import outcomes
from bugaboo.core.caution import Caution, raise_caution
from bugaboo.pipeline import state


def test_caution_order() -> None:
    assert [int(c) for c in Caution] == [0, 1, 2, 3]
    assert Caution.PROCEED < Caution.PROCEED_HIGH_RISK < Caution.NEEDS_APPROVAL < Caution.REFUSE


def test_raise_caution_never_lowers() -> None:
    for a, b in itertools.product(Caution, repeat=2):
        assert raise_caution(a, b) == max(a, b)
        assert raise_caution(a, b) >= a


def test_outcomes_are_the_pipeline_enums() -> None:
    assert outcomes.Outcome is state.Outcome
    assert outcomes.RefusalCode is state.RefusalCode
    assert outcomes.REFUSAL_ACTION is state.REFUSAL_ACTION
    for code in outcomes.RefusalCode:
        assert code in outcomes.REFUSAL_ACTION

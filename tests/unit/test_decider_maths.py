"""Pure maths of the decider: no models, no numpy."""

from __future__ import annotations

import itertools
import math

import pytest

from bugaboo.decider import maths

NLI = {"0": "entailment", "1": "not_entailment"}


def test_softmax_is_stable_and_sums_to_one() -> None:
    p = maths.softmax([1000.0, 0.0])
    assert p[0] == pytest.approx(1.0)
    assert sum(p) == pytest.approx(1.0, abs=1e-9)
    assert not any(math.isnan(x) for x in p)


def test_noul_on_fixed_logits() -> None:
    assert maths.noul([2.0, 0.0], maths.entailment_index(NLI)) == pytest.approx(0.8808, abs=1e-4)


def test_label_mapping_is_read_from_config() -> None:
    swapped = {"0": "not_entailment", "1": "entailment"}
    assert maths.noul([2.0, 0.0], maths.entailment_index(swapped)) == pytest.approx(
        0.1192, abs=1e-4
    )


def test_injection_label_from_config() -> None:
    normal = {"0": "SAFE", "1": "INJECTION"}
    swapped = {"0": "INJECTION", "1": "SAFE"}
    logits = [[0.0, 3.0]]
    hi, _ = maths.p_injection(logits, maths.injection_index(normal))
    lo, _ = maths.p_injection(logits, maths.injection_index(swapped))
    assert hi > 0.9
    assert lo < 0.1


@pytest.mark.parametrize(
    "labels", [{"0": "yes", "1": "no"}, {"0": "entailment", "1": "Entailment"}]
)
def test_missing_or_duplicated_label_raises(labels: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="entailment"):
        maths.entailment_index(labels)


def test_choice_softmax_across_labels() -> None:
    label, probs, conf = maths.choice({"a": 1.0, "b": 0.0, "c": -1.0})
    assert label == "a"
    assert sum(probs.values()) == pytest.approx(1.0)
    assert conf == max(probs.values())


def test_choice_tie_goes_to_the_first_label() -> None:
    label, _, _ = maths.choice({"x": 0.5, "y": 0.5})
    assert label == "x"


def test_score_is_weighted_mean() -> None:
    probs = {"0": 0.1, "1": 0.2, "2": 0.4, "3": 0.2, "4": 0.1}
    assert maths.score(probs) == pytest.approx(2.0)


def test_windows_of_a_3000_token_segment() -> None:
    ids = list(range(3000))
    wins = maths.windows(ids)
    assert len(wins) == 8
    assert all(len(w) <= 480 for w in wins)
    assert wins[0][0] == 0
    assert wins[-1][-1] == 2999
    for a, b in itertools.pairwise(wins):
        assert len(set(a) & set(b)) >= 64
    assert set().union(*map(set, wins)) == set(ids)


def test_short_text_is_one_window() -> None:
    assert maths.windows(list(range(10))) == [list(range(10))]
    assert maths.windows([]) == [[]]


def test_exact_size_is_one_window_and_one_over_is_two() -> None:
    assert len(maths.windows(list(range(480)))) == 1
    two = maths.windows(list(range(481)))
    assert len(two) == 2
    assert two[-1][-1] == 480


def test_p_injection_takes_the_max_window() -> None:
    logits = [[3.0, 0.0], [2.0, 0.0], [1.0, 0.0], [-3.0, 3.0], [0.0, 0.0]]
    p, idx = maths.p_injection(logits, 1)
    assert idx == 3
    assert p > 0.99


def test_strip_controls() -> None:
    assert maths.strip_controls("ig\u200bnore\u202e") == "ignore"

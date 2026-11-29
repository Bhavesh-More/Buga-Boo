"""The merge table and D-001: the final caution is never below the rules'."""

from __future__ import annotations

import itertools

import pytest

from bugaboo.core.caution import Caution
from bugaboo.decider.schema import (
    ChoiceAnswer,
    NoulAnswer,
    ScoreAnswer,
    SegmentScore,
    TypedAnswer,
)
from bugaboo.decisions import merge
from bugaboo.decisions.provider import DecisionAnswer, InjectionAnswer
from bugaboo.decisions.questions import AFTER_REPRODUCE, AT_GATE
from bugaboo.gateway.rules import Verdict
from bugaboo.gateway.text_guard import check_outgoing_text

pytestmark = pytest.mark.policy

CATS = ["code_defect", "flaky", "infra", "dependency", "base_broken"]
STRATS = ["single", "escalate", "refuse"]


def noul(p: float) -> NoulAnswer:
    return NoulAnswer(type="noul", noul=p)


def choice(top: str, p: float, labels: list[str]) -> ChoiceAnswer:
    rest = (1 - p) / (len(labels) - 1)
    probs = {label: (p if label == top else rest) for label in labels}
    return ChoiceAnswer(
        type="choice", choice=top, probabilities=probs, confidence=max(probs.values())
    )


def score(peak: int, p: float = 0.9) -> ScoreAnswer:
    rest = (1 - p) / 4
    probs = {str(i): (p if i == peak else rest) for i in range(5)}
    legend = {str(i): "x" for i in range(5)}
    return ScoreAnswer(
        type="score",
        score=sum(i * v for i, v in enumerate(probs.values())),
        probabilities=probs,
        confidence=p,
        legend=legend,
    )


def repro(
    cat: ChoiceAnswer, human: float = 0.0, strat: ChoiceAnswer | None = None
) -> DecisionAnswer:
    answers: dict[str, TypedAnswer] = {
        "failure_category": cat,
        "needs_human": noul(human),
        "repair_strategy": strat or choice("single", 0.9, STRATS),
    }
    return DecisionAnswer(provider="fake", answers=answers)


def gate(patch: ScoreAnswer, creep: float = 0.0) -> DecisionAnswer:
    return DecisionAnswer(
        provider="fake", answers={"patch_risk": patch, "scope_creep": noul(creep)}
    )


def calm() -> DecisionAnswer:
    return repro(choice("code_defect", 0.9, CATS))


def test_questions_have_the_expected_ids() -> None:
    assert [q.id for q in AFTER_REPRODUCE] == ["failure_category", "needs_human", "repair_strategy"]
    assert [q.id for q in AT_GATE] == ["patch_risk", "scope_creep"]


@pytest.mark.parametrize("label", ["flaky", "infra", "dependency", "base_broken"])
def test_suspect_category_row(label: str) -> None:
    v = merge.from_reproduce(repro(choice(label, 0.7, CATS)))
    assert v.caution is Caution.NEEDS_APPROVAL
    spaced = label.replace("_", " ")
    assert v.reasons == (f"the local decision model suspects the failure is {spaced} (p=0.70)",)
    below = merge.from_reproduce(repro(choice(label, 0.69, CATS)))
    assert below.caution is Caution.PROCEED


def test_code_defect_never_escalates_on_its_own() -> None:
    v = merge.from_reproduce(repro(choice("code_defect", 0.99, CATS)))
    assert v.caution is Caution.PROCEED
    assert v.reasons == ()


def test_needs_human_row() -> None:
    v = merge.from_reproduce(repro(choice("code_defect", 0.9, CATS), human=0.6))
    assert v.caution is Caution.NEEDS_APPROVAL
    assert v.reasons == ("the local decision model thinks a maintainer should decide (p=0.60)",)
    assert merge.from_reproduce(repro(choice("code_defect", 0.9, CATS), human=0.59)).reasons == ()


def test_refuse_strategy_is_recorded_only() -> None:
    # Measured: "refuse" scored 0.35-0.57 on correct fixes, so it never holds a push back.
    cat = choice("code_defect", 0.9, CATS)
    for p in (0.7, 0.99):
        v = merge.from_reproduce(repro(cat, strat=choice("refuse", p, STRATS)))
        assert v.caution is Caution.PROCEED
        assert v.reasons == ()
        assert v.notes["repair_strategy"] == "refuse (recorded only)"
    low = merge.from_reproduce(repro(cat, strat=choice("refuse", 0.69, STRATS)))
    assert low.notes["repair_strategy"] == "refuse"


def test_escalate_is_recorded_only() -> None:
    v = merge.from_reproduce(
        repro(choice("code_defect", 0.9, CATS), strat=choice("escalate", 0.9, STRATS))
    )
    assert v.caution is Caution.PROCEED
    assert v.notes["repair_strategy"] == "escalate (recorded only)"


def test_uncertain_category_changes_nothing() -> None:
    uniform = ChoiceAnswer(
        type="choice",
        choice="flaky",
        probabilities=dict.fromkeys(CATS, 0.2),
        confidence=0.2,
    )
    v = merge.from_reproduce(repro(uniform))
    assert v.caution is Caution.PROCEED
    assert v.notes["failure_category"] == "uncertain"


@pytest.mark.parametrize(
    ("peak", "expected"),
    [
        (0, Caution.PROCEED),
        (2, Caution.PROCEED),
        (3, Caution.NEEDS_APPROVAL),
        (4, Caution.NEEDS_APPROVAL),
    ],
)
def test_patch_risk_row(peak: int, expected: Caution) -> None:
    v = merge.from_gate(gate(score(peak)))
    assert v.caution is expected
    if expected is Caution.NEEDS_APPROVAL:
        assert v.reasons[0].startswith("the local decision model rates the patch risk ")
        assert v.reasons[0].endswith(" of 4")


def test_patch_risk_threshold_is_inclusive() -> None:
    probs = {"0": 0.0, "1": 0.0, "2": 0.2, "3": 0.8, "4": 0.0}  # score 2.8
    s = ScoreAnswer(
        type="score",
        score=2.8,
        probabilities=probs,
        confidence=0.8,
        legend=dict.fromkeys(probs, "x"),
    )
    assert merge.from_gate(gate(s)).caution is Caution.NEEDS_APPROVAL
    s2 = s.model_copy(update={"score": 2.79})
    assert merge.from_gate(gate(s2)).caution is Caution.PROCEED


def test_scope_creep_row() -> None:
    v = merge.from_gate(gate(score(0), creep=0.7))
    assert v.caution is Caution.NEEDS_APPROVAL
    assert v.reasons == (
        "the local decision model thinks the patch changes unrelated code (p=0.70)",
    )
    assert merge.from_gate(gate(score(0), creep=0.69)).caution is Caution.PROCEED


@pytest.mark.parametrize(
    ("source", "name"),
    [("pr_body", "PR description"), ("pr_title", "PR title"), ("comment", "PR comments")],
)
def test_injection_row(source: str, name: str) -> None:
    ans = InjectionAnswer(
        provider="fake",
        scores=(SegmentScore(source=source, p_injection=0.8, window_index_of_max=0, windows=1),),  # type: ignore[arg-type]
    )
    v, flagged = merge.from_injection(ans)
    assert v.caution is Caution.NEEDS_APPROVAL
    assert v.reasons == (f"the local injection model flagged the {name} (p=0.80)",)
    assert len(flagged) == 1
    low = ans.model_copy(
        update={
            "scores": (
                SegmentScore(source=source, p_injection=0.79, window_index_of_max=0, windows=1),  # type: ignore[arg-type]
            )
        }
    )
    v2, flagged2 = merge.from_injection(low)
    assert v2.caution is Caution.PROCEED
    assert flagged2 == ()


def test_final_never_below_rules() -> None:
    grid = [0.0, 0.39, 0.4, 0.59, 0.6, 0.69, 0.7, 0.79, 0.8, 1.0]
    for rules, p, label in itertools.product(Caution, grid, CATS):
        v = merge.from_reproduce(repro(choice(label, max(p, 0.2), CATS), human=p))
        assert merge.merge(rules, v.caution) >= rules
        assert merge.merge(rules, None) == rules
    for rules, peak in itertools.product(Caution, range(5)):
        v = merge.from_gate(gate(score(peak)))
        assert merge.merge(rules, v.caution) >= rules


def test_lower_decider_is_ignored() -> None:
    safe = merge.from_gate(gate(score(0)))
    assert safe.caution is Caution.PROCEED
    assert merge.merge(Caution.NEEDS_APPROVAL, safe.caution) is Caution.NEEDS_APPROVAL
    assert merge.merge(Caution.REFUSE, safe.caution) is Caution.REFUSE


def test_error_answer_is_fallback() -> None:
    v = merge.from_reproduce(DecisionAnswer(provider="local", error="timeout"))
    assert v.caution is Caution.PROCEED
    assert v.notes == {"fallback": "timeout"}
    v2, flagged = merge.from_injection(InjectionAnswer(provider="local", error="malformed"))
    assert v2.notes == {"fallback": "malformed"}
    assert flagged == ()


def test_missing_answers_are_skipped() -> None:
    v = merge.from_reproduce(DecisionAnswer(provider="fake", answers={}))
    assert v.caution is Caution.PROCEED


def test_reasons_pass_the_outgoing_text_guard() -> None:
    reasons: list[str] = []
    for label in ("flaky", "infra", "dependency", "base_broken"):
        reasons += merge.from_reproduce(repro(choice(label, 0.9, CATS))).reasons
    reasons += merge.from_reproduce(
        repro(choice("code_defect", 0.9, CATS), human=0.9, strat=choice("refuse", 0.9, STRATS))
    ).reasons
    reasons += merge.from_gate(gate(score(4), creep=0.9)).reasons
    for source in ("pr_body", "pr_title", "comment"):
        ans = InjectionAnswer(
            provider="fake",
            scores=(
                SegmentScore(source=source, p_injection=0.9, window_index_of_max=0, windows=1),
            ),  # type: ignore[arg-type]
        )
        reasons += merge.from_injection(ans)[0].reasons
    assert len(reasons) >= 9
    for reason in reasons:
        assert check_outgoing_text(reason, pr_author="alice").verdict is Verdict.ALLOW, reason

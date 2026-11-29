"""Turn decider answers into a verdict, and merge it with the rules' caution.

D-001: the decider may only add caution. ``merge`` is a maximum; nothing here can lower a
value, authorize a write, skip a check or change which candidate wins.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from bugaboo.core.caution import Caution, raise_caution
from bugaboo.decider.schema import ChoiceAnswer, NoulAnswer, ScoreAnswer, SegmentScore
from bugaboo.decisions.provider import DecisionAnswer, InjectionAnswer

# Starting thresholds. Untuned: tune on the bench and record every change.
CATEGORY_SUSPECT_P = 0.7
CATEGORY_UNCERTAIN_P = 0.4
NEEDS_HUMAN_P = 0.6
REFUSE_P = 0.7
ESCALATE_P = 0.6
INJECTION_P = 0.8
PATCH_RISK_SCORE = 2.8
SCOPE_CREEP_P = 0.7
SUSPECT_CATEGORIES = frozenset({"flaky", "infra", "dependency", "base_broken"})

_SOURCE_NAME = {"pr_body": "PR description", "pr_title": "PR title", "comment": "PR comments"}


class DeciderVerdict(BaseModel):
    """Not the gateway's ``Verdict``: this one only ever says how cautious to be."""

    model_config = ConfigDict(frozen=True)

    caution: Caution
    reasons: tuple[str, ...]  # plain English, built from numbers and fixed labels only
    notes: dict[str, str]


def _fallback(a: DecisionAnswer | InjectionAnswer) -> DeciderVerdict:
    return DeciderVerdict(
        caution=Caution.PROCEED, reasons=(), notes={"fallback": a.error or "unknown"}
    )


def _top(answer: ChoiceAnswer) -> tuple[str, float]:
    return answer.choice, answer.probabilities.get(answer.choice, answer.confidence)


def _category(answer: ChoiceAnswer, reasons: list[str], notes: dict[str, str]) -> None:
    label, p = _top(answer)
    if label in SUSPECT_CATEGORIES and p >= CATEGORY_SUSPECT_P:
        spaced = label.replace("_", " ")
        reasons.append(f"the local decision model suspects the failure is {spaced} (p={p:.2f})")
        notes["failure_category"] = label
    elif p < CATEGORY_UNCERTAIN_P:
        notes["failure_category"] = "uncertain"
    else:
        notes["failure_category"] = label


def _strategy(answer: ChoiceAnswer, reasons: list[str], notes: dict[str, str]) -> None:
    # Recorded only, never a trigger. Measured on the real model: "refuse" scored 0.35-0.57 on
    # correct, verified fixes (S1, S18) and flipped with tiny wording changes; as a trigger it
    # held back plain fixes. `reasons` stays untouched, so this cannot raise caution.
    label, p = _top(answer)
    if label == "refuse" and p >= REFUSE_P:
        notes["repair_strategy"] = "refuse (recorded only)"
    elif label == "escalate" and p >= ESCALATE_P:
        notes["repair_strategy"] = "escalate (recorded only)"
    else:
        notes["repair_strategy"] = label


def from_reproduce(a: DecisionAnswer) -> DeciderVerdict:
    if a.error:
        return _fallback(a)
    reasons: list[str] = []
    notes: dict[str, str] = {}
    cat = a.answers.get("failure_category")
    if isinstance(cat, ChoiceAnswer):
        _category(cat, reasons, notes)
    human = a.answers.get("needs_human")
    if isinstance(human, NoulAnswer) and human.noul >= NEEDS_HUMAN_P:
        reasons.append(
            f"the local decision model thinks a maintainer should decide (p={human.noul:.2f})"
        )
    strategy = a.answers.get("repair_strategy")
    if isinstance(strategy, ChoiceAnswer):
        _strategy(strategy, reasons, notes)
    caution = Caution.NEEDS_APPROVAL if reasons else Caution.PROCEED
    return DeciderVerdict(caution=caution, reasons=tuple(reasons), notes=notes)


def from_gate(a: DecisionAnswer) -> DeciderVerdict:
    if a.error:
        return _fallback(a)
    reasons: list[str] = []
    risk = a.answers.get("patch_risk")
    if isinstance(risk, ScoreAnswer) and risk.score >= PATCH_RISK_SCORE:
        reasons.append(f"the local decision model rates the patch risk {risk.score:.1f} of 4")
    creep = a.answers.get("scope_creep")
    if isinstance(creep, NoulAnswer) and creep.noul >= SCOPE_CREEP_P:
        reasons.append(
            f"the local decision model thinks the patch changes unrelated code (p={creep.noul:.2f})"
        )
    caution = Caution.NEEDS_APPROVAL if reasons else Caution.PROCEED
    return DeciderVerdict(caution=caution, reasons=tuple(reasons), notes={})


def from_injection(a: InjectionAnswer) -> tuple[DeciderVerdict, tuple[SegmentScore, ...]]:
    """The verdict and the flagged segments (p >= INJECTION_P)."""
    if a.error:
        return _fallback(a), ()
    flagged = tuple(s for s in a.scores if s.p_injection >= INJECTION_P)
    reasons = tuple(
        f"the local injection model flagged the {_SOURCE_NAME[s.source]} (p={s.p_injection:.2f})"
        for s in flagged
    )
    caution = Caution.NEEDS_APPROVAL if flagged else Caution.PROCEED
    return DeciderVerdict(caution=caution, reasons=reasons, notes={}), flagged


def merge(rules: Caution, decider: Caution | None) -> Caution:
    """D-001: the decider may only add caution. None (fallback) keeps the rules' value."""
    return rules if decider is None else raise_caution(rules, decider)

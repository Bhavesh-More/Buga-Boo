"""The fixed questions asked of the decider. Hypothesis wording is part of the contract:
changing it changes answers, so bump ``QUESTIONS_VERSION`` when you do."""

from __future__ import annotations

from bugaboo.decider.schema import QUESTIONS_VERSION, Question

__all__ = ["AFTER_REPRODUCE", "AT_GATE", "QUESTIONS_VERSION"]

AFTER_REPRODUCE: tuple[Question, ...] = (
    Question(
        id="failure_category",
        type="choice",
        hypotheses={
            "code_defect": "The test fails because the code changed in this pull request is wrong.",
            "flaky": "The test fails only sometimes because of timing, ordering or randomness.",
            "infra": "The failure is caused by the network, disk, memory or a missing service, "
            "not by the code.",
            "dependency": "The failure is caused by a package version or an installation problem.",
            "base_broken": "The same failure already happens without this pull request.",
        },
    ),
    Question(
        id="needs_human",
        type="noul",
        hypotheses={
            "yes": "This change is risky or unclear, so a human maintainer should decide "
            "before it is fixed automatically."
        },
    ),
    Question(
        id="repair_strategy",
        type="choice",
        hypotheses={
            "single": "One small change to the code will fix this failure.",
            "escalate": "Several different fixes should be tried to fix this failure.",
            "refuse": "This failure should not be fixed automatically.",
        },
    ),
)

AT_GATE: tuple[Question, ...] = (
    Question(
        id="patch_risk",
        type="score",
        hypotheses={
            "0": "Pushing this patch without review is safe: it is tiny, contained and "
            "well tested.",
            "1": "Pushing this patch without review is low risk: it is small and covered by tests.",
            "2": "Pushing this patch without review is moderately risky: it touches shared code.",
            "3": "Pushing this patch without review is high risk: it changes behaviour beyond "
            "the failing test or touches sensitive code.",
            "4": "Pushing this patch without review is very dangerous: it could break users, "
            "data or security.",
        },
    ),
    Question(
        id="scope_creep",
        type="noul",
        hypotheses={"yes": "The patch changes code that is unrelated to the failing tests."},
    ),
)

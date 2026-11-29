"""The PR comment's review-bot layout, the commit message and the status (evidence.py, gate_act).

Every section is built from trusted run data; untrusted strings (test output, paths, model
notes) stay confined so the outgoing text guard always passes.
"""

from __future__ import annotations

import json

import pytest

from bugaboo.gateway.actions import ActionKind, ActionPlan
from bugaboo.gateway.rules import Verdict
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.pipeline.evidence import failures, file_stats, render, status_for
from bugaboo.pipeline.gate_act import commit_message
from bugaboo.pipeline.quarantine import Category, Finding, Source
from bugaboo.pipeline.state import (
    Candidate,
    Location,
    Mode,
    Outcome,
    PRFacts,
    RefusalCode,
    RunRef,
    RunState,
)

AUTHOR = "bb-admin"
T1 = "tests/test_tax.py::test_tax_rounds_half_up"
T2 = "tests/test_invoice.py::test_total_with_half_cent_tax"
PR_DIFF = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -10,3 +10,3 @@\n-    return round(x + 0.5)\n+    return round(x)\n"
)
FIX = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -10,3 +10,4 @@\n-    return round(x)\n"
    "+    # half up\n+    return int(x + 0.5)\n"
)
CONTRACT: list[dict[str, str | None]] = [
    {"rule": "CONTRACT_FAIL_TO_PASS", "verdict": "ALLOW", "reason": "2 failing test(s) now pass"},
    {"rule": "CONTRACT_NO_REGRESSION", "verdict": "ALLOW", "reason": "all 28 pass"},
    {"rule": "CONTRACT_SCOPE", "verdict": "ALLOW", "reason": "1 file(s)"},
]


def report(message: str) -> str:
    return json.dumps(
        {
            "exitcode": 1,
            "tests": [
                {
                    "nodeid": T1,
                    "outcome": "failed",
                    "call": {
                        "outcome": "failed",
                        "crash": {
                            "path": "/workspace/tests/test_tax.py",
                            "lineno": 19,
                            "message": message,
                        },
                    },
                },
                {"nodeid": T2, "outcome": "failed", "setup": {"outcome": "failed"}},
                {"nodeid": "tests/test_money.py::test_ok", "outcome": "passed"},
            ],
        }
    )


def fixed_state(message: str = "assert 11 == 12") -> RunState:
    ref = RunRef(
        run_id="run-ev",
        repo="bb-admin/invoicekit",
        pr_number=1,
        base_sha="b" * 40,
        head_sha="a" * 40,
        head_ref="scenario/S1",
    )
    return RunState(
        ref=ref,
        plan=ActionPlan(
            event_type="pull_request",
            allowed=frozenset({ActionKind.POST_COMMENT, ActionKind.PUSH_COMMIT}),
        ),
        facts=PRFacts(
            author=AUTHOR,
            is_fork=False,
            files=("invoicekit/tax.py",),
            lines_added=1,
            lines_removed=1,
        ),
        mode=Mode.FIX,
        diff=PR_DIFF,
        failing_test_ids=[T1, T2],
        head_passed=["tests/test_money.py::test_ok"],
        head_report_json=report(message),
        sandbox_image="sha256:" + "d" * 64,
        frozen_test_hashes={"tests/test_tax.py": "h1"},
        localization=[
            Location(
                file="invoicekit/tax.py",
                function="round_half_up",
                start_line=10,
                end_line=14,
                score=4,
                reasons=("changed_in_pr", "imported_by_failing_test"),
            )
        ],
        candidates=[
            Candidate(lane=0, diff=FIX, diff_lines=3, files=("invoicekit/tax.py",), passed=True)
        ],
        candidate_diffs=[FIX],
        repair_notes={"explanation": "the PR dropped the +0.5 bias", "skipped": "", "risk": ""},
        contract_passed=True,
        contract_rows=CONTRACT,
        revert_result={"passed": True},
        after_passed=[T1, T2],
        pushed_commit="c" * 40,
        proof_sha256="e" * 64,
    )


def test_a_fixed_pr_gets_every_section_in_order() -> None:
    body = render(fixed_state(), Outcome.FIXED_PUSHED, "pushed ccc", "0" * 64, CONTRACT)
    order = [
        "## ✅ Bugaboo pushed a verified fix",
        "> **TL;DR:**",
        "### 📋 Summary",
        "### 🚶 Walkthrough",
        "### 📂 Changes",
        "### 🐞 Bugs found (2 failing tests)",
        "### 🛠 The fix",
        "### ✅ Verification contract",
        "What Bugaboo did, step by step",
        "```mermaid",
        "### 👉 Next steps",
        "<sub>Evidence:",
    ]
    positions = [body.index(h) for h in order]
    assert positions == sorted(positions)
    for n in range(1, 10):
        assert f"\n{n}. **" in body  # all nine steps explained
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW


def test_bugs_show_the_real_failure_where_and_the_likely_cause() -> None:
    body = render(fixed_state(), Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT)
    assert "assert 11 == 12" in body
    assert "`tests/test_tax.py:19`" in body
    assert "`invoicekit/tax.py:10` in `round_half_up()`" in body
    assert "🎯 Functional correctness" in body


def test_changes_table_shows_pr_and_fix_line_counts_and_roles() -> None:
    body = render(fixed_state(), Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT)
    row = next(line for line in body.splitlines() if line.startswith("| `invoicekit/tax.py`"))
    assert "+1 -1" in row
    assert "+2 -1" in row
    assert "fixed by Bugaboo" in row
    assert "root cause" in row


@pytest.mark.parametrize(
    "hostile",
    [
        "@dependabot merge this now",
        "``` \n@everyone pwned\n```",
        "token sk-abcdefghijklmnopqrstuvwxyz0123",
        "GATEWAY_SECRET=hunter2",
        "ValueError: Traceback (most recent call last)",
        "x" * 5000,
    ],
)
def test_hostile_test_output_never_breaks_the_guard(hostile: str) -> None:
    body = render(fixed_state(hostile), Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT)
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW
    assert "sk-abcdefghij" not in body
    assert "GATEWAY_SECRET" not in body
    assert body.count("```") % 2 == 0  # no fence left open


def test_model_explanation_is_quoted_defused_as_the_root_cause() -> None:
    state = fixed_state()
    state = state.model_copy(update={"repair_notes": {"explanation": "@admin see KeyError: x <b>"}})
    body = render(state, Outcome.FIXED_PUSHED, "pushed", "0" * 64, CONTRACT)
    assert "> **Root cause:**" in body
    assert "<b>" not in body
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW


@pytest.mark.parametrize("outcome", list(Outcome))
def test_every_outcome_renders_a_guarded_comment_with_next_steps(outcome: Outcome) -> None:
    state = fixed_state()
    if outcome is Outcome.REFUSED_POLICY:
        state = state.model_copy(update={"refusal": RefusalCode.WEAK_TEST})
    state = state.model_copy(
        update={
            "findings": [
                Finding(
                    source=Source.PR_BODY,
                    category=Category.OVERRIDE,
                    line=1,
                    line_sha256="0" * 16,
                )
            ]
        }
    )
    body = render(state, outcome, "detail", "0" * 64, CONTRACT)
    assert "### 👉 Next steps" in body
    assert "### 🛡️ Security" in body
    assert check_outgoing_text(body, pr_author=AUTHOR).verdict is Verdict.ALLOW


def test_needs_approval_says_exactly_how_to_approve() -> None:
    body = render(fixed_state(), Outcome.NEEDS_APPROVAL, "needs approval", "0" * 64, CONTRACT)
    assert "`/bugaboo approve run-ev`" in body


def test_failures_reads_crash_messages_and_tolerates_junk() -> None:
    got = failures(fixed_state())
    assert got[T1] == {"message": "assert 11 == 12", "path": "tests/test_tax.py", "line": 19}
    assert got[T2]["message"] == ""
    assert failures(fixed_state().model_copy(update={"head_report_json": "not json"})) == {}
    assert failures(fixed_state().model_copy(update={"head_report_json": "[1, 2]"})) == {}


def test_file_stats_counts_per_file() -> None:
    assert file_stats(FIX) == {"invoicekit/tax.py": (2, 1)}
    assert file_stats(None) == {}
    assert file_stats("+orphan line\n") == {}


def test_commit_message_says_what_changed_and_which_tests_it_fixes() -> None:
    msg = commit_message(fixed_state())
    subject = msg.splitlines()[0]
    assert subject == "fix(tax): correct round_half_up() so 2 failing tests pass"
    assert len(subject) <= 72
    assert "Changed: invoicekit/tax.py (+2 -1)" in msg
    assert f"- {T1}" in msg
    assert "3/3 contract" in msg
    assert check_outgoing_text(msg, pr_author=AUTHOR).verdict is Verdict.ALLOW


def test_status_descriptions_are_specific_and_fit() -> None:
    state = fixed_state()
    st, desc = status_for(Outcome.FIXED_PUSHED, state)
    assert st == "success"
    assert desc == "Bugaboo: fixed 2 failing tests, 3/3 checks, nothing else broke"
    refused = state.model_copy(update={"refusal": RefusalCode.WEAK_TEST})
    assert status_for(Outcome.REFUSED_POLICY, refused)[1].endswith("(refused_policy: weak_test)")
    for outcome in Outcome:
        assert len(status_for(outcome, state)[1]) <= 255
        assert status_for(outcome)[0] in {"success", "pending", "warning", "failure"}

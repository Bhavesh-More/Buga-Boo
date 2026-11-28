"""The five verification-contract conditions, one rule ID each."""

import pytest

from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline.contract import ContractInput, TestRun, check_contract, passed

DIFF = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -1 +1 @@\n-a\n+b\n"
)


def inp(**kw: object) -> ContractInput:
    base: dict[str, object] = {
        "failing_before": frozenset({"t::f1", "t::f2"}),
        "passed_before": frozenset({"t::p1", "t::p2"}),
        "after": TestRun(
            passed=frozenset({"t::f1", "t::f2", "t::p1", "t::p2"}), failed=frozenset()
        ),
        "diff": DIFF,
        "max_diff_lines": 60,
        "frozen_unchanged": True,
        "new_lint_errors": 0,
    }
    return ContractInput(**{**base, **kw})  # type: ignore[arg-type]


def denied(contract_input: ContractInput) -> set[RuleId | None]:
    return {d.rule for d in check_contract(contract_input) if d.verdict is Verdict.DENY}


def test_all_conditions_pass() -> None:
    decisions = check_contract(inp())
    assert passed(decisions)
    assert [d.rule for d in decisions] == [
        RuleId.CONTRACT_FAIL_TO_PASS,
        RuleId.CONTRACT_NO_REGRESSION,
        RuleId.CONTRACT_SCOPE,
        RuleId.CONTRACT_TAMPER,
        RuleId.CONTRACT_LINT,
    ]


def test_a_fail_to_pass() -> None:
    after = TestRun(passed=frozenset({"t::f1", "t::p1", "t::p2"}), failed=frozenset({"t::f2"}))
    assert denied(inp(after=after)) == {RuleId.CONTRACT_FAIL_TO_PASS}


def test_b_no_regression_but_flaky_tests_are_excused() -> None:
    after = TestRun(passed=frozenset({"t::f1", "t::f2", "t::p1"}), failed=frozenset({"t::p2"}))
    assert denied(inp(after=after)) == {RuleId.CONTRACT_NO_REGRESSION}
    assert denied(inp(after=after, flaky=frozenset({"t::p2"}))) == set()


@pytest.mark.parametrize("path", ["tests/test_tax.py", "conftest.py", ".github/workflows/ci.yml"])
def test_c_scope_protected_paths(path: str) -> None:
    diff = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
    assert RuleId.CONTRACT_SCOPE in denied(inp(diff=diff))


def test_c_scope_size_cap_and_bad_diff() -> None:
    big = DIFF + "".join(f"+line {i}\n" for i in range(70))
    assert denied(inp(diff=big)) == {RuleId.CONTRACT_SCOPE}
    assert denied(inp(diff="nonsense")) == {RuleId.CONTRACT_SCOPE}


def test_d_tamper() -> None:
    assert denied(inp(frozen_unchanged=False)) == {RuleId.CONTRACT_TAMPER}


def test_e_lint() -> None:
    assert denied(inp(new_lint_errors=2)) == {RuleId.CONTRACT_LINT}

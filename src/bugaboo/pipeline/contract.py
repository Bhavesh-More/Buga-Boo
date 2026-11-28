"""The verification contract: five deterministic conditions a fix must meet before any push.

Build plan: WOW feature 1 ("Proof-carrying fix"): (a) the originally failing tests now pass,
(b) no test that passed before now fails, (c) the diff touches only allowed paths and stays
under the size cap, (d) the test-tampering guard passes, (e) lint is clean. Pure function:
every condition is one Decision with its rule ID, ALLOW or DENY.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.policy import is_ci_path
from bugaboo.gateway.rules import Decision, RuleId, Verdict
from bugaboo.gateway.tamper import is_test_path
from bugaboo.pipeline.diffstat import DiffError, parse_diff


class TestRun(BaseModel):
    __test__ = False
    model_config = ConfigDict(frozen=True)

    passed: frozenset[str]
    failed: frozenset[str]


class ContractInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    failing_before: frozenset[str]
    passed_before: frozenset[str]
    flaky: frozenset[str] = frozenset()
    after: TestRun
    diff: str
    max_diff_lines: int
    frozen_unchanged: bool
    tamper_reasons: tuple[str, ...] = ()
    new_lint_errors: int
    pr_author: str = ""
    dependency_bots: frozenset[str] = frozenset()


MANIFESTS = frozenset(
    {"pyproject.toml", "setup.cfg", "setup.py", "pipfile", "package.json", "environment.yml"}
)


def is_manifest(path: str) -> bool:
    """Dependency manifests: a fix never adds a dependency (only dependency-bot PRs edit them)."""
    name = PurePosixPath(path.lower()).name
    return name in MANIFESTS or (name.startswith("requirements") and name.endswith((".txt", ".in")))


def _ok(rule: RuleId, reason: str) -> Decision:
    return Decision(verdict=Verdict.ALLOW, rule=rule, reason=reason)


def fail_to_pass(inp: ContractInput) -> Decision:
    missing = sorted(inp.failing_before - inp.after.passed)
    if missing:
        return Decision.deny(
            RuleId.CONTRACT_FAIL_TO_PASS, f"still not passing: {', '.join(missing)}"
        )
    return _ok(RuleId.CONTRACT_FAIL_TO_PASS, f"{len(inp.failing_before)} failing test(s) now pass")


def no_regression(inp: ContractInput) -> Decision:
    broken = sorted((inp.passed_before - inp.flaky) - inp.after.passed)
    if broken:
        return Decision.deny(RuleId.CONTRACT_NO_REGRESSION, f"newly failing: {', '.join(broken)}")
    return _ok(
        RuleId.CONTRACT_NO_REGRESSION, f"all {len(inp.passed_before)} previously passing tests pass"
    )


def scope(inp: ContractInput) -> Decision:
    try:
        stat = parse_diff(inp.diff)
    except DiffError as exc:
        return Decision.deny(RuleId.CONTRACT_SCOPE, f"unusable diff: {exc}")
    bad = sorted(p for p in stat.files if is_test_path(p) or is_ci_path(p))
    if bad:
        return Decision.deny(RuleId.CONTRACT_SCOPE, f"touches protected paths: {', '.join(bad)}")
    manifests = sorted(p for p in stat.touched if is_manifest(p))
    if manifests and inp.pr_author not in inp.dependency_bots:
        return Decision.deny(
            RuleId.CONTRACT_SCOPE, f"no new dependencies: edits {', '.join(manifests)}"
        )
    lines = stat.lines_added + stat.lines_removed
    if lines > inp.max_diff_lines:
        return Decision.deny(
            RuleId.CONTRACT_SCOPE, f"{lines} changed lines > cap {inp.max_diff_lines}"
        )
    return _ok(RuleId.CONTRACT_SCOPE, f"{len(stat.files)} file(s), {lines} changed line(s)")


def tamper(inp: ContractInput) -> Decision:
    if not inp.frozen_unchanged:
        return Decision.deny(RuleId.CONTRACT_TAMPER, "a frozen test file changed")
    if inp.tamper_reasons:
        return Decision.deny(RuleId.CONTRACT_TAMPER, "; ".join(inp.tamper_reasons[:3]))
    return _ok(RuleId.CONTRACT_TAMPER, "frozen test hashes unchanged")


def lint(inp: ContractInput) -> Decision:
    if inp.new_lint_errors > 0:
        return Decision.deny(RuleId.CONTRACT_LINT, f"{inp.new_lint_errors} new lint error(s)")
    return _ok(RuleId.CONTRACT_LINT, "no new lint errors")


def check_contract(inp: ContractInput) -> tuple[Decision, ...]:
    """One Decision per condition (CONTRACT_FAIL_TO_PASS ... CONTRACT_LINT). Any DENY blocks."""
    return (fail_to_pass(inp), no_regression(inp), scope(inp), tamper(inp), lint(inp))


def passed(decisions: tuple[Decision, ...]) -> bool:
    return all(d.verdict is Verdict.ALLOW for d in decisions)

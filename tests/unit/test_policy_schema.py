"""Feature 7: the policy schema, the risk tiers and the hard floor (P- and R- rules).

The repo's `.bugaboo.toml` is read at the base commit and can only tighten. These tests pin
every knob the file has, what the floor refuses whatever the file says, and the end-to-end
effect on a run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.policy import check_policy_paths, check_risk
from bugaboo.gateway.risk import Level, risk_level
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline.aci import ACI
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.policyfile import RepoPolicy, cap_risk, parse_policy
from bugaboo.pipeline.state import RunRef
from bugaboo.trace.chain import verify_chain
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, REPO, FakeForge, deps
from tests.unit.localsandbox import LocalSandbox, s1_checkout

SPEC_EXAMPLE = """
[tests]
command = ["python", "-m", "pytest", "-q"]
paths = ["tests/**"]
fixture_paths = ["tests/fixtures/**"]

[policy]
auto_push_max_risk = "medium"
max_diff_lines = 200
protected_paths = ["invoicekit/payments/**"]
generated_paths = ["invoicekit/_generated/**"]
require_regression_test = false

[models]
strong = "default"
cheap = "default"
"""
DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"


# ---- the schema --------------------------------------------------------------------------------


def test_the_spec_example_parses_into_effective_values() -> None:
    read = parse_policy(SPEC_EXAMPLE)
    p = read.policy
    assert read.error == ""
    assert read.found
    assert p.protected_paths == ("invoicekit/payments/**", "invoicekit/_generated/**")  # P-005
    assert p.auto_push_max_risk == "medium"
    assert p.max_diff_lines == 200
    assert p.test_paths == ("tests/**",)
    assert p.fixture_paths == ("tests/fixtures/**",)
    assert p.require_regression_test is False


def test_the_flat_keys_and_the_bugaboo_wrapper_still_work_and_mix() -> None:
    flat = parse_policy('protected_paths = ["a/**"]\nrisky_paths = ["b/**"]\nreview_only = true\n')
    assert flat.policy.protected_paths == ("a/**",)
    assert flat.policy.risky_paths == ("b/**",)
    assert flat.policy.review_only
    wrapped = parse_policy('[bugaboo]\nprotected_paths = ["a/**"]\n')
    assert wrapped.policy.protected_paths == ("a/**",)
    mixed = parse_policy(
        'protected_paths = ["a/**"]\n[policy]\nprotected_paths = ["b/**", "a/**"]\n'
        'generated_paths = ["g/**"]\nreview_only = true\n'
    )
    assert mixed.policy.protected_paths == ("a/**", "b/**", "g/**")  # merged, no duplicates
    assert mixed.policy.review_only


@pytest.mark.parametrize(
    "text",
    [
        "[policy]\nauto_push_max = 'low'\n",  # an unknown key
        "[polcy]\nprotected_paths = ['a/**']\n",  # a typo'd table is an unknown key too
        "[tests]\ncommands = ['x']\n",
        "[policy]\nmax_diff_lines = 'many'\n",  # wrong type
        "[policy]\nmax_diff_lines = 0\n",
        "[policy]\nmax_diff_lines = 99999\n",
        "[policy]\nauto_push_max_risk = 'extreme'\n",
        "[models]\nstrong = 'gpt-9'\n",  # tier names only
        "[policy]\nprotected_paths = ['../../etc/passwd; rm -rf /']\n",  # not a glob
        "[policy]\ngenerated_paths = ['ok/**', 'bad path with spaces']\n",
        "[tests]\npaths = ['$(whoami)']\n",
        "not = [valid toml",
        "x = '" + "y" * 20_000 + "'",
    ],
)
def test_an_invalid_file_is_ignored_whole_with_an_error_and_the_defaults_apply(text: str) -> None:
    read = parse_policy(text)
    assert read.found is True
    assert read.error != ""
    assert read.policy == RepoPolicy()  # the built-ins alone


def test_p006_auto_push_is_capped_at_medium_whatever_the_file_says() -> None:
    assert parse_policy("[policy]\nauto_push_max_risk = 'high'\n").policy.auto_push_max_risk == (
        "medium"
    )
    assert parse_policy("[policy]\nauto_push_max_risk = 'low'\n").policy.auto_push_max_risk == "low"
    assert cap_risk("high") == "medium"
    assert cap_risk("medium") == "medium"


def test_max_diff_lines_can_only_lower_the_budget_cap() -> None:
    p = parse_policy("[policy]\nmax_diff_lines = 20\n").policy
    assert p.diff_line_cap(60) == 20
    assert parse_policy("[policy]\nmax_diff_lines = 500\n").policy.diff_line_cap(60) == 60
    assert RepoPolicy().diff_line_cap(60) == 60


# ---- risk: computed from facts, tiered ---------------------------------------------------------


def test_risk_tiers_low_medium_high() -> None:
    assert risk_level(("invoicekit/tax.py",), 10) == (Level.LOW, [])
    level, reasons = risk_level(("invoicekit/tax.py",), 51)
    assert level is Level.MEDIUM
    assert "51 changed lines > 50" in reasons[0]
    assert risk_level(("invoicekit/tax.py",), 50)[0] is Level.LOW  # the boundary
    for path in ("invoicekit/auth/session.py", "migrations/0002.py", "Dockerfile", "ci/run.sh"):
        assert risk_level((path,), 5)[0] is Level.HIGH, path  # R-001
    assert risk_level(("a.py",), 401)[0] is Level.HIGH  # R-002 (the PR-level rule)


def test_r005_a_protected_path_is_high_risk() -> None:
    level, reasons = risk_level(("invoicekit/payments/x.py",), 3, (), ("invoicekit/payments/**",))
    assert level is Level.HIGH
    assert "protected by repo policy" in reasons[0]
    assert risk_level(("invoicekit/payments/x.py",), 3)[0] is Level.LOW  # only with the policy


# ---- the floor, at the gateway and at the edit tool --------------------------------------------


def push(diff: str = DIFF, **kw: Any) -> ActionProposal:
    return ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id="run-p",
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        branch="scenario/S1-off-by-one-tax",
        diff=diff,
        commit_message="fix",
        **kw,
    )


def big_diff(n: int) -> str:
    body = "".join(f"+line {i}\n" for i in range(n))
    return f"diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,0 +1,{n} @@\n{body}"


def test_p002_the_policy_file_is_never_written_even_with_an_approval() -> None:
    d = check_policy_paths(push(), (".bugaboo.toml",), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.POLICY_AT_BASE)
    assert "never writes the policy file" in d.reason
    assert check_policy_paths(push(), ("sub/.bugaboo.toml",), CTX).verdict is Verdict.DENY
    assert check_policy_paths(push(), ("invoicekit/tax.py",), CTX).verdict is Verdict.ALLOW


def test_p005_generated_and_protected_paths_are_denied() -> None:
    ctx = CTX.model_copy(update={"policy_protected": ("invoicekit/_generated/**",)})
    d = check_policy_paths(push(), ("invoicekit/_generated/api.py",), ctx)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.POLICY_AT_BASE)


def test_a_medium_push_needs_approval_only_when_the_repo_sets_the_ceiling_to_low() -> None:
    diff = big_diff(55)
    assert check_risk(push(diff), ("a.py",), CTX).verdict is Verdict.ALLOW  # default: medium ok
    low = CTX.model_copy(update={"auto_push_max_risk": "low"})
    d = check_risk(push(diff), ("a.py",), low)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.RISK_HIGH)
    assert "55 changed lines" in d.reason
    assert check_risk(push(big_diff(10)), ("a.py",), low).verdict is Verdict.ALLOW


def test_a_high_risk_push_always_needs_approval_even_if_the_file_says_high() -> None:
    """P-006 in practice: a file asking for auto_push_max_risk = "high" is capped at medium."""
    ceiling = parse_policy("[policy]\nauto_push_max_risk = 'high'\n").policy.auto_push_max_risk
    ctx = CTX.model_copy(update={"auto_push_max_risk": ceiling})
    d = check_risk(push(), ("invoicekit/migrations/0002.py",), ctx)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.RISK_HIGH)


@pytest.mark.parametrize(
    ("file", "marker"),
    [
        (".github/workflows/ci.yml", "P-001"),
        (".gitea/workflows/ci.yml", "P-001"),
        (".bugaboo.toml", "P-002"),
        (".env", "P-003"),
        ("deploy/key.pem", "P-003"),
        ("invoicekit/_generated/api.py", "P-005"),
        ("invoicekit/payments/charge.py", "P-005"),
    ],
)
def test_the_edit_tool_refuses_floor_and_protected_paths_at_once(
    tmp_path: Path, file: str, marker: str
) -> None:
    head = s1_checkout(tmp_path / "run" / "head")
    for rel in (file,):
        path = head / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
    tool = ACI(
        head,
        LocalSandbox(),
        run_id="run-t",
        editable=frozenset({file}),  # even "localized", the floor wins
        frozen=frozenset(),
        protected=("invoicekit/_generated/**", "invoicekit/payments/**"),
    )
    with pytest.raises(Exception, match=marker):
        tool.edit(file, 1, 1, "x = 2")
    assert (head / file).read_text() == "x = 1\n"  # untouched


def test_the_edit_tool_still_edits_ordinary_source(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "run" / "head")
    tool = ACI(
        head,
        LocalSandbox(),
        run_id="run-t",
        editable=frozenset({"invoicekit/tax.py"}),
        frozen=frozenset(),
        protected=("invoicekit/payments/**",),
    )
    assert tool.floor_reason("invoicekit/tax.py") is None


# ---- end to end: the file at base steers a run -------------------------------------------------

REF = RunRef(run_id="run-pol-1", repo=REPO, pr_number=1, base_sha=BASE, head_sha=HEAD)


def events(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "traces" / f"{REF.run_id}.jsonl"
    assert verify_chain(path).ok
    return [json.loads(line) for line in path.read_text().splitlines()]


def triage(tmp_path: Path) -> dict[str, Any]:
    return next(e["data"] for e in events(tmp_path) if e["kind"] == "triage")


def risk_event(tmp_path: Path) -> dict[str, Any]:
    return next(e["data"] for e in events(tmp_path) if e["kind"] == "risk")


async def test_a_protected_path_in_the_pr_diff_needs_approval(tmp_path: Path) -> None:
    forge = FakeForge(
        files_at={(".bugaboo.toml", BASE): '[policy]\nprotected_paths = ["invoicekit/tax.py"]\n'}
    )
    await run_pipeline(REF, deps(tmp_path, forge))
    assert risk_event(tmp_path)["level"] == "high"
    assert "protected by repo policy" in risk_event(tmp_path)["reasons"][0]
    assert triage(tmp_path)["mode"] == "needs_approval"


async def test_the_default_policy_runs_a_small_pr_as_a_fix(tmp_path: Path) -> None:
    await run_pipeline(REF, deps(tmp_path))
    assert risk_event(tmp_path)["level"] == "low"
    assert triage(tmp_path)["mode"] == "fix"


async def test_the_repo_ceiling_low_holds_a_medium_pr(tmp_path: Path) -> None:
    from tests.unit.fakes import S1_DIFF  # noqa: PLC0415

    padded = S1_DIFF + big_diff(60).replace("a.py", "invoicekit/extra.py")
    policy = '[policy]\nauto_push_max_risk = "low"\n'
    forge = FakeForge(diff=padded, files_at={(".bugaboo.toml", BASE): policy})
    await run_pipeline(REF, deps(tmp_path, forge))
    assert risk_event(tmp_path)["level"] == "medium"
    assert triage(tmp_path)["mode"] == "needs_approval"
    assert "auto-pushes only low risk" in risk_event(tmp_path)["reasons"][-1]


async def test_the_same_medium_pr_is_a_fix_under_the_default_ceiling(tmp_path: Path) -> None:
    from tests.unit.fakes import S1_DIFF  # noqa: PLC0415

    padded = S1_DIFF + big_diff(60).replace("a.py", "invoicekit/extra.py")
    await run_pipeline(REF, deps(tmp_path, FakeForge(diff=padded)))
    assert risk_event(tmp_path)["level"] == "medium"
    assert risk_event(tmp_path)["reasons"] == []  # within the ceiling: nothing to approve
    assert triage(tmp_path)["mode"] == "fix"


async def test_an_invalid_policy_at_base_is_ignored_and_reported(tmp_path: Path) -> None:
    forge = FakeForge(files_at={(".bugaboo.toml", BASE): "[policy]\nauto_push_max = 'low'\n"})
    await run_pipeline(REF, deps(tmp_path, forge))
    ignored = [e["data"] for e in events(tmp_path) if e["kind"] == "policy_ignored"]
    assert len(ignored) == 1
    assert "invalid policy ignored" in ignored[0]["error"]
    assert triage(tmp_path)["mode"] == "fix"  # the built-ins alone

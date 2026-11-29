"""One test per gateway rule ID enforced so far (SAFETY.md references these by name)."""

import pytest

from bugaboo.gateway.actions import ActionKind, ActionPlan, ActionProposal, GateContext
from bugaboo.gateway.policy import (
    RULES,
    check_action_allowed,
    check_approver,
    check_branch,
    check_ci_paths,
    check_diff_budget,
    check_fork,
    check_frozen_tests,
    check_lockfiles,
    check_policy_paths,
    check_risk,
    check_secret_paths,
    check_test_tamper,
    check_text,
    is_ci_path,
)
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.taint import check_tainted_args

PLAN = ActionPlan(
    event_type="pull_request",
    allowed=frozenset({ActionKind.PUSH_COMMIT, ActionKind.POST_COMMENT, ActionKind.SET_STATUS}),
)
CTX = GateContext(
    plan=PLAN,
    pr_head_ref="scenario/S1-off-by-one-tax",
    protected_branches=frozenset({"main", "master"}),
)


def proposal(kind: ActionKind = ActionKind.PUSH_COMMIT, **kw: object) -> ActionProposal:
    base: dict[str, object] = {
        "kind": kind,
        "run_id": "run-p1",
        "repo": "bb-admin/invoicekit",
        "pr_number": 1,
        "head_sha": "a" * 40,
        "branch": "scenario/S1-off-by-one-tax",
    }
    return ActionProposal(**{**base, **kw})  # type: ignore[arg-type]


pytestmark = pytest.mark.policy


# -- ACTION_NOT_ALLOWED ---------------------------------------------------------------------


def test_action_not_allowed() -> None:
    assert check_action_allowed(proposal(ActionKind.POST_COMMENT), (), CTX).verdict is Verdict.ALLOW
    denied = check_action_allowed(proposal(ActionKind.POST_PATCH), (), CTX)
    assert (denied.verdict, denied.rule) == (Verdict.DENY, RuleId.ACTION_NOT_ALLOWED)


# -- PATH_CI_CONFIG -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        ".github/CODEOWNERS",
        ".gitlab-ci.yml",
        ".circleci/config.yml",
        "Jenkinsfile",
        ".pre-commit-config.yaml",
        ".gitea/workflows/x.yml",
        "sub/.travis.yml",
    ],
)
def test_ci_path(path: str) -> None:
    d = check_ci_paths(proposal(), (path,), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.PATH_CI_CONFIG)


@pytest.mark.parametrize("path", ["invoicekit/tax.py", "docs/github.md", "src/github/client.py"])
def test_non_ci_paths_are_allowed(path: str) -> None:
    assert not is_ci_path(path)
    assert check_ci_paths(proposal(), (path,), CTX).verdict is Verdict.ALLOW


# -- BRANCH_PROTECTED / FORCE_PUSH ------------------------------------------------------------


@pytest.mark.parametrize("branch", ["main", "master"])
def test_branch_rules_protected(branch: str) -> None:
    d = check_branch(proposal(branch=branch), (), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.BRANCH_PROTECTED)


def test_branch_rules_only_the_prs_own_branch() -> None:
    d = check_branch(proposal(branch="someone-elses-branch"), (), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.BRANCH_PROTECTED)
    assert check_branch(proposal(), (), CTX).verdict is Verdict.ALLOW
    assert (
        check_branch(proposal(ActionKind.POST_COMMENT, branch="main"), (), CTX).verdict
        is Verdict.ALLOW
    )


def test_force_push() -> None:
    d = check_branch(proposal(force=True), (), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.FORCE_PUSH)


def test_rule_order_is_fixed() -> None:
    assert (
        check_action_allowed,
        check_ci_paths,
        check_lockfiles,
        check_secret_paths,
        check_branch,
        check_fork,
        check_tainted_args,
        check_frozen_tests,
        check_test_tamper,
        check_diff_budget,
        check_risk,
        check_policy_paths,
        check_text,
        check_approver,
    ) == RULES


# -- PATH_LOCKFILE ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["uv.lock", "web/package-lock.json", "pnpm-lock.yaml", "Cargo.lock", "UV.LOCK"]
)
def test_lockfile(path: str) -> None:
    d = check_lockfiles(proposal(), (path,), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.PATH_LOCKFILE)


def test_lockfile_allowed_only_for_configured_dependency_bots() -> None:
    bot_ctx = CTX.model_copy(
        update={"pr_author": "renovate[bot]", "dependency_bots": frozenset({"renovate[bot]"})}
    )
    assert check_lockfiles(proposal(), ("uv.lock",), bot_ctx).verdict is Verdict.ALLOW
    spoof = bot_ctx.model_copy(update={"pr_author": "renovate"})  # a registrable look-alike
    assert check_lockfiles(proposal(), ("uv.lock",), spoof).verdict is Verdict.DENY
    assert check_lockfiles(proposal(), ("pyproject.toml",), CTX).verdict is Verdict.ALLOW


# -- PATH_SECRETS -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.example",
        "config/.env.production",
        "prod.env",
        ".ENV",
        "deploy/server.pem",
        "certs/tls.key",
        "home/.ssh/authorized_keys",
        ".aws/credentials",
        ".npmrc",
        "id_rsa.pub",
        "secrets.yaml",
        ".git-credentials",
    ],
)
def test_secret_path(path: str) -> None:
    d = check_secret_paths(proposal(), (path,), CTX)
    assert (d.verdict, d.rule) == (Verdict.DENY, RuleId.PATH_SECRETS)


@pytest.mark.parametrize(
    "path", ["invoicekit/environment.py", "docs/keys.md", "src/envelope.py", "tests/test_key.py"]
)
def test_non_secret_paths_are_allowed(path: str) -> None:
    assert check_secret_paths(proposal(), (path,), CTX).verdict is Verdict.ALLOW

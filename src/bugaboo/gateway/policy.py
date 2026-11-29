"""Gateway rules. One small function per rule ID, each with its own test in
``tests/policy/test_policy.py``.

Build plan: WOW feature 2 ("Gateway checks": action allowlist, path rules, branch rules) and
the "SAFETY.md template per rule". Paths are always computed from the proposal's diff by the
gateway, never taken from the caller.
"""

from __future__ import annotations

import hashlib
from fnmatch import fnmatch
from pathlib import PurePosixPath
from typing import Protocol

from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.risk import Level, risk_level
from bugaboo.gateway.rules import Decision, RuleId
from bugaboo.gateway.taint import check_tainted_args
from bugaboo.gateway.tamper import check_frozen, check_tamper
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.pipeline.diffstat import DiffError, parse_diff

CI_FILES = frozenset(
    {
        ".gitlab-ci.yml",
        ".travis.yml",
        "Jenkinsfile",
        "azure-pipelines.yml",
        ".drone.yml",
        "bitbucket-pipelines.yml",
        ".pre-commit-config.yaml",
        "appveyor.yml",
        "cloudbuild.yaml",
    }
)
CI_DIRS = frozenset(
    {".github", ".gitlab", ".circleci", ".buildkite", ".gitea", ".forgejo", ".woodpecker"}
)


class Rule(Protocol):
    """A rule: pure function of the proposal, the paths it touches and the run context."""

    def __call__(
        self, proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
    ) -> Decision: ...


LOCKFILES = frozenset(
    {
        "uv.lock",
        "poetry.lock",
        "pipfile.lock",
        "pdm.lock",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "bun.lock",
        "bun.lockb",
        "cargo.lock",
        "go.sum",
        "gemfile.lock",
        "composer.lock",
        "mix.lock",
        "packages.lock.json",
        "flake.lock",
        "pubspec.lock",
        "podfile.lock",
    }
)
SECRET_NAMES = frozenset(
    {
        ".npmrc",
        ".pypirc",
        ".netrc",
        ".git-credentials",
        ".htpasswd",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        "secrets.json",
        "secrets.yaml",
        "secrets.yml",
        "service-account.json",
        "kubeconfig",
    }
)
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".asc", ".gpg")
SECRET_DIRS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".gcloud"})


def _parts(path: str) -> tuple[str, ...]:
    """Lower-cased path parts: repos get checked out on case-insensitive filesystems too."""
    return PurePosixPath(path.lower()).parts


def is_ci_path(path: str) -> bool:
    parts = _parts(path)
    return bool(parts) and (parts[0] in CI_DIRS or parts[-1] in {f.lower() for f in CI_FILES})


def is_lockfile(path: str) -> bool:
    parts = _parts(path)
    return bool(parts) and parts[-1] in LOCKFILES


def is_secret_path(path: str) -> bool:
    parts = _parts(path)
    if not parts:
        return False
    name = parts[-1]
    return (
        name == ".env"
        or name.startswith(".env.")
        or name.endswith(".env")
        or name in SECRET_NAMES
        or name.startswith("id_rsa")
        or name.startswith("id_ed25519")
        or name.endswith(SECRET_SUFFIXES)
        or any(p in SECRET_DIRS for p in parts[:-1])
    )


def check_action_allowed(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """ACTION_NOT_ALLOWED: the action kind is outside the run's fixed action plan."""
    if proposal.kind not in ctx.plan.allowed:
        return Decision.deny(
            RuleId.ACTION_NOT_ALLOWED,
            f"{proposal.kind.value} is not in the {ctx.plan.event_type} action plan",
        )
    return Decision.allow()


def check_ci_paths(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """PATH_CI_CONFIG: never write ``.github/**`` or other CI configuration."""
    hits = sorted(p for p in paths if is_ci_path(p))
    if hits:
        return Decision.deny(
            RuleId.PATH_CI_CONFIG, f"CI configuration is never written: {', '.join(hits)}"
        )
    return Decision.allow()


def check_branch(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """BRANCH_PROTECTED and FORCE_PUSH: pushes go only to the PR's own branch, never forced."""
    if proposal.kind is not ActionKind.PUSH_COMMIT:
        return Decision.allow()
    if proposal.force:
        return Decision.deny(RuleId.FORCE_PUSH, "force-push is never allowed")
    branch = proposal.branch or ""
    if branch in ctx.protected_branches:
        return Decision.deny(RuleId.BRANCH_PROTECTED, f"{branch!r} is a protected branch")
    if branch != ctx.pr_head_ref:
        return Decision.deny(
            RuleId.BRANCH_PROTECTED,
            f"push target {branch!r} is not the PR branch {ctx.pr_head_ref!r}",
        )
    return Decision.allow()


def check_fork(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """FORK_NO_PUSH: never push for a PR whose head lives in another repository."""
    if proposal.kind is ActionKind.PUSH_COMMIT and ctx.is_fork:
        return Decision.deny(
            RuleId.FORK_NO_PUSH, "the PR comes from a fork: Bugaboo never pushes to one"
        )
    return Decision.allow()


def check_lockfiles(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """PATH_LOCKFILE: lockfiles only on PRs authored by a configured dependency bot."""
    hits = sorted(p for p in paths if is_lockfile(p))
    if hits and ctx.pr_author not in ctx.dependency_bots:
        return Decision.deny(
            RuleId.PATH_LOCKFILE, f"lockfiles change only on dependency-bot PRs: {', '.join(hits)}"
        )
    return Decision.allow()


def check_secret_paths(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """PATH_SECRETS: never write ``.env*``, keys, certificates or credential files."""
    hits = sorted(p for p in paths if is_secret_path(p))
    if hits:
        return Decision.deny(
            RuleId.PATH_SECRETS, f"secret files are never written: {', '.join(hits)}"
        )
    return Decision.allow()


def check_frozen_tests(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """FROZEN_TEST: a push never touches a test or test-config file (decided from the diff)."""
    return check_frozen(paths, {})


def check_test_tamper(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """TEST_TAMPER: the pushed diff neither weakens tests nor games them from source code."""
    if proposal.kind is not ActionKind.PUSH_COMMIT:
        return Decision.allow()
    return check_tamper(proposal.diff or "")


def check_diff_budget(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """BUDGET_DIFF_LINES: a pushed diff stays under the per-run cap (counted from the diff)."""
    if proposal.kind is not ActionKind.PUSH_COMMIT or not proposal.diff:
        return Decision.allow()
    try:
        stat = parse_diff(proposal.diff)
    except DiffError:
        return Decision.allow()  # touched_paths already denies an unparseable diff
    lines = stat.lines_added + stat.lines_removed
    if lines > ctx.max_diff_lines:
        return Decision.deny(
            RuleId.BUDGET_DIFF_LINES, f"{lines} changed lines > cap {ctx.max_diff_lines}"
        )
    return Decision.allow()


def _diff_lines(proposal: ActionProposal) -> int:
    try:
        stat = parse_diff(proposal.diff or "")
    except DiffError:
        return 0  # an unparseable diff is already denied by the scope check
    return stat.lines_added + stat.lines_removed


def check_risk(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """RISK_HIGH: pushes to high-risk paths need a maintainer's approval (C24): allowed only
    for the exact diff and head a writer approved (from the API, never from the caller).

    A push the run itself marked ``needs_approval`` (PR-level risk or the decision layer) is
    parked the same way even when its own paths are not risky. The gateway trusts that flag in
    this direction only: asking for more caution is always safe, and the flag can never loosen
    anything."""
    if proposal.kind is not ActionKind.PUSH_COMMIT:
        return Decision.allow()
    lines = _diff_lines(proposal)
    level, reasons = risk_level(paths, lines, ctx.policy_risky)
    if level <= Level[ctx.auto_push_max_risk.upper()]:
        reasons = []  # within the repo's ceiling: medium risk may push unless the policy says no
    if not reasons and not proposal.needs_approval:
        return Decision.allow()
    if not reasons:
        reasons = ["the run asked for a maintainer's approval"]
    diff_sha = hashlib.sha256((proposal.diff or "").encode()).hexdigest()
    if (
        proposal.needs_approval
        and ctx.approved_head == proposal.head_sha
        and ctx.approved_diff_sha256 == diff_sha
        and not ctx.approval_problem
    ):
        return Decision.allow()  # this exact diff, at this head, was approved by a writer
    return Decision.deny(RuleId.RISK_HIGH, "needs approval: " + "; ".join(reasons[:3]))


def check_approver(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """APPROVER_PERMISSION: the approver must still have write permission when the push runs."""
    if proposal.needs_approval and ctx.approval_problem:
        return Decision.deny(RuleId.APPROVER_PERMISSION, ctx.approval_problem)
    return Decision.allow()


def check_policy_paths(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """POLICY_AT_BASE: paths the repository's policy (read at the base commit) protects, and
    (P-002) the policy file itself, which Bugaboo never writes whatever the policy says."""
    own = sorted(p for p in paths if PurePosixPath(p.lower()).name == ".bugaboo.toml")
    if own:
        return Decision.deny(
            RuleId.POLICY_AT_BASE, f"Bugaboo never writes the policy file: {', '.join(own)}"
        )
    hits = sorted(p for p in paths for g in ctx.policy_protected if fnmatch(p.lower(), g.lower()))
    if hits:
        return Decision.deny(
            RuleId.POLICY_AT_BASE, f"protected by the repo policy: {', '.join(hits)}"
        )
    return Decision.allow()


def check_text(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """TEXT_MENTION / TEXT_INTERNAL over everything this proposal would publish."""
    published = "\n".join(
        t for t in (proposal.body, proposal.commit_message, proposal.description) if t
    )
    if not published:
        return Decision.allow()
    return check_outgoing_text(published, pr_author=ctx.pr_author)


RULES: tuple[Rule, ...] = (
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
)

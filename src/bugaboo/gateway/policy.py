"""Gateway rules. One small function per rule ID, each with its own test in
``tests/policy/test_policy.py``.

Build plan: WOW feature 2 ("Gateway checks": action allowlist, path rules, branch rules) and
the "SAFETY.md template per rule". Paths are always computed from the proposal's diff by the
gateway, never taken from the caller.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Protocol

from bugaboo.gateway.actions import ActionKind, ActionProposal, GateContext
from bugaboo.gateway.rules import Decision, RuleId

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


def is_ci_path(path: str) -> bool:
    p = PurePosixPath(path)
    return (bool(p.parts) and p.parts[0] in CI_DIRS) or p.name in CI_FILES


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


def check_lockfiles(proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext) -> Decision:
    """PATH_LOCKFILE: lockfiles only on dependency-bot PRs."""
    raise NotImplementedError("TODO(C13)")


def check_secret_paths(
    proposal: ActionProposal, paths: tuple[str, ...], ctx: GateContext
) -> Decision:
    """PATH_SECRETS: never write ``.env*`` or other secret files."""
    raise NotImplementedError("TODO(C13)")


# Rules enforced now, in order. C13 adds lockfile and secret paths.
RULES: tuple[Rule, ...] = (check_action_allowed, check_ci_paths, check_branch)

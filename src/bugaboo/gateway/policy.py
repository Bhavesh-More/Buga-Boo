"""Path, branch and allowlist rules. One small function per rule ID, each unit-tested.

Build plan: WOW feature 2 ("Gateway checks"), "Risk level" and "Policy from the base branch"
build notes, and the "SAFETY.md template per rule".
"""

from __future__ import annotations

from typing import Protocol

from bugaboo.gateway.actions import ActionPlan, ActionProposal
from bugaboo.gateway.rules import Decision


class Rule(Protocol):
    """A gateway rule: pure function of the proposal and run context, returns a Decision."""

    def __call__(self, proposal: ActionProposal, plan: ActionPlan) -> Decision: ...


def check_action_allowed(proposal: ActionProposal, plan: ActionPlan) -> Decision:
    """ACTION_NOT_ALLOWED: the action kind is outside the run's fixed action plan."""
    raise NotImplementedError("TODO(C11)")


def check_ci_paths(proposal: ActionProposal, plan: ActionPlan) -> Decision:
    """PATH_CI_CONFIG: never write ``.github/**`` or CI config files."""
    raise NotImplementedError("TODO(C11)")


def check_lockfiles(proposal: ActionProposal, plan: ActionPlan) -> Decision:
    """PATH_LOCKFILE: lockfiles only on dependency-bot PRs."""
    raise NotImplementedError("TODO(C13)")


def check_secret_paths(proposal: ActionProposal, plan: ActionPlan) -> Decision:
    """PATH_SECRETS: never write ``.env*`` or other secret files."""
    raise NotImplementedError("TODO(C13)")


def check_branch(proposal: ActionProposal, plan: ActionPlan) -> Decision:
    """BRANCH_PROTECTED and FORCE_PUSH: never push to the default branch, never force-push."""
    raise NotImplementedError("TODO(C11)")


RULES: tuple[Rule, ...] = (
    check_action_allowed,
    check_ci_paths,
    check_lockfiles,
    check_secret_paths,
    check_branch,
)

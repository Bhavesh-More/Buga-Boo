"""FORK_NO_PUSH: the gateway refuses a push for a fork PR, from the run record, whatever the
worker proposes."""

from __future__ import annotations

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.policy import check_fork
from bugaboo.gateway.rules import RuleId, Verdict
from tests.policy.test_policy import CTX
from tests.unit.fakes import HEAD, REPO

FORK = CTX.model_copy(update={"is_fork": True})
DIFF = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"


def prop(kind: ActionKind, **kw: object) -> ActionProposal:
    base: dict[str, object] = {
        "kind": kind,
        "run_id": "run-fork",
        "repo": REPO,
        "pr_number": 1,
        "head_sha": HEAD,
    }
    return ActionProposal(**{**base, **kw})  # type: ignore[arg-type]


def test_a_push_for_a_fork_pr_is_denied() -> None:
    d = check_fork(prop(ActionKind.PUSH_COMMIT, branch="b", diff=DIFF), (), FORK)
    assert d.verdict is Verdict.DENY
    assert d.rule is RuleId.FORK_NO_PUSH


def test_a_push_for_a_same_repo_pr_is_not_affected() -> None:
    assert check_fork(prop(ActionKind.PUSH_COMMIT, branch="b", diff=DIFF), (), CTX).verdict is (
        Verdict.ALLOW
    )


@pytest.mark.parametrize("kind", [ActionKind.POST_COMMENT, ActionKind.SET_STATUS])
def test_comments_and_statuses_still_work_on_a_fork_pr(kind: ActionKind) -> None:
    """The refusal comment and status are how a fork PR hears why nothing was pushed."""
    assert check_fork(prop(kind, body="x", state="failure"), (), FORK).verdict is Verdict.ALLOW


def test_the_context_comes_from_the_run_not_the_proposal() -> None:
    """`is_fork` is a GateContext field, built from the run record; a proposal cannot carry it
    (extra fields are forbidden)."""
    with pytest.raises(ValueError, match="is_fork"):
        ActionProposal(
            kind=ActionKind.PUSH_COMMIT,
            run_id="r",
            repo=REPO,
            pr_number=1,
            head_sha=HEAD,
            is_fork=False,  # type: ignore[call-arg]
        )

"""Typed action proposals. The LLM and the pipeline can only *propose* these.

Build plan: WOW feature 2 ("The LLM can only emit typed action proposals") and
"Injection-proof control flow" (fixed action plan per event type).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ActionKind(StrEnum):
    PUSH_COMMIT = "push_commit"
    POST_COMMENT = "post_comment"
    SET_STATUS = "set_status"
    ADD_LABEL = "add_label"
    POST_PATCH = "post_patch"


class ActionProposal(BaseModel):
    """One side effect the pipeline wants. Only ``Gateway`` executes it, after every rule allows.

    The gateway never trusts derived claims from the caller: for a push it computes the
    touched paths from ``diff`` itself.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ActionKind
    run_id: str = Field(pattern=r"^run-[A-Za-z0-9-]{1,80}$")
    repo: str = Field(pattern=r"^[\w.-]+/[\w.-]+$")
    pr_number: int = Field(gt=0)
    head_sha: str = Field(
        pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$",
        description="Intent is void if the PR head moves away from this SHA",
    )
    branch: str | None = Field(default=None, max_length=255)
    body: str | None = Field(default=None, max_length=60_000)
    diff: str | None = Field(default=None, max_length=200_000)
    commit_message: str | None = Field(default=None, max_length=2_000)
    state: str | None = None
    target_sha: str | None = Field(
        default=None,
        pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$",
        description="Commit a status is set on: the run head, or a commit the gateway pushed",
    )
    description: str | None = Field(default=None, max_length=255)
    force: bool = False
    needs_approval: bool = False  # a risky push that may only run after a maintainer's approval


class ActionPlan(BaseModel):
    """Actions allowed for this run, fixed from the event type *before* any PR text is read."""

    model_config = ConfigDict(frozen=True)

    event_type: str
    allowed: frozenset[ActionKind]


class GateContext(BaseModel):
    """What the rules evaluate against, fixed by trusted code for this run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plan: ActionPlan
    pr_head_ref: str
    pr_author: str = ""
    # head repo != base repo, from the run record (never from the proposal): the executor pushes
    # to the base repo's branch of that name, which for a fork PR is not the PR's branch.
    is_fork: bool = False
    dependency_bots: frozenset[str] = frozenset()
    max_diff_lines: int = 60
    # The repo's auto-push risk ceiling, already capped at medium (P-006) when it was read.
    auto_push_max_risk: Literal["low", "medium", "high"] = "medium"
    policy_protected: tuple[str, ...] = ()
    policy_risky: tuple[str, ...] = ()
    untrusted: tuple[str, ...] = Field(
        default=(), description="PR title, body and human comments, fetched by the API"
    )
    protected_branches: frozenset[str] = frozenset({"main", "master"})
    # Built by the API from its approvals table and a fresh forge permission check (C24).
    approved_head: str = ""
    approved_diff_sha256: str = ""
    approval_problem: str = ""

"""Typed action proposals. The LLM and the pipeline can only *propose* these.

Build plan: WOW feature 2 ("The LLM can only emit typed action proposals") and
"Injection-proof control flow" (fixed action plan per event type).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class ActionKind(StrEnum):
    PUSH_COMMIT = "push_commit"
    POST_COMMENT = "post_comment"
    SET_STATUS = "set_status"
    ADD_LABEL = "add_label"
    POST_PATCH = "post_patch"


class ActionProposal(BaseModel):
    """One side effect the pipeline wants. Only ``Gateway`` executes it, after every rule allows."""

    model_config = ConfigDict(frozen=True)

    kind: ActionKind
    run_id: str
    head_sha: str = Field(description="Intent is void if the PR head moves away from this SHA")
    branch: str | None = None
    paths: tuple[str, ...] = ()
    body: str | None = None
    diff: str | None = None
    force: bool = False


class ActionPlan(BaseModel):
    """Actions allowed for this run, fixed from the event type *before* any PR text is read."""

    model_config = ConfigDict(frozen=True)

    event_type: str
    allowed: frozenset[ActionKind]

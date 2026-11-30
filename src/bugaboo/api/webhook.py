"""Gitea webhook intake: signature check, event filter, typed parse.

Build plan: "Functional specification" (Triggers: ``pull_request`` opened or synchronized),
"Run lifecycle" step 1, and "Injection-proof control flow": the webhook body is untrusted.
Only identifiers are extracted; title, body and comments are never read here.
"""

from __future__ import annotations

import hashlib
import hmac
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bugaboo.api.store import NewRun

MAX_BODY_BYTES = 1_000_000
SHA_PATTERN = r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
PR_EVENTS = frozenset({"pull_request", "pull_request_sync"})
RUN_ACTIONS = frozenset({"opened", "reopened", "synchronized"})


class Ignored(StrEnum):
    EVENT = "event_not_handled"
    ACTION = "action_not_handled"
    OWN_PUSH = "own_push"


class WebhookError(ValueError):
    """Body is not a well-formed pull request event (maps to HTTP 400, INPUT_INVALID)."""


def verify_signature(secret: str, body: bytes, signature: str | None) -> bool:
    """Gitea signs the raw body: hex HMAC-SHA256 in ``X-Gitea-Signature``. Constant-time compare."""
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


# -- payload models (only the fields we use; everything else is ignored) -------------------


class _Repo(BaseModel):
    model_config = ConfigDict(extra="ignore")
    full_name: str = Field(min_length=3, max_length=200, pattern=r"^[\w.-]+/[\w.-]+$")


class _Branch(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ref: str = Field(min_length=1, max_length=255)
    sha: str = Field(pattern=SHA_PATTERN)
    repo: _Repo


class _User(BaseModel):
    model_config = ConfigDict(extra="ignore")
    login: str = Field(min_length=1, max_length=100, pattern=r"^[\w.-]+$")


class _PullRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    number: int = Field(gt=0)
    head: _Branch
    base: _Branch
    user: _User


class PullRequestEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = Field(max_length=50)
    pull_request: _PullRequest
    repository: _Repo


def classify(event: str | None, action: str | None) -> Ignored | None:
    """None means: this delivery should open a run."""
    if event not in PR_EVENTS:
        return Ignored.EVENT
    if action not in RUN_ACTIONS:
        return Ignored.ACTION
    return None


def parse_pull_request(body: bytes) -> PullRequestEvent:
    try:
        return PullRequestEvent.model_validate_json(body)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        raise WebhookError(f"not a valid pull_request event: {', '.join(fields)[:300]}") from exc


def to_new_run(evt: PullRequestEvent) -> NewRun:
    pr = evt.pull_request
    return NewRun(
        repo=evt.repository.full_name,
        pr_number=pr.number,
        head_sha=pr.head.sha,
        base_sha=pr.base.sha,
        head_ref=pr.head.ref,
        base_ref=pr.base.ref,
        head_repo=pr.head.repo.full_name,
        author=pr.user.login,
        action=evt.action,
        rerun=evt.action == "reopened",
    )

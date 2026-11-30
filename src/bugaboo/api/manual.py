"""Manual run trigger (``POST /runs``, used by ``bb run``).

Build plan: "Functional specification" (Triggers: ``pw run --pr N`` for manual). Resolves the
PR on the forge (read-only), then opens and queues the run through the same ``Intake`` path a
webhook uses, so dedupe by head SHA and tracing behave identically.
"""

from __future__ import annotations

import uuid

from pydantic import BaseModel, Field, model_validator

from bugaboo.api.intake import Intake, Reply, WebhookAck
from bugaboo.api.store import NewRun
from bugaboo.config import Settings
from bugaboo.forge.client import ForgeNotFoundError, ForgeReader, PullRequest


class ManualRun(BaseModel):
    pr_number: int | None = Field(default=None, gt=0)
    scenario: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{1,40}$")
    repo: str | None = Field(default=None, pattern=r"^[\w.-]+/[\w.-]+$", max_length=200)
    force: bool = False  # run this head again even if it already has a finished run

    @model_validator(mode="after")
    def _one_of(self) -> ManualRun:
        if (self.pr_number is None) == (self.scenario is None):
            raise ValueError("give exactly one of pr_number or scenario")
        return self


async def _resolve(body: ManualRun, repo: str, forge: ForgeReader) -> PullRequest | None:
    if body.pr_number is not None:
        try:
            return await forge.get_pull(repo, body.pr_number)
        except ForgeNotFoundError:
            return None
    prefix = f"scenario/{body.scenario}-"
    for pr in await forge.list_open_pulls(repo):
        if pr.head_ref.startswith(prefix) or pr.head_ref == f"scenario/{body.scenario}":
            return pr
    return None


async def open_manual_run(
    body: ManualRun, cfg: Settings, forge: ForgeReader, intake: Intake
) -> Reply:
    repo = body.repo or f"{cfg.gitea_repo_owner}/{cfg.gitea_repo_name}"
    pr = await _resolve(body, repo, forge)
    if pr is None:
        return 404, WebhookAck(status="rejected", reason="pr_not_found")
    if pr.state != "open":
        return 409, WebhookAck(status="rejected", reason="pr_not_open")
    new = NewRun(
        repo=repo,
        pr_number=pr.number,
        head_sha=pr.head_sha,
        base_sha=pr.base_sha,
        head_ref=pr.head_ref,
        base_ref=pr.base_ref,
        head_repo=pr.head_repo,
        author=pr.author,
        action="manual",
        rerun=body.force,
    )
    return await intake.open_and_queue(f"manual-{uuid.uuid4()}", "manual", new)

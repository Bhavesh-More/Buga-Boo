"""``POST /gateway/actions``: the worker's only way to cause a side effect.

Build plan: "Technical architecture" (Tool Gateway) and "Injection-proof control flow". The
request is HMAC-signed by the worker. The rule context (action plan, PR branch, protected
branches) is built here from the run store and trusted code, never from the request: a caller
can only propose actions for a run that exists, at that run's head SHA.
"""

from __future__ import annotations

import hmac

from fastapi import FastAPI, HTTPException, Request
from pydantic import ValidationError

from bugaboo.api.store import Run, RunStore
from bugaboo.config import LargePR, Settings
from bugaboo.forge.client import ForgeError, ForgeReader
from bugaboo.gateway.actions import ActionProposal, GateContext
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.gateway.gateway import Gateway, GatewayResult
from bugaboo.gateway.risk import LARGE_PR_LINES
from bugaboo.pipeline.diffstat import DiffError, parse_diff
from bugaboo.pipeline.policyfile import RepoPolicy, read_policy_at_base
from bugaboo.pipeline.trigger import action_plan

MAX_BODY = 300_000


async def untrusted_text(forge: ForgeReader, run: Run, bot: str) -> tuple[str, ...]:
    """PR title, body and every human comment, fetched here (never taken from the caller)."""
    pr = await forge.get_pull(run.repo, run.pr_number)
    comments = await forge.list_comments(run.repo, run.pr_number)
    return (pr.title, pr.body, *(body for author, body in comments if author != bot))


async def pr_lines_changed(forge: ForgeReader, run: Run) -> int:
    """Changed lines of the PR, read from the forge here (never taken from the caller)."""
    try:
        stat = parse_diff(await forge.get_diff(run.repo, run.pr_number))
    except DiffError:
        return 0
    return stat.lines_added + stat.lines_removed


def context_for(  # noqa: PLR0917 - one value per input of the rule context
    run: Run,
    cfg: Settings,
    untrusted: tuple[str, ...] = (),
    policy: RepoPolicy | None = None,
    approval: tuple[str, str, str] = ("", "", ""),
    pr_lines: int = 0,
) -> GateContext:
    """``approval`` = (approved head, approved diff sha256, problem): built here, never sent."""
    policy = policy or RepoPolicy()
    bots = frozenset(b.strip() for b in cfg.dependency_bots.split(",") if b.strip())
    return GateContext(
        untrusted=untrusted,
        # A PR over the large-PR size may be fixed with a larger diff; a repo policy can still
        # only lower the cap (tighten-only, P-006 spirit).
        max_diff_lines=policy.diff_line_cap(
            cfg.large_pr_diff_lines
            if pr_lines > LARGE_PR_LINES and cfg.large_pr_mode is LargePR.FIX
            else cfg.max_diff_lines
        ),
        auto_push_max_risk=policy.auto_push_max_risk,
        policy_protected=policy.protected_paths,
        policy_risky=policy.risky_paths,
        plan=action_plan("pull_request"),
        pr_head_ref=run.head_ref,
        pr_author=run.author,
        is_fork=run.head_repo != run.repo,
        dependency_bots=bots,
        protected_branches=frozenset({"main", "master", run.base_ref}),
        approved_head=approval[0],
        approved_diff_sha256=approval[1],
        approval_problem=approval[2],
    )


async def _approval(request: Request, run: Run, gateway: Gateway) -> tuple[str, str, str]:
    """The recorded approval for this run, with the approver's permission re-checked now."""
    granted = await gateway.intents.approval_for(run.run_id)
    if granted is None:
        return "", "", ""
    try:
        still = await request.app.state.can_write(run.repo, granted.approver)
    except ForgeError:
        still = False
    problem = "" if still else f"approver {granted.approver} no longer has write permission"
    return granted.head_sha, granted.diff_sha256, problem


def register_gateway_routes(app: FastAPI, cfg: Settings) -> None:
    @app.post("/gateway/actions", response_model=GatewayResult)
    async def gateway_actions(request: Request) -> GatewayResult:
        body = await request.body()
        if len(body) > MAX_BODY:
            raise HTTPException(status_code=413, detail="proposal too large")
        expected = sign(cfg.gateway_secret.get_secret_value(), body)
        if not hmac.compare_digest(expected, request.headers.get(SIGNATURE_HEADER, "")):
            raise HTTPException(status_code=401, detail="bad gateway signature")
        try:
            proposal = ActionProposal.model_validate_json(body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="invalid proposal") from exc
        store: RunStore = request.app.state.store
        run = await store.get(proposal.run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="unknown run")
        if (proposal.repo, proposal.pr_number) != (run.repo, run.pr_number):
            raise HTTPException(status_code=409, detail="proposal does not match the run's PR")
        if proposal.head_sha != run.head_sha:
            raise HTTPException(status_code=409, detail="proposal is not for the run's head SHA")
        gateway: Gateway = request.app.state.gateway
        if (
            proposal.target_sha
            and proposal.target_sha != run.head_sha
            and proposal.target_sha not in await gateway.pushed_commits(run.run_id)
        ):
            raise HTTPException(status_code=409, detail="status target is not this run's commit")
        try:
            untrusted = await untrusted_text(request.app.state.forge, run, cfg.gitea_bot_user)
            policy = (
                await read_policy_at_base(request.app.state.forge, run.repo, run.base_sha)
            ).policy
        except ForgeError as exc:
            # Fail closed: without the PR text the taint rule cannot run, so nothing is allowed.
            raise HTTPException(
                status_code=503, detail="could not read the PR for taint checks"
            ) from exc
        approval = ("", "", "")
        if proposal.needs_approval:
            approval = await _approval(request, run, gateway)
        pr_lines = await pr_lines_changed(request.app.state.forge, run)
        ctx = context_for(run, cfg, untrusted, policy, approval, pr_lines)
        return await gateway.submit(proposal, ctx)

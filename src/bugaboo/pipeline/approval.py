"""The approval step (C24), only for NEEDS_APPROVAL runs with a verified fix.

Build plan: "Durable execution and approvals" (``interrupt()`` implements NEEDS_APPROVAL, the
checkpointer gives durable execution, idempotency keys keep a retried run from double-pushing)
and the Approval row ("needs a `/patchwarden approve <run-id>` comment from a user whose forge
permission is checked through the API, not inferred from text. No approval within the timeout
means no action").

First pass: the push is proposed with ``needs_approval``; the gateway parks it as
APPROVAL_WAIT, and the graph is interrupted (state checkpointed). When the API has recorded a
valid approval it queues a resume; LangGraph re-runs this node, the identical proposal (same
idempotency key) now passes RISK_HIGH for that exact head and diff, and it is pushed once.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any

from langgraph.types import interrupt

from bugaboo.config import Mode
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.intents import IntentStatus
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.evidence import render_comment, status_for
from bugaboo.pipeline.gate_act import denial_outcome, push_proposal
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RunState
from bugaboo.proof.writer import build_bundle, write_bundle


async def _post(deps: Deps, proposal: ActionProposal) -> None:
    assert deps.gateway is not None
    await deps.gateway.submit(proposal)


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    if (
        state.outcome is not Outcome.NEEDS_APPROVAL
        or not state.contract_passed
        or not state.candidate_diffs
        or deps.gateway is None
    ):
        return {}
    proposal = push_proposal(state).model_copy(update={"needs_approval": True})
    result = await deps.gateway.submit(proposal)
    pushed = (result.result or {}).get("commit")
    if not pushed:
        if result.intent.status is not IntentStatus.APPROVAL_WAIT:  # denied outright
            rules = [d.rule for d in result.decisions if d.rule]
            await trace.emit("approval_unavailable", "agent", {"rules": [r.value for r in rules]})
            return denial_outcome(rules)
        diff_sha = hashlib.sha256(state.candidate_diffs[0].encode()).hexdigest()
        await trace.emit(
            "approval_requested",
            "agent",
            {
                "intent_id": result.intent.intent_id,
                "head_sha": state.ref.head_sha,
                "diff_sha256": diff_sha,
            },
        )
    # First pass: raises and the run waits (checkpointed). After a resume: returns the approval.
    decision: dict[str, Any] = interrupt(
        {"run_id": state.ref.run_id, "intent_id": result.intent.intent_id}
    )
    approver = str(decision.get("approver", ""))
    if not pushed:  # resumed, but the gateway still refused (head moved, kill, permission lost)
        rules = [d.rule for d in result.decisions if d.rule]
        await trace.emit(
            "approval_not_applied",
            "agent",
            {"approver": approver, "rules": [r.value for r in rules]},
        )
        return {**denial_outcome(rules), "approved_by": approver}
    await trace.emit("approved_push", "agent", {"approver": approver, "commit": str(pushed)})
    done = state.model_copy(update={"pushed_commit": str(pushed), "approved_by": approver})
    outcome, detail = (
        Outcome.FIXED_PUSHED,
        f"pushed {str(pushed)[:12]} after approval by {approver}",
    )
    event = await trace.emit("outcome", "agent", {"outcome": outcome.value, "detail": detail})
    bundle = build_bundle(done, outcome, event.hash)
    path = await asyncio.to_thread(write_bundle, bundle, deps.settings.proof_dir)
    await trace.emit(
        "proof_bundle", "agent", {"bundle_sha256": bundle.bundle_sha256, "file": path.name}
    )
    base: dict[str, Any] = {
        "run_id": state.ref.run_id,
        "repo": state.ref.repo,
        "pr_number": state.ref.pr_number,
        "head_sha": state.ref.head_sha,
    }
    body = render_comment(
        done.model_copy(update={"proof_sha256": bundle.bundle_sha256}),
        outcome,
        detail,
        event.hash,
        state.contract_rows or None,
        replayed=deps.settings.bb_mode is Mode.REPLAY and state.tokens_used > 0,
        fmt=deps.settings.report_format,
    )
    await _post(deps, ActionProposal(kind=ActionKind.POST_COMMENT, body=body, **base))
    commit_state, description = status_for(outcome, state)
    await _post(
        deps,
        ActionProposal(
            kind=ActionKind.SET_STATUS,
            state=commit_state,
            description=description,
            target_sha=str(pushed),
            **base,
        ),
    )
    return {
        "outcome": outcome,
        "detail": detail,
        "pushed_commit": str(pushed),
        "approved_by": approver,
        "proof_sha256": bundle.bundle_sha256,
    }

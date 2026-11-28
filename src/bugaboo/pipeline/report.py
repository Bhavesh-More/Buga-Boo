"""Stage 9, report: decide the terminal outcome, record it, and tell the PR. Every run ends here.

Build plan: "Run lifecycle" step 9 (evidence comment, commit status, trace closed and chained)
and "Refusal codes". Comment and status go through the gateway like every other side effect;
a failure to post is traced but never changes the outcome. The proof bundle lands in C30.
"""

from __future__ import annotations

from typing import Any

from bugaboo.forge.client import ForgeError
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.rules import Verdict
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.evidence import render, status_for
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import REFUSAL_ACTION, Outcome, RunState


def final_outcome(state: RunState) -> tuple[Outcome, str]:
    """The outcome decided by an earlier stage; a gateway push makes it FIXED_PUSHED."""
    if state.outcome is not None:
        return state.outcome, state.detail
    if state.pushed_commit:
        n = len(state.failing_test_ids)
        return Outcome.FIXED_PUSHED, f"pushed {state.pushed_commit[:12]}: {n} failing test(s) fixed"
    if state.not_implemented:
        missing = ", ".join(dict.fromkeys(state.not_implemented))
        return Outcome.REVIEW_ONLY, f"no fix proposed: stages not implemented yet ({missing})"
    return Outcome.REVIEW_ONLY, "no fix proposed"


async def _post(deps: Deps, trace: RunTrace, proposal: ActionProposal) -> None:
    assert deps.gateway is not None
    try:
        result = await deps.gateway.submit(proposal)
    except ForgeError as exc:
        await trace.emit(
            "report_post_failed", "agent", {"kind": proposal.kind.value, "error": str(exc)[:200]}
        )
        return
    if result.verdict is Verdict.DENY or result.error:
        await trace.emit(
            "report_post_failed",
            "agent",
            {"kind": proposal.kind.value, "error": result.error or "denied"},
        )


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    outcome, detail = final_outcome(state)
    data: dict[str, Any] = {"outcome": outcome.value, "detail": detail}
    if state.refusal is not None:
        action = REFUSAL_ACTION[state.refusal]
        data.update(refusal=state.refusal.value, who_must_act=action.who, what=action.what)
    event = await trace.emit("outcome", "agent", data)
    if deps.gateway is not None:
        ref = state.ref
        base: dict[str, Any] = {
            "run_id": ref.run_id,
            "repo": ref.repo,
            "pr_number": ref.pr_number,
            "head_sha": ref.head_sha,
        }
        contract = _contract_from_trace(state)
        body = render(
            state.model_copy(update={"detail": detail}), outcome, detail, event.hash, contract
        )
        await _post(deps, trace, ActionProposal(kind=ActionKind.POST_COMMENT, body=body, **base))
        commit_state, description = status_for(outcome)
        target = state.pushed_commit if outcome is Outcome.FIXED_PUSHED else ref.head_sha
        await _post(
            deps,
            trace,
            ActionProposal(
                kind=ActionKind.SET_STATUS,
                state=commit_state,
                description=description,
                target_sha=target,
                **base,
            ),
        )
    return {"outcome": outcome, "detail": detail}


def _contract_from_trace(state: RunState) -> list[dict[str, str | None]] | None:
    """Contract rows for the comment, when a contract was checked (kept in state by select)."""
    return state.contract_rows or None

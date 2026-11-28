"""Stage 9, report: decide the terminal outcome and record it. Every run ends here.

Build plan: "Run lifecycle" step 9 and "Refusal codes" (each names who must act). The
evidence comment, commit status and proof bundle land in C12 and C30.
"""

from __future__ import annotations

from typing import Any

from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import REFUSAL_ACTION, Outcome, RunState


def final_outcome(state: RunState) -> tuple[Outcome, str]:
    """The outcome decided by an earlier stage, or the safest non-acting one."""
    if state.outcome is not None:
        return state.outcome, state.detail
    if state.not_implemented:
        # Interim (until C12): no stage produced a verified fix, so nothing may be pushed.
        missing = ", ".join(dict.fromkeys(state.not_implemented))
        return Outcome.REVIEW_ONLY, f"no fix proposed: stages not implemented yet ({missing})"
    return Outcome.REVIEW_ONLY, "no fix proposed"


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    outcome, detail = final_outcome(state)
    data: dict[str, Any] = {"outcome": outcome.value, "detail": detail}
    if state.refusal is not None:
        action = REFUSAL_ACTION[state.refusal]
        data.update(refusal=state.refusal.value, who_must_act=action.who, what=action.what)
    await trace.emit("outcome", "agent", data)
    return {"outcome": outcome, "detail": detail}

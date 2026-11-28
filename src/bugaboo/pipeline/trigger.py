"""Stage 1, trigger: open the run, set budgets, and fix the allowed actions for this event type
*before* any untrusted PR text is read.

Build plan: "Run lifecycle" step 1 and "Injection-proof control flow" (v2 technique 9).
"""

from __future__ import annotations

from typing import Any

from bugaboo.gateway.actions import ActionKind, ActionPlan
from bugaboo.gateway.budget import BudgetLimits
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import RunState

# Fixed per event type. Nothing a PR says can add to this set.
PLANS: dict[str, frozenset[ActionKind]] = {
    "pull_request": frozenset(
        {
            ActionKind.PUSH_COMMIT,
            ActionKind.POST_COMMENT,
            ActionKind.SET_STATUS,
            ActionKind.ADD_LABEL,
        }
    ),
}


def action_plan(event_type: str) -> ActionPlan:
    return ActionPlan(event_type=event_type, allowed=PLANS.get(event_type, frozenset()))


def budgets(deps: Deps) -> BudgetLimits:
    s = deps.settings
    return BudgetLimits(
        tokens=s.budget_tokens_per_run,
        usd=s.budget_usd_per_run,
        attempts=s.max_attempts,
        wall_time_s=s.max_wall_time_s,
        diff_lines=s.max_diff_lines,
    )


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    plan = action_plan("pull_request")
    limits = budgets(deps)
    await trace.emit(
        "action_plan",
        "agent",
        {"event_type": plan.event_type, "allowed": sorted(a.value for a in plan.allowed)},
    )
    await trace.emit("budgets", "agent", limits.model_dump())
    return {"plan": plan, "budgets": limits}

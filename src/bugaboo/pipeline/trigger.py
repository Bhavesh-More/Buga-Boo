"""Stage: trigger. Dedupe the event, open the run, set budgets, fix the action plan.

Build plan: "Run lifecycle" step 1, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C07)")

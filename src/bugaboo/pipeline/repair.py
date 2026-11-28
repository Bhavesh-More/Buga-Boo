"""Stage: repair. One candidate; on contract failure fan out to 3 in separate worktrees.

Build plan: "Run lifecycle" step 6, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C10)")

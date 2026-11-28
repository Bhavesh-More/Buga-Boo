"""Stage: localize. Stack frames meet changed files; the LLM narrows file, function, lines.

Build plan: "Run lifecycle" step 5, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C09)")

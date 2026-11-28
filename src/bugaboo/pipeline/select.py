"""Stage: select. Dedupe, fail-to-pass, targeted regression, full suite, tamper check. Tests decide.

Build plan: "Run lifecycle" step 7, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C12)")

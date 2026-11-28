"""Stage: ingest. Quarantined reader turns untrusted PR text into typed facts only.

Build plan: "Run lifecycle" step 2, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C14)")

"""Stage: gate_act. Policy check, then two-phase intents with idempotency keys via the gateway.

Build plan: "Run lifecycle" step 8, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.state import RunState


async def run(state: RunState) -> RunState:
    """Advance ``state`` through this stage and emit trace events. Never performs side effects."""
    raise NotImplementedError("TODO(C11)")

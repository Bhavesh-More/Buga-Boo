"""Stage: gate_act. Policy check, then two-phase intents with idempotency keys via the gateway.

Build plan: "Run lifecycle" step 8, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.stage import StageBody, not_implemented
from bugaboo.pipeline.state import Stage

# TODO(C11): replace with the real stage. Until then the trace records it as not implemented.
run: StageBody = not_implemented(Stage.GATE_ACT, "C11")

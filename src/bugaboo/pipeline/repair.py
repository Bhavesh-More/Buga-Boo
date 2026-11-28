"""Stage: repair. One candidate; on contract failure fan out to 3 in separate worktrees.

Build plan: "Run lifecycle" step 6, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.stage import StageBody, not_implemented
from bugaboo.pipeline.state import Stage

# TODO(C10): replace with the real stage. Until then the trace records it as not implemented.
run: StageBody = not_implemented(Stage.REPAIR, "C10")

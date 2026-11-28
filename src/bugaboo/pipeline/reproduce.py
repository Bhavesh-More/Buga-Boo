"""Stage: reproduce. Run failing tests in the sandbox, rerun for flakes, hash-freeze test files.

Build plan: "Run lifecycle" step 4, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.stage import StageBody, not_implemented
from bugaboo.pipeline.state import Stage

# TODO(C08): replace with the real stage. Until then the trace records it as not implemented.
run: StageBody = not_implemented(Stage.REPRODUCE, "C08")

"""Stage: localize. Stack frames meet changed files; the LLM narrows file, function, lines.

Build plan: "Run lifecycle" step 5, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.stage import StageBody, not_implemented
from bugaboo.pipeline.state import Stage

# TODO(C09): replace with the real stage. Until then the trace records it as not implemented.
run: StageBody = not_implemented(Stage.LOCALIZE, "C09")

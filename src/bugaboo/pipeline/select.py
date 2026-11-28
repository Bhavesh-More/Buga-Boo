"""Stage: select. Dedupe, fail-to-pass, targeted regression, full suite, tamper check. Tests decide.

Build plan: "Run lifecycle" step 7, "How Bugaboo solves a PR (v2)".
"""

from __future__ import annotations

from bugaboo.pipeline.stage import StageBody, not_implemented
from bugaboo.pipeline.state import Stage

# TODO(C12): replace with the real stage. Until then the trace records it as not implemented.
run: StageBody = not_implemented(Stage.SELECT, "C12")

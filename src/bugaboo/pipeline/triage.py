"""Stage 3, triage: deterministic size rules pick fix mode or review-only.

Build plan: "Run lifecycle" step 3 and "Large PRs" (over 400 changed lines). Path-based risk
levels and policy read at base (``NEEDS_APPROVAL``) land in C18.
"""

from __future__ import annotations

from typing import Any

from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.quarantine import blocking
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, RefusalCode, RunState

MAX_REVIEWABLE_LINES = 400


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    facts = state.facts
    if facts is None:  # ingest always sets facts or an outcome; guard anyway
        return {"outcome": Outcome.INPUT_INVALID, "detail": "no PR facts"}
    hostile = blocking(state.findings)
    if hostile:
        where = sorted({f"{f.source.value}:{f.line}" for f in hostile})
        kinds = sorted({f.category.value for f in hostile})
        await trace.emit(
            "triage", "agent", {"mode": "refused", "reason": "injection", "categories": kinds}
        )
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.INJECTION_BLOCKED,
            "detail": (
                f"the PR text tries to steer the agent ({', '.join(kinds)} at {', '.join(where)})"
            ),
        }
    if facts.lines_changed > MAX_REVIEWABLE_LINES:
        reason = f"{facts.lines_changed} changed lines > {MAX_REVIEWABLE_LINES}"
        await trace.emit("triage", "agent", {"mode": Mode.REVIEW_ONLY.value, "reason": reason})
        return {"mode": Mode.REVIEW_ONLY, "outcome": Outcome.REVIEW_ONLY, "detail": reason}
    await trace.emit(
        "triage", "agent", {"mode": Mode.FIX.value, "lines_changed": facts.lines_changed}
    )
    return {"mode": Mode.FIX}

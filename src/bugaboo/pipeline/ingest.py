"""Stage 2, ingest: fetch the PR and its diff (read-only, no token) and derive typed facts in code.

Build plan: "Run lifecycle" step 2 and S11. The quarantined reader for PR title, body and
comments lands in C14; until then that text is fetched but never passed anywhere or traced.
"""

from __future__ import annotations

from typing import Any

from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import DiffError, parse_diff
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, PRFacts, RefusalCode, RunState


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    ref = state.ref
    pr = await deps.forge.get_pull(ref.repo, ref.pr_number)
    if pr.head_sha != ref.head_sha:
        await trace.emit(
            "head_moved", "agent", {"run_head": ref.head_sha, "forge_head": pr.head_sha}
        )
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.HEAD_MOVED,
            "detail": f"PR head is now {pr.head_sha[:12]}; a newer run handles it",
        }
    diff = await deps.forge.get_diff(ref.repo, ref.pr_number)
    try:
        stat = parse_diff(diff)
    except DiffError as exc:
        await trace.emit("input_invalid", "agent", {"reason": str(exc)})
        return {"outcome": Outcome.INPUT_INVALID, "detail": str(exc)}
    if stat.binary_files and len(stat.binary_files) == len(stat.files):
        await trace.emit("input_invalid", "agent", {"reason": "binary-only change"})
        return {"outcome": Outcome.INPUT_INVALID, "detail": "binary-only change"}
    facts = PRFacts(
        author=pr.author,
        is_fork=pr.is_fork,
        files=stat.files,
        binary_files=stat.binary_files,
        lines_added=stat.lines_added,
        lines_removed=stat.lines_removed,
    )
    await trace.emit(
        "pr_facts",
        "agent",
        {
            "files": list(facts.files),
            "lines_added": facts.lines_added,
            "lines_removed": facts.lines_removed,
            "is_fork": facts.is_fork,
            "untrusted_text": "withheld until the quarantined reader (C14)",
        },
    )
    return {"facts": facts, "diff": diff}

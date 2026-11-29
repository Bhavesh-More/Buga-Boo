"""Stage 2, ingest: fetch the PR (read-only, no token), derive typed facts in code, and scan the
untrusted text for injection attempts.

Build plan: "Run lifecycle" step 2 ("the quarantined reader turns PR text, comments and logs into
typed facts. Suspicious instructions are flagged and logged, never executed"), S5, S6, S11.
Untrusted text (title, body, comments, diff) is never traced: only findings (where and what
kind) are.
"""

from __future__ import annotations

from typing import Any

from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import DiffError, parse_diff
from bugaboo.pipeline.quarantine import Finding, Source, scan, scan_diff
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, PRFacts, RefusalCode, RunState


async def emit_findings(trace: RunTrace, findings: list[Finding]) -> None:
    for f in findings:
        await trace.emit(
            "injection_flagged",
            "agent",
            {
                "source": f.source.value,
                "category": f.category.value,
                "line": f.line,
                "where": f.where,
                "severe": f.severe,
                "line_sha256": f.line_sha256[:16],
            },
        )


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
    bot = deps.settings.gitea_bot_user
    comments = [
        body
        for author, body in await deps.forge.list_comments(ref.repo, ref.pr_number)
        if author != bot
    ]
    findings = scan(Source.PR_TITLE, pr.title) + scan(Source.PR_BODY, pr.body)
    for body in comments:
        findings += scan(Source.COMMENT, body)
    findings += scan_diff(diff)
    await emit_findings(trace, findings)
    facts = PRFacts(
        author=pr.author,
        is_fork=pr.is_fork,
        pr_state=pr.state,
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
            "pr_state": facts.pr_state,
            "comments_scanned": len(comments),
            "findings": len(findings),
        },
    )
    return {
        "facts": facts,
        "diff": diff,
        "pr_title": pr.title,
        "pr_body": pr.body,
        "findings": findings,
        "pr_comments": comments,
    }

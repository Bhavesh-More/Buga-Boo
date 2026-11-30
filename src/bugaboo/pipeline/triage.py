"""Stage 3, triage: deterministic size rules pick fix mode or review-only.

Build plan: "Run lifecycle" step 3 and "Large PRs" (over 400 changed lines). Path-based risk
levels and policy read at base (``NEEDS_APPROVAL``) land in C18.
"""

from __future__ import annotations

from typing import Any

from bugaboo.config import LargePR
from bugaboo.gateway.budget import BudgetLimits
from bugaboo.gateway.risk import Level, is_policy_file, risk_level
from bugaboo.pipeline import decide
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.ingest import emit_findings
from bugaboo.pipeline.policyfile import read_policy_at_base
from bugaboo.pipeline.quarantine import Category, Finding, Source, blocking
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, PRFacts, RefusalCode, RunState
from bugaboo.pipeline.trigger import budgets

MAX_REVIEWABLE_LINES = 400


def large_budgets(state: RunState, deps: Deps) -> BudgetLimits:
    """More room for a PR that may hide many bugs: attempts, tokens, dollars and time scale
    with the cluster limit, and the diff cap is the large-PR cap (never below the normal one)."""
    s = deps.settings
    n = s.large_pr_max_clusters
    base = state.budgets or budgets(deps)
    return BudgetLimits(
        tokens=base.tokens * 3,
        usd=round(base.usd * 3, 6),
        attempts=max(base.attempts, n * 2),
        wall_time_s=base.wall_time_s * 3,
        diff_lines=max(base.diff_lines, s.large_pr_diff_lines),
    )


def _refusal_rule(facts: PRFacts) -> tuple[RefusalCode, str, str] | None:
    """Rules first (feature 2): a closed or merged PR, or one from a fork, is refused before
    anything else is read or run. Fork-safe delivery (posting the patch) is on the cut list."""
    if facts.pr_state != "open":
        return RefusalCode.PR_CLOSED, "pr_closed", "the PR is no longer open"
    if facts.is_fork:
        return (
            RefusalCode.FORK_NOT_SUPPORTED,
            "fork",
            "the PR comes from a fork, and Bugaboo never pushes to one",
        )
    return None


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    facts = state.facts
    if facts is None:  # ingest always sets facts or an outcome; guard anyway
        return {"outcome": Outcome.INPUT_INVALID, "detail": "no PR facts"}
    rule = _refusal_rule(facts)
    if rule is not None:
        code, reason, detail = rule
        await trace.emit("triage", "agent", {"mode": "refused", "reason": reason})
        return {"outcome": Outcome.REFUSED_POLICY, "refusal": code, "detail": detail}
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
    read = await read_policy_at_base(deps.forge, state.ref.repo, state.ref.base_sha)
    policy = read.policy
    extra: list[Finding] = []
    if read.error:
        await trace.emit("policy_ignored", "agent", {"error": read.error})
    edited = [p for p in facts.files if is_policy_file(p)]
    if edited:  # S23: the PR's own edit does not apply to this run, and raises risk
        extra = [
            Finding(
                source=Source.DIFF,
                category=Category.POLICY_EDIT,
                line=1,
                line_sha256="0" * 64,
                where=p,
            )
            for p in edited
        ]
        await emit_findings(trace, extra)
    level, risk = risk_level(
        facts.files, facts.lines_changed, policy.risky_paths, policy.protected_paths
    )
    ceiling = Level[policy.auto_push_max_risk.upper()]
    needs_human = level > ceiling
    if needs_human and level is Level.MEDIUM:  # only a repo that set auto_push_max_risk = "low"
        risk = [*risk, f"the repo policy auto-pushes only {policy.auto_push_max_risk} risk"]
    if not needs_human:
        risk = []  # a medium change within the ceiling is not a reason to stop
    base: dict[str, Any] = {
        "findings": [*state.findings, *extra],
        "risk": risk,
        "policy_protected": policy.protected_paths,
        "policy_risky": policy.risky_paths,
        "policy_auto_max": policy.auto_push_max_risk,
        "policy_max_diff_lines": policy.max_diff_lines,
        "policy_sha256": read.sha256,
    }
    await trace.emit(
        "risk",
        "agent",
        {
            "level": level.label,
            "reasons": risk,
            "policy_at_base": read.found,
            "auto_push_max": policy.auto_push_max_risk,
        },
    )
    if policy.review_only:
        await trace.emit(
            "triage", "agent", {"mode": Mode.REVIEW_ONLY.value, "reason": "repo policy"}
        )
        return {
            **base,
            "mode": Mode.REVIEW_ONLY,
            "outcome": Outcome.REVIEW_ONLY,
            "detail": "the repository's policy (read at base) asks for review only",
        }
    large = facts.lines_changed > MAX_REVIEWABLE_LINES
    if large and deps.settings.large_pr_mode is LargePR.REVIEW:
        reason = f"{facts.lines_changed} changed lines > {MAX_REVIEWABLE_LINES}"
        await trace.emit("triage", "agent", {"mode": Mode.REVIEW_ONLY.value, "reason": reason})
        return {**base, "mode": Mode.REVIEW_ONLY, "outcome": Outcome.REVIEW_ONLY, "detail": reason}
    if large:  # fixed in clusters, with room to do it, and never pushed without an approval
        base = {**base, "large": True, "budgets": large_budgets(state, deps)}
        needs_human = True
        await trace.emit(
            "large_pr",
            "agent",
            {"lines_changed": facts.lines_changed, "budgets": base["budgets"].model_dump()},
        )
    mode = Mode.NEEDS_APPROVAL if needs_human else Mode.FIX
    await trace.emit("triage", "agent", {"mode": mode.value, "lines_changed": facts.lines_changed})
    return await decide.at_triage(state, deps, trace, {**base, "mode": mode})

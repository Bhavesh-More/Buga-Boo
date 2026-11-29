"""Stage 8, gate and act: propose the verified fix to the gateway, which decides and executes.

Build plan: "Run lifecycle" step 8 (policy check, then two-phase intents with idempotency keys)
and WOW feature 2. The worker cannot write to the forge itself; it can only propose. A push is
proposed only for a candidate that passed the verification contract (stage 7, C12).
"""

from __future__ import annotations

from typing import Any

from bugaboo.core.caution import Caution
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.risk import Level, risk_level
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline import decide
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import parse_diff
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, RefusalCode, RunState


def commit_message(state: RunState) -> str:
    """A descriptive, trusted commit message: scope, what changed, which tests it fixes, proof.

    Built from run data only (file paths, test IDs, counts); no model or PR text, so nothing
    in it can steer a reader or trigger a bot. Capped well under the gateway's limit.
    """
    ref = state.ref
    n = len(state.failing_test_ids)
    stat = parse_diff(state.candidate_diffs[0]) if state.candidate_diffs else None
    files = list(stat.files) if stat else []
    scope = files[0].rsplit("/", 1)[-1].removesuffix(".py") if files else ""
    top = state.localization[0] if state.localization else None
    target = f"{top.function}()" if top and top.function and top.file in files else "the bug"
    subject = f"fix{f'({scope})' if scope else ''}: correct {target} so {n} failing test"
    subject += "s pass" if n != 1 else " passes"
    lines = [subject[:72], ""]
    if stat:
        lines.append(f"Changed: {', '.join(files[:5])} (+{stat.lines_added} -{stat.lines_removed})")
    if state.failing_test_ids:
        lines += ["", "Failing before, passing now:"]
        lines += [f"- {t}" for t in state.failing_test_ids[:10]]
    checks = sum(1 for c in state.contract_rows if c.get("verdict") == "ALLOW")
    lines += [
        "",
        f"Verified by Bugaboo run {ref.run_id}: {checks}/{len(state.contract_rows)} contract",
        "checks pass, no other test broke, no test file changed, and the failing tests fail",
        "again when this change is reverted.",
    ]
    # How the gateway recognises its own push after a restart (see Gateway.reconcile): it must
    # survive the length cap, so the body is cut first.
    trailer = f"Bugaboo-Run: {ref.run_id}"
    return "\n".join(lines)[: 1900 - len(trailer) - 2] + "\n\n" + trailer


def push_proposal(state: RunState) -> ActionProposal:
    ref = state.ref
    message = commit_message(state)
    return ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id=ref.run_id,
        repo=ref.repo,
        pr_number=ref.pr_number,
        head_sha=ref.head_sha,
        branch=ref.head_ref,
        diff=state.candidate_diffs[0],
        commit_message=message,
    )


KILL_RULES = frozenset({RuleId.KILL_PAUSED, RuleId.KILL_STOPPED, RuleId.KILL_REVOKED})
INJECTION_RULES = frozenset({RuleId.TAINTED_ARG, RuleId.TEXT_MENTION, RuleId.TEXT_INTERNAL})
BUDGET_RULES = frozenset(
    {RuleId.BUDGET_DIFF_LINES, RuleId.BUDGET_TOKENS, RuleId.BUDGET_USD, RuleId.BUDGET_ATTEMPTS}
)


def denial_outcome(rules: list[RuleId]) -> dict[str, Any]:
    """A gateway denial of the push, as an outcome with the refusal code that names its cause
    (and so who must act). The most specific cause wins."""
    found = set(rules)
    detail = f"gateway denied the push ({', '.join(r.value for r in rules)})"
    if found & KILL_RULES:
        return {"outcome": Outcome.KILLED, "detail": "stopped by the kill switch before the push"}
    if RuleId.HEAD_MOVED in found:
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.HEAD_MOVED,
            "detail": detail,
        }
    if found & INJECTION_RULES:
        code = RefusalCode.INJECTION_BLOCKED
        return {"outcome": Outcome.REFUSED_POLICY, "refusal": code, "detail": detail}
    if found & BUDGET_RULES:
        return {"outcome": Outcome.GAVE_UP_BUDGET, "refusal": RefusalCode.BUDGET, "detail": detail}
    if found == {RuleId.RISK_HIGH}:
        return {"outcome": Outcome.NEEDS_APPROVAL, "detail": "the fix touches a high-risk path"}
    return {
        "outcome": Outcome.REFUSED_POLICY,
        "refusal": RefusalCode.PROTECTED_PATH,
        "detail": detail,
    }


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    if not state.contract_passed or not state.candidate_diffs:
        await trace.emit("gate_waiting", "agent", {"reason": "no verified candidate to propose"})
        return {}
    stat = parse_diff(state.candidate_diffs[0])
    level, risky = risk_level(
        stat.touched, stat.lines_added + stat.lines_removed, state.policy_risky
    )
    if level <= Level[state.policy_auto_max.upper()]:
        risky = []  # within the repo's ceiling (medium by default): no reason to wait
    rules = (
        Caution.NEEDS_APPROVAL if (state.mode is Mode.NEEDS_APPROVAL or risky) else state.caution
    )
    final, decider_reasons = await decide.at_gate(state, deps, trace, rules)
    if final >= Caution.NEEDS_APPROVAL:
        why = [*state.decider_reasons, *decider_reasons]
        reasons = risky or state.risk or why
        await trace.emit("approval_needed", "agent", {"reasons": reasons})
        return {
            "caution": final,
            "decider_reasons": why,
            "outcome": Outcome.NEEDS_APPROVAL,
            "detail": f"verified fix needs a maintainer's approval ({'; '.join(reasons[:3])})",
        }
    if deps.gateway is None:
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.INFRA,
            "detail": "gate: no gateway configured",
        }
    result = await deps.gateway.submit(push_proposal(state))
    if result.verdict is Verdict.DENY:
        return denial_outcome([d.rule for d in result.decisions if d.rule])
    if result.error:
        moved = "HeadMovedError" in result.error
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.HEAD_MOVED if moved else RefusalCode.INFRA,
            "detail": f"push failed: {result.error}",
        }
    commit = (result.result or {}).get("commit")
    return {"pushed_commit": commit}

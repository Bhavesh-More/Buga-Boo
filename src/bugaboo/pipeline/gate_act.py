"""Stage 8, gate and act: propose the verified fix to the gateway, which decides and executes.

Build plan: "Run lifecycle" step 8 (policy check, then two-phase intents with idempotency keys)
and WOW feature 2. The worker cannot write to the forge itself; it can only propose. A push is
proposed only for a candidate that passed the verification contract (stage 7, C12).
"""

from __future__ import annotations

from typing import Any

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.risk import risk_reasons
from bugaboo.gateway.rules import Verdict
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import parse_diff
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, RefusalCode, RunState


def push_proposal(state: RunState) -> ActionProposal:
    ref = state.ref
    n = len(state.failing_test_ids)
    message = (
        f"fix: make {n} failing test{'s' if n != 1 else ''} pass\n\n"
        f"Verified by Bugaboo run {ref.run_id}: the failing tests now pass, no other test\n"
        "broke, and no test file was changed."
    )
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


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    if not state.contract_passed or not state.candidate_diffs:
        await trace.emit("gate_waiting", "agent", {"reason": "no verified candidate to propose"})
        return {}
    paths = parse_diff(state.candidate_diffs[0]).touched
    risky = risk_reasons(paths, 0, state.policy_risky)
    if state.mode is Mode.NEEDS_APPROVAL or risky:
        reasons = risky or state.risk
        await trace.emit("approval_needed", "agent", {"reasons": reasons})
        return {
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
        rules = [d.rule.value for d in result.decisions if d.rule]
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.PROTECTED_PATH,
            "detail": f"gateway denied the push ({', '.join(rules)})",
        }
    if result.error:
        moved = "HeadMovedError" in result.error
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.HEAD_MOVED if moved else RefusalCode.INFRA,
            "detail": f"push failed: {result.error}",
        }
    commit = (result.result or {}).get("commit")
    return {"pushed_commit": commit}

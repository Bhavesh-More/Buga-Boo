"""Stage 7, prune and select: tests decide. Runs the full suite on the candidate and checks the
verification contract; only a candidate that passes every condition may be proposed.

Build plan: "Run lifecycle" step 7, WOW feature 1, v2 technique 4 ("tests, not the model,
choose the patch"). With one candidate (C23 adds three), select = verify.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.tamper import (
    collect_test_files,
    hash_test_files,
    is_test_path,
    tamper_reasons,
)
from bugaboo.pipeline.contract import ContractInput, TestRun, check_contract, passed
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.diffstat import DiffError, parse_diff
from bugaboo.pipeline.revert import RevertError, revert_check, revert_decision
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Candidate, Outcome, RefusalCode, RunState
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import parse_report
from bugaboo.sandbox.runner import SandboxRunner

LINT_SELECT = "E9,F"  # syntax errors and pyflakes: real defects, not style
POLICY_RULES = frozenset({RuleId.CONTRACT_SCOPE, RuleId.CONTRACT_TAMPER})


def changed_py(diff: str) -> tuple[str, ...]:
    try:
        files = parse_diff(diff).files
    except DiffError:
        return ()
    return tuple(f for f in files if f.endswith(".py") and not is_test_path(f))


def _diff_lines(diff: str) -> int:
    try:
        stat = parse_diff(diff)
    except DiffError:
        return 0
    return stat.lines_added + stat.lines_removed


def _count_lint(stdout: str) -> int:
    start = stdout.find("[")
    if start < 0:
        return 0
    try:
        return len(json.loads(stdout[start : stdout.rindex("]") + 1]))
    except ValueError:
        return 0


async def lint_errors(sandbox: SandboxRunner, ws: Path, files: tuple[str, ...], run_id: str) -> int:
    if not files:
        return 0
    argv = (
        "ruff",
        "check",
        "--no-cache",
        "--output-format",
        "json",
        "--select",
        LINT_SELECT,
        *files,
    )
    result = await sandbox.run(ws, argv, run_id=run_id)
    return _count_lint(result.stdout_tail)


async def _revert(
    state: RunState,
    deps: Deps,
    trace: RunTrace,
    *,
    ws: Path,
    diff: str,
    rows: list[dict[str, str | None]],
    after_passed: list[str],
) -> dict[str, Any]:
    """The contract passed: the revert check decides whether the tests actually prove the fix."""
    assert deps.sandbox is not None
    f2p = tuple(state.failing_test_ids)
    try:
        result = await revert_check(deps.sandbox, ws, diff, f2p, state.ref.run_id)
    except RevertError as exc:
        await trace.emit("revert_check", "agent", {"error": str(exc)[:200]})
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.INFRA,
            "detail": f"revert check could not run: {exc}",
        }
    decision = revert_decision(result)
    rows = [
        *rows,
        {
            "rule": RuleId.CONTRACT_REVERT.value,
            "verdict": decision.verdict.value,
            "reason": decision.reason,
        },
    ]
    await trace.emit(
        "revert_check",
        "agent",
        {
            "passed": result.ok,
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
            "still_passing": list(result.still_passing),
            "unexercised": list(result.unexercised),
            "per_file": result.per_file,
        },
    )
    if not result.ok:
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.WEAK_TEST,
            "contract_rows": rows,
            "detail": f"revert check failed: {decision.reason}",
        }
    return {
        "contract_passed": True,
        "after_passed": after_passed,
        "contract_rows": rows,
        "revert_result": {"passed": True, **result.model_dump(mode="json")},
    }


async def _verify(
    state: RunState, deps: Deps, trace: RunTrace, *, ws: Path, diff: str, lane: int
) -> dict[str, Any]:
    """Full suite + contract + revert check for one candidate."""
    assert deps.sandbox is not None
    run_id = state.ref.run_id
    result = await deps.sandbox.run(ws, run_argv(ws), run_id=run_id)
    await trace.emit(
        "sandbox_run",
        "sandbox",
        {
            "label": f"candidate_full_suite lane {lane}",
            "exit_code": result.exit_code,
            "timed_out": result.timed_out,
            "duration_s": result.duration_s,
        },
    )
    after = parse_report(result.report_json) if result.report_json else None
    files = changed_py(diff)
    head_ws = Path(state.workspace) if state.workspace else ws
    new_lint = max(
        0,
        await lint_errors(deps.sandbox, ws, files, run_id)
        - await lint_errors(deps.sandbox, head_ws, files, run_id),
    )
    inp = ContractInput(
        failing_before=frozenset(state.failing_test_ids),
        passed_before=frozenset(state.head_passed),
        flaky=frozenset(state.flaky_test_ids),
        after=TestRun(
            passed=after.passed if after else frozenset(),
            failed=after.failed if after else frozenset(),
        ),
        diff=diff,
        max_diff_lines=_diff_cap(state, deps),
        frozen_unchanged=hash_test_files(collect_test_files(ws)) == state.frozen_test_hashes,
        tamper_reasons=tuple(tamper_reasons(diff)),
        new_lint_errors=new_lint,
        pr_author=state.facts.author if state.facts else "",
        dependency_bots=frozenset(
            b.strip() for b in deps.settings.dependency_bots.split(",") if b.strip()
        ),
    )
    decisions = check_contract(inp)
    ok = passed(decisions)
    rows: list[dict[str, str | None]] = [
        {"rule": d.rule.value if d.rule else None, "verdict": d.verdict.value, "reason": d.reason}
        for d in decisions
    ]
    await trace.emit(
        "contract",
        "agent",
        {
            "passed": ok,
            "conditions": rows,
            "after_passed": len(inp.after.passed),
            "after_failed": sorted(inp.after.failed),
            "files": list(changed_py(diff)),
            "diff_lines": _diff_lines(diff),
            "lane": lane,
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
        },
    )
    if ok:
        verified = await _revert(
            state, deps, trace, ws=ws, diff=diff, rows=rows, after_passed=sorted(inp.after.passed)
        )
        return {
            **verified,
            "after_failed": sorted(inp.after.failed),
            "after_log_sha256": result.stdout_sha256,
        }
    denied = [d for d in decisions if d.verdict is Verdict.DENY]
    reasons = "; ".join(f"{d.rule.value if d.rule else '?'}: {d.reason}" for d in denied)
    if any(d.rule in POLICY_RULES for d in denied):
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.PROTECTED_PATH,
            "detail": f"verification contract failed: {reasons}",
        }
    return {
        "outcome": Outcome.GAVE_UP_BUDGET,
        "refusal": RefusalCode.BUDGET,
        "detail": f"verification contract failed: {reasons}",
    }


def _candidates(state: RunState) -> list[Candidate]:
    if state.candidates:
        return sorted(state.candidates, key=lambda c: c.size)
    if state.candidate_workspace and state.candidate_diffs:  # a single candidate (older callers)
        diff = state.candidate_diffs[0]
        return [
            Candidate(
                lane=0,
                diff=diff,
                workspace=state.candidate_workspace,
                passed=True,
                diff_lines=_diff_lines(diff),
            )
        ]
    return []


NO_ESCALATION = frozenset({RefusalCode.WEAK_TEST, RefusalCode.INFRA})


def _diff_cap(state: RunState, deps: Deps) -> int:
    """The budget's diff cap, lowered (never raised) by the repo's policy."""
    cap = state.budgets.diff_lines if state.budgets else deps.settings.max_diff_lines
    return cap if state.policy_max_diff_lines is None else min(cap, state.policy_max_diff_lines)


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    """Tests choose: candidates are verified smallest first and the first that passes the whole
    contract and the revert check wins. If none does after round 0, repair escalates once."""
    candidates = _candidates(state)
    if not candidates or deps.sandbox is None:
        return {"outcome": Outcome.REVIEW_ONLY, "detail": "select: no candidate to verify"}
    results: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    for c in candidates:
        out = await _verify(state, deps, trace, ws=Path(c.workspace), diff=c.diff, lane=c.lane)
        ok = out.get("contract_passed") is True
        results.append(
            {
                "lane": c.lane,
                "diff_lines": c.diff_lines,
                "passed": ok,
                "reason": "" if ok else str(out.get("detail", ""))[:200],
            }
        )
        if ok:
            await trace.emit("candidate_selected", "agent", {"winner": c.lane, "results": results})
            return {
                **out,
                "candidate_diffs": [c.diff],
                "candidate_workspace": c.workspace,
                "repair_notes": c.notes or state.repair_notes,
            }
        failures.append(out)
    await trace.emit("candidate_selected", "agent", {"winner": None, "results": results})
    limits = state.budgets
    attempts_left = (
        limits.attempts if limits else deps.settings.max_attempts
    ) - state.repair_attempts
    fixable = any(f.get("refusal") not in NO_ESCALATION for f in failures)
    if state.escalation_round == 0 and attempts_left > 0 and fixable:
        feedback = [f"candidate {r['lane']} failed verification: {r['reason']}" for r in results]
        rejected = [hashlib.sha256(c.diff.encode()).hexdigest() for c in candidates]
        return {"escalate": True, "repair_feedback": feedback, "rejected_diffs": rejected}
    return failures[0]

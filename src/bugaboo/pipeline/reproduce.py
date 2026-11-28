"""Stage 4, reproduce: run the suite at the PR head in the sandbox, separate flakes, freeze tests.

Build plan: "Run lifecycle" step 4 ("run the failing tests in the sandbox and rerun 3 times to
separate flakes ... then hash-freeze all test files"), WOW feature 8 (Frozen reproduction),
S9 (flaky), S10 (hang: step timeout, one retry, then a clean stop). The blame check at the
base commit lands in C21.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from bugaboo.gateway.tamper import collect_test_files, hash_test_files, tree_hash
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.ingest import emit_findings
from bugaboo.pipeline.quarantine import Source, scan
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunState
from bugaboo.sandbox.pytest_report import TestOutcomes, parse_report, pytest_argv
from bugaboo.sandbox.runner import SandboxResult

RERUNS = 2  # 1 full run + 2 reruns of the failing tests = 3 observations per test


class _StopStageError(Exception):
    """Internal: end the stage with this state update."""

    def __init__(self, update: dict[str, Any]) -> None:
        super().__init__(update.get("detail", ""))
        self.update = update


async def _run(
    deps: Deps, trace: RunTrace, ws: Path, test_ids: tuple[str, ...], *, label: str, run_id: str
) -> tuple[SandboxResult, TestOutcomes]:
    """One sandboxed pytest run; a timeout is retried once (S10)."""
    assert deps.sandbox is not None
    for attempt in (1, 2):
        result = await deps.sandbox.run(ws, pytest_argv(test_ids), run_id=run_id)
        await trace.emit(
            "sandbox_run",
            "sandbox",
            {
                "label": label,
                "attempt": attempt,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "duration_s": result.duration_s,
                "stdout_sha256": result.stdout_sha256,
                "image": result.image_digest,
            },
        )
        if not result.timed_out:
            break
    if result.timed_out:
        limit = deps.settings.sandbox_timeout_s
        raise _StopStageError(
            {
                "outcome": Outcome.REFUSED_POLICY,
                "refusal": RefusalCode.INFRA,
                "detail": f"{label}: test run timed out twice (limit {limit}s)",
            }
        )
    if result.report_json is None:
        raise _StopStageError(
            {
                "outcome": Outcome.REFUSED_POLICY,
                "refusal": RefusalCode.NOT_REPRODUCIBLE,
                "detail": f"{label}: pytest produced no report (exit {result.exit_code})",
            }
        )
    return result, parse_report(result.report_json)


async def _reproduce(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    ref = state.ref
    assert deps.sandbox is not None
    assert deps.workspaces is not None
    ws = await deps.workspaces.checkout(ref.run_id, ref.repo, ref.head_sha)
    head, outcomes = await _run(deps, trace, ws, (), label="head_full_suite", run_id=ref.run_id)
    failing = sorted(outcomes.failed | outcomes.collection_errors)
    log_findings = scan(Source.TEST_OUTPUT, head.stdout_tail, where="head_full_suite")
    await emit_findings(trace, log_findings)
    await trace.emit(
        "tests_at_head",
        "agent",
        {"passed": len(outcomes.passed), "failed": failing, "skipped": len(outcomes.skipped)},
    )
    base_update: dict[str, Any] = {
        "workspace": str(ws),
        "head_passed": sorted(outcomes.passed),
        "head_report_json": head.report_json,
        "findings": [*state.findings, *log_findings],
        "sandbox_image": head.image_digest,
    }
    if not failing:
        return {
            **base_update,
            "outcome": Outcome.REVIEW_ONLY,
            "detail": f"all {len(outcomes.passed)} tests pass at head; nothing to fix"
            + (f" (high risk for review: {'; '.join(state.risk[:3])})" if state.risk else ""),
        }
    consistent = set(failing)
    for i in range(RERUNS):
        _, again = await _run(
            deps, trace, ws, tuple(sorted(consistent)), label=f"rerun_{i + 1}", run_id=ref.run_id
        )
        consistent &= again.failed | again.collection_errors
    flaky = sorted(set(failing) - consistent)
    await trace.emit(
        "reproduced",
        "agent",
        {"failing": sorted(consistent), "flaky": flaky, "observations": 1 + RERUNS},
    )
    frozen = hash_test_files(collect_test_files(ws))
    await trace.emit(
        "tests_frozen", "agent", {"files": len(frozen), "tree_sha256": tree_hash(frozen)}
    )
    update = {
        **base_update,
        "failing_test_ids": sorted(consistent),
        "flaky_test_ids": flaky,
        "frozen_test_hashes": frozen,
    }
    if not consistent:
        return {
            **update,
            "outcome": Outcome.FLAKY_LABELLED,
            "refusal": RefusalCode.FLAKY,
            "detail": f"{len(flaky)} failing test(s) passed on rerun: {', '.join(flaky)}",
        }
    return update


async def run(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
    if deps.sandbox is None or deps.workspaces is None:
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.INFRA,
            "detail": "reproduce: no sandbox configured",
        }
    try:
        return await _reproduce(state, deps, trace)
    except _StopStageError as stop:
        return stop.update

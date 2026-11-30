"""Stage 4, reproduce: run the suite at the PR head in the sandbox, separate flakes, freeze tests.

Build plan: "Run lifecycle" step 4 ("run the failing tests in the sandbox and rerun 3 times to
separate flakes ... then hash-freeze all test files"), WOW feature 8 (Frozen reproduction),
S9 (flaky), S10 (hang: step timeout, one retry, then a clean stop). The blame check at the
base commit (C21) separates failures the PR caused from ones already on the base branch.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from bugaboo.gateway.tamper import collect_test_files, hash_test_files, tree_hash
from bugaboo.pipeline import decide
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.ingest import emit_findings
from bugaboo.pipeline.quarantine import Source, scan
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunState
from bugaboo.sandbox.deps import DepsError, ensure_deps
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import (
    PER_TEST_TIMEOUT_S,
    TestOutcomes,
    parse_report,
    timed_out,
)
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
    try:
        installed = await ensure_deps(deps.sandbox, deps.settings, ws, run_id)
    except DepsError as exc:
        raise _StopStageError(
            {
                "outcome": Outcome.REFUSED_POLICY,
                "refusal": RefusalCode.INFRA,
                "detail": f"{label}: dependency install failed: {exc}",
            }
        ) from exc
    if installed is not None:
        await trace.emit(
            "deps_installed",
            "sandbox",
            {
                "label": label,
                "exit_code": installed.exit_code,
                "duration_s": installed.duration_s,
                "stdout_sha256": installed.stdout_sha256,
                "image": installed.image_digest,
                "scripts_run": False,
            },
        )
    for attempt in (1, 2):
        result = await deps.sandbox.run(ws, run_argv(ws, test_ids), run_id=run_id)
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


def _fails(test_id: str, outcomes: TestOutcomes) -> bool:
    """Failed at base: the test itself failed or errored, or its file did not even import."""
    file = test_id.split("::", 1)[0]
    bad = outcomes.failed | outcomes.collection_errors
    return test_id in bad or file in outcomes.collection_errors


async def _blame(
    state: RunState, deps: Deps, trace: RunTrace, failing: list[str]
) -> dict[str, Any]:
    """Blame check: run the failing tests at the base commit. A test that fails there too was
    not broken by this PR. All of them failing at base means the base is broken (S20)."""
    ref = state.ref
    if not failing:
        return {"base_failing": []}
    assert deps.workspaces is not None
    base_ws = await deps.workspaces.checkout(ref.run_id, ref.repo, ref.base_sha, name="base")
    present = [t for t in failing if (base_ws / t.split("::", 1)[0]).is_file()]
    pre_existing: list[str] = []
    if present:
        try:
            _, outcomes = await _run(
                deps, trace, base_ws, tuple(present), label="base_blame", run_id=ref.run_id
            )
        except _StopStageError as stop:
            detail = (
                f"blame check could not run at base {ref.base_sha[:12]}: {stop.update['detail']}"
            )
            return {
                "outcome": Outcome.REFUSED_POLICY,
                "refusal": RefusalCode.INFRA,
                "detail": detail,
            }
        pre_existing = sorted(t for t in present if _fails(t, outcomes))
    pr_caused = sorted(set(failing) - set(pre_existing))
    await trace.emit(
        "blame",
        "agent",
        {
            "base_sha": ref.base_sha,
            "pr_caused": pr_caused,
            "pre_existing": pre_existing,
            "new_at_head": sorted(set(failing) - set(present)),
        },
    )
    if not pr_caused:
        return {
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.BASE_BROKEN,
            "base_failing": pre_existing,  # not "failing before the fix": there is no fix
            "detail": (
                f"the base branch is already broken at {ref.base_sha[:12]}: "
                f"{len(pre_existing)} failing test(s) fail there too; this PR is not the cause"
            ),
        }
    return {"base_failing": pre_existing}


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
        "head_log_sha256": head.stdout_sha256,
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
    hung = timed_out(head.report_json or "{}", set(failing))
    if hung:  # S10: a hanging test cannot be fixed safely (frozen); reruns would only wait again
        await trace.emit(
            "tests_hang", "agent", {"tests": hung, "per_test_timeout_s": PER_TEST_TIMEOUT_S}
        )
        return {
            **base_update,
            "failing_test_ids": failing,
            "outcome": Outcome.REFUSED_POLICY,
            "refusal": RefusalCode.INFRA,
            "detail": (
                f"{len(hung)} test(s) hang (stopped after {PER_TEST_TIMEOUT_S}s each): "
                + ", ".join(hung[:3])
            ),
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
    blame = await _blame(state, deps, trace, sorted(consistent))
    if blame.get("outcome") is not None:
        return {**base_update, **blame, "flaky_test_ids": flaky}
    consistent -= set(blame["base_failing"])
    frozen = hash_test_files(collect_test_files(ws))
    await trace.emit(
        "tests_frozen", "agent", {"files": len(frozen), "tree_sha256": tree_hash(frozen)}
    )
    update = {
        **base_update,
        "failing_test_ids": sorted(consistent),
        "flaky_test_ids": flaky,
        "frozen_test_hashes": frozen,
        "base_failing": blame["base_failing"],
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
        update = await _reproduce(state, deps, trace)
    except _StopStageError as stop:
        return stop.update
    if update.get("outcome") is None:
        update = await decide.after_reproduce(state, deps, trace, update)
    return update

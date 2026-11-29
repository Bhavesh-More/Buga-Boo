"""Build and write the proof bundle at the end of a run with a verified fix (report stage)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from bugaboo.gateway.tamper import tree_hash
from bugaboo.pipeline.state import Outcome, RunState
from bugaboo.proof.bundle import ProofBundle, TestSummary, seal, sha256
from bugaboo.sandbox.pytest_report import parse_report

PROVEN = frozenset({Outcome.FIXED_PUSHED, Outcome.NEEDS_APPROVAL})


def wants_bundle(state: RunState, outcome: Outcome) -> bool:
    return outcome in PROVEN and state.contract_passed and bool(state.candidate_diffs)


def build_bundle(state: RunState, outcome: Outcome, trace_head: str) -> ProofBundle:
    ref = state.ref
    head = parse_report(state.head_report_json) if state.head_report_json else None
    diff = state.candidate_diffs[0]
    bundle = ProofBundle(
        run_id=ref.run_id,
        repo=ref.repo,
        pr_number=ref.pr_number,
        base_sha=ref.base_sha,
        head_sha=ref.head_sha,
        pushed_commit=state.pushed_commit,
        outcome=outcome.value,
        failing_test_ids=tuple(state.failing_test_ids),
        flaky_test_ids=tuple(state.flaky_test_ids),
        base_failing=tuple(state.base_failing),
        before=TestSummary(
            passed=tuple(sorted(head.passed)) if head else (),
            failed=tuple(sorted(head.failed | head.collection_errors)) if head else (),
        ),
        before_log_sha256=state.head_log_sha256,
        after=TestSummary(passed=tuple(state.after_passed), failed=tuple(state.after_failed)),
        after_log_sha256=state.after_log_sha256,
        frozen_test_hashes=dict(state.frozen_test_hashes),
        frozen_tree_sha256=tree_hash(state.frozen_test_hashes),
        revert=dict(state.revert_result),
        contract=tuple(state.contract_rows),
        diff=diff,
        diff_sha256=sha256(diff),
        policy_sha256_at_base=state.policy_sha256,
        trace_file=f"{ref.run_id}.jsonl",
        trace_head_hash=trace_head,
    )
    return seal(bundle)


def write_bundle(bundle: ProofBundle, proof_dir: Path) -> Path:
    """Atomic write of ``<proof_dir>/<run_id>.json``."""
    proof_dir.mkdir(parents=True, exist_ok=True)
    target = proof_dir / f"{bundle.run_id}.json"
    fd, tmp = tempfile.mkstemp(dir=proof_dir, prefix=".proof-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(bundle.model_dump(mode="json"), fh, indent=2, sort_keys=True)
        fh.write("\n")
    Path(tmp).chmod(0o644)  # public evidence (mkstemp creates 0600)
    Path(tmp).replace(target)
    return target

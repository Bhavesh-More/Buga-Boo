"""Proof bundle: one self-hashed JSON file per verified fix, checkable offline by anyone.

Build plan: "Standing out (v3)" build note "Proof bundle" ("base and head SHAs, failing test
IDs, before and after log hashes, frozen test-file hashes, the revert-check result, the diff
hash, the hash of the policy file read at base, and the trace head hash. `pw verify proof.json`
re-checks every hash and the trace chain offline. `pw verify --rerun` also reruns the tests in
the sandbox. Exit code 0 means verified."). Never cut.

The bundle carries the evidence itself (test outcome summaries, the diff, frozen hashes), not
just hashes of it, so every claim can be recomputed. ``trace_head_hash`` is the hash of the
run's ``outcome`` event: verify finds it in the hash-chained trace and cross-checks what the
trace recorded (reproduced failures, frozen tree, contract, revert check) against the bundle.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bugaboo.gateway.tamper import tree_hash
from bugaboo.trace.chain import TraceError, verify_chain
from bugaboo.trace.replay import iter_events

BUNDLE_VERSION = 1


class TestSummary(BaseModel):
    __test__ = False
    model_config = ConfigDict(frozen=True)

    passed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()


class ProofBundle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = BUNDLE_VERSION
    run_id: str
    repo: str
    pr_number: int
    base_sha: str
    head_sha: str
    pushed_commit: str | None
    outcome: str
    failing_test_ids: tuple[str, ...]
    flaky_test_ids: tuple[str, ...] = ()
    base_failing: tuple[str, ...] = ()
    before: TestSummary
    before_log_sha256: str
    after: TestSummary
    after_log_sha256: str
    frozen_test_hashes: dict[str, str]
    frozen_tree_sha256: str
    revert: dict[str, Any]
    contract: tuple[dict[str, str | None], ...]
    diff: str
    diff_sha256: str
    policy_sha256_at_base: str
    trace_file: str
    trace_head_hash: str
    bundle_sha256: str = Field(default="", description="SHA-256 of every other field")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def summary_sha(s: TestSummary) -> str:
    return sha256(json.dumps(s.model_dump(mode="json"), sort_keys=True))


def self_hash(bundle: ProofBundle) -> str:
    body = bundle.model_dump(mode="json", exclude={"bundle_sha256"})
    return sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def seal(bundle: ProofBundle) -> ProofBundle:
    return bundle.model_copy(update={"bundle_sha256": self_hash(bundle)})


class VerifyReport(BaseModel):
    ok: bool
    checks: dict[str, bool]
    details: dict[str, str] = Field(default_factory=dict)


def find_trace(bundle_path: Path, trace_file: str, extra: list[Path] | None = None) -> Path | None:
    if "/" in trace_file or ".." in trace_file or not trace_file.endswith(".jsonl"):
        return None
    dirs = [
        bundle_path.parent,
        bundle_path.parent.parent / "traces",
        Path("traces"),
        *(extra or []),
    ]
    return next((d / trace_file for d in dirs if (d / trace_file).is_file()), None)


def _trace_checks(b: ProofBundle, trace: Path | None) -> tuple[dict[str, bool], dict[str, str]]:
    checks = {"trace_chain": False, "trace_head": False, "trace_matches": False}
    details: dict[str, str] = {}
    if trace is None:
        details["trace_chain"] = f"{b.trace_file} not found next to the bundle or in traces/"
        return checks, details
    report = verify_chain(trace)
    checks["trace_chain"] = report.ok
    if not report.ok:
        details["trace_chain"] = f"broken at seq {report.first_bad_seq}: {report.reason}"
        return checks, details
    try:
        events = list(iter_events(trace))
    except TraceError as exc:
        details["trace_chain"] = str(exc)
        return checks, details
    checks["trace_head"] = any(e.hash == b.trace_head_hash for e in events)
    by_kind: dict[str, dict[str, Any]] = {}
    for e in events:
        by_kind.setdefault(e.kind, e.data)  # first occurrence of each kind

    def passed_for_this_diff(kind: str) -> bool:
        """A passed `kind` event for the bundle's own diff (several candidates may be checked;
        traces from before diff hashes were recorded match any passed event)."""
        return any(
            e.kind == kind
            and e.data.get("passed") is True
            and e.data.get("diff_sha256", b.diff_sha256) == b.diff_sha256
            for e in events
        )

    blame = by_kind.get("blame")
    failing = (
        set(blame["pr_caused"]) if blame else set(by_kind.get("reproduced", {}).get("failing", []))
    )
    mismatches = []
    if failing != set(b.failing_test_ids):
        mismatches.append("failing tests differ from the trace")
    if by_kind.get("tests_frozen", {}).get("tree_sha256") != b.frozen_tree_sha256:
        mismatches.append("frozen tree hash differs from the trace")
    if not passed_for_this_diff("contract"):
        mismatches.append("the trace has no passed contract for this diff")
    if not passed_for_this_diff("revert_check"):
        mismatches.append("the trace has no passed revert check for this diff")
    if any(e.run_id != b.run_id for e in events[:1]):
        mismatches.append("trace belongs to another run")
    checks["trace_matches"] = not mismatches
    if mismatches:
        details["trace_matches"] = "; ".join(mismatches)
    return checks, details


def check_bundle(b: ProofBundle, trace: Path | None) -> VerifyReport:
    before_failed, after_passed = set(b.before.failed), set(b.after.passed)
    regressions = set(b.before.passed) - after_passed - set(b.flaky_test_ids)
    checks = {
        "bundle_hash": self_hash(b) == b.bundle_sha256,
        "diff_hash": sha256(b.diff) == b.diff_sha256,
        "frozen_tree_hash": tree_hash(b.frozen_test_hashes) == b.frozen_tree_sha256,
        "fail_to_pass": bool(b.failing_test_ids)
        and set(b.failing_test_ids) <= before_failed
        and set(b.failing_test_ids) <= after_passed,
        "no_regression": not regressions and not set(b.after.failed) - set(b.flaky_test_ids),
        "contract": bool(b.contract) and all(r.get("verdict") == "ALLOW" for r in b.contract),
        "revert_check": b.revert.get("passed") is True and not b.revert.get("still_passing"),
    }
    details: dict[str, str] = {}
    if regressions:
        details["no_regression"] = f"newly failing: {', '.join(sorted(regressions)[:5])}"
    tchecks, tdetails = _trace_checks(b, trace)
    checks |= tchecks
    details |= tdetails
    return VerifyReport(ok=all(checks.values()), checks=checks, details=details)


def load_bundle(path: Path) -> ProofBundle:
    return ProofBundle.model_validate_json(path.read_text(encoding="utf-8"))


def verify_bundle(
    path: Path, *, rerun: bool = False, trace_dirs: list[Path] | None = None
) -> VerifyReport:
    """Every offline check; ``rerun`` (needs the stack: forge + sandbox) is done by the CLI."""
    try:
        bundle = load_bundle(path)
    except (OSError, ValidationError, ValueError) as exc:
        return VerifyReport(ok=False, checks={"schema": False}, details={"schema": str(exc)[:300]})
    report = check_bundle(bundle, find_trace(path, bundle.trace_file, trace_dirs))
    report.checks = {"schema": True, **report.checks}
    return report

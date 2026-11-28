"""Proof bundle model and verifier.

Build plan: "Standing out (v3)" build notes ("Proof bundle": base and head SHAs, failing test
IDs, before/after log hashes, frozen test-file hashes, revert-check result, diff hash, policy
hash at base, trace head hash). ``bb verify proof.json`` exits 0 only when every hash holds.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class ProofBundle(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    base_sha: str
    head_sha: str
    failing_test_ids: tuple[str, ...]
    before_log_sha256: str
    after_log_sha256: str
    frozen_test_hashes: dict[str, str]
    revert_check_failed_as_expected: bool
    diff_sha256: str
    policy_sha256_at_base: str
    trace_head_hash: str


class VerifyReport(BaseModel):
    ok: bool
    checks: dict[str, bool]


def verify_bundle(path: Path, *, rerun: bool = False) -> VerifyReport:
    raise NotImplementedError("TODO(C30)")

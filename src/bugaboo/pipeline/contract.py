"""The verification contract: five deterministic conditions a fix must meet before any push.

Build plan: WOW feature 1 ("Proof-carrying fix"), conditions (a) to (e).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.rules import Decision


class TestRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: frozenset[str]
    failed: frozenset[str]
    log_sha256: str


class ContractInput(BaseModel):
    model_config = ConfigDict(frozen=True)

    failing_before: frozenset[str]
    before: TestRun
    after: TestRun
    diff: str
    lint_clean: bool


def check_contract(inp: ContractInput) -> tuple[Decision, ...]:
    """One Decision per condition (CONTRACT_FAIL_TO_PASS ... CONTRACT_LINT). Any DENY blocks."""
    raise NotImplementedError("TODO(C12)")

"""Rule IDs for every guardrail the gateway, sandbox or kill switch enforces.

Build plan: "Tool Gateway with code-enforced policy and taint tracking", "Test-tampering guard",
"Frozen reproduction", "Standing out (v3)" and "SAFETY.md template per rule".

Every rule here must have a row in ``SAFETY.md`` (checked by
``tests/policy/test_safety_doc.py``) and, once implemented, its own test function.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class RuleId(StrEnum):
    # Action plan and allowlist
    ACTION_NOT_ALLOWED = "ACTION_NOT_ALLOWED"
    # Paths
    PATH_CI_CONFIG = "PATH_CI_CONFIG"
    PATH_LOCKFILE = "PATH_LOCKFILE"
    PATH_SECRETS = "PATH_SECRETS"
    # Branches
    BRANCH_PROTECTED = "BRANCH_PROTECTED"
    FORCE_PUSH = "FORCE_PUSH"
    FORK_NO_PUSH = "FORK_NO_PUSH"
    # Untrusted input
    TAINTED_ARG = "TAINTED_ARG"
    QUARANTINE_ONLY = "QUARANTINE_ONLY"
    # Tests
    FROZEN_TEST = "FROZEN_TEST"
    TEST_TAMPER = "TEST_TAMPER"
    WEAK_TEST = "WEAK_TEST"
    # Verification contract (conditions a to e)
    CONTRACT_FAIL_TO_PASS = "CONTRACT_FAIL_TO_PASS"
    CONTRACT_NO_REGRESSION = "CONTRACT_NO_REGRESSION"
    CONTRACT_SCOPE = "CONTRACT_SCOPE"
    CONTRACT_TAMPER = "CONTRACT_TAMPER"
    CONTRACT_LINT = "CONTRACT_LINT"
    CONTRACT_REVERT = "CONTRACT_REVERT"
    # Budgets
    BUDGET_TOKENS = "BUDGET_TOKENS"
    BUDGET_USD = "BUDGET_USD"
    BUDGET_ATTEMPTS = "BUDGET_ATTEMPTS"
    BUDGET_WALL_TIME = "BUDGET_WALL_TIME"
    BUDGET_DIFF_LINES = "BUDGET_DIFF_LINES"
    # Intents
    HEAD_MOVED = "HEAD_MOVED"
    INTENT_DUPLICATE = "INTENT_DUPLICATE"
    INTENT_NO_ID = "INTENT_NO_ID"
    # Risk and policy source
    RISK_HIGH = "RISK_HIGH"
    POLICY_AT_BASE = "POLICY_AT_BASE"
    APPROVER_PERMISSION = "APPROVER_PERMISSION"
    DECIDER_CAUTION_ONLY = "DECIDER_CAUTION_ONLY"  # D-001: the local decider may only add caution
    # Outgoing text
    TEXT_MENTION = "TEXT_MENTION"
    TEXT_INTERNAL = "TEXT_INTERNAL"
    # Kill switch
    KILL_PAUSED = "KILL_PAUSED"
    KILL_STOPPED = "KILL_STOPPED"
    KILL_REVOKED = "KILL_REVOKED"
    # Sandbox and host
    SANDBOX_ISOLATION = "SANDBOX_ISOLATION"
    DOCKER_PROXY_SCOPE = "DOCKER_PROXY_SCOPE"
    SECRET_HOLDER = "SECRET_HOLDER"


class Verdict(StrEnum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    NEEDS_APPROVAL = "NEEDS_APPROVAL"


class Decision(BaseModel):
    """Result of one rule check. Logged to the trace verbatim."""

    model_config = ConfigDict(frozen=True)

    verdict: Verdict
    rule: RuleId | None = None
    reason: str = ""

    @classmethod
    def allow(cls) -> Decision:
        return cls(verdict=Verdict.ALLOW)

    @classmethod
    def deny(cls, rule: RuleId, reason: str) -> Decision:
        return cls(verdict=Verdict.DENY, rule=rule, reason=reason)

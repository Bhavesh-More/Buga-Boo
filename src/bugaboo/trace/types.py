"""Registry of every trace event kind (feature 0.6).

Kinds are flat snake_case strings (committed traces and ``bb verify`` depend on them); each is
mapped to a namespace by meaning. The registry is enforced in tests only: a typo must never
crash a run, but it must fail CI (``tests/conftest.py``, ``tests/unit/test_trace_types.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType


class Namespace(StrEnum):
    RUN = "run"
    STAGE = "stage"
    LLM = "llm"
    DECISION = "decision"
    TOOL = "tool"
    SANDBOX = "sandbox"
    INTENT = "intent"
    POLICY = "policy"
    KILL = "kill"
    CRED = "cred"
    REPORT = "report"
    GATEWAY = "gateway"
    APPROVAL = "approval"
    BUDGET = "budget"
    INJECTION = "injection"
    TESTS = "tests"
    REPAIR = "repair"


_N = Namespace

EVENT_TYPES: Mapping[str, Namespace] = MappingProxyType(
    {
        # run lifecycle
        "run_opened": _N.RUN,
        "run_queued": _N.RUN,
        "run_not_queued": _N.RUN,
        "run_started": _N.RUN,
        "run_waiting": _N.RUN,
        "run_resumed": _N.RUN,
        "run_finished": _N.RUN,
        "input_invalid": _N.RUN,
        "head_moved": _N.RUN,
        # stages
        "stage_start": _N.STAGE,
        "stage_end": _N.STAGE,
        "stage_error": _N.STAGE,
        "stage_skipped": _N.STAGE,
        "stage_not_implemented": _N.STAGE,
        "gate_waiting": _N.STAGE,
        # llm
        "llm_call": _N.LLM,
        "llm_output_invalid": _N.LLM,
        "localize_llm_ranked": _N.LLM,
        "localize_llm_fallback": _N.LLM,
        "quarantine_read": _N.LLM,
        "quarantine_read_skipped": _N.LLM,
        # third-party research tool (Treg)
        "tool_call": _N.TOOL,
        "deps_installed": _N.SANDBOX,
        # decision layer (feature 1)
        "decision_requested": _N.DECISION,
        "decision_answered": _N.DECISION,
        "decision_merged": _N.DECISION,
        "decision_fallback": _N.DECISION,
        "decision_disagreement": _N.DECISION,
        "injection_scored": _N.INJECTION,
        # injection
        "injection_flagged": _N.INJECTION,
        # sandbox and tests
        "sandbox_run": _N.SANDBOX,
        "tests_at_head": _N.TESTS,
        "tests_frozen": _N.TESTS,
        "tests_hang": _N.TESTS,
        "reproduced": _N.TESTS,
        "blame": _N.TESTS,
        "contract": _N.TESTS,
        "revert_check": _N.TESTS,
        # policy and risk
        "action_plan": _N.POLICY,
        "budgets": _N.BUDGET,
        "budget_exhausted": _N.BUDGET,
        "pr_facts": _N.POLICY,
        "triage": _N.POLICY,
        "large_pr": _N.POLICY,
        "risk": _N.POLICY,
        "policy_ignored": _N.POLICY,
        # repair
        "localized": _N.REPAIR,
        "clusters": _N.REPAIR,
        "cluster_repaired": _N.REPAIR,
        "repair_attempt": _N.REPAIR,
        "escalated": _N.REPAIR,
        "candidate_selected": _N.REPAIR,
        # gateway and intents
        "gateway_verdict": _N.GATEWAY,
        "intent_cancelled": _N.INTENT,
        "intent_executed": _N.INTENT,
        "intent_failed": _N.INTENT,
        "intent_final": _N.INTENT,
        "intent_held": _N.INTENT,
        "intent_lapsed": _N.INTENT,
        "intent_not_executed": _N.INTENT,
        "intent_reused": _N.INTENT,
        "intent_reconciled": _N.INTENT,
        "reconcile_failed": _N.INTENT,
        # approval
        "approval_granted": _N.APPROVAL,
        "approval_ignored": _N.APPROVAL,
        "approval_needed": _N.APPROVAL,
        "approval_not_applied": _N.APPROVAL,
        "approval_requested": _N.APPROVAL,
        "approval_unavailable": _N.APPROVAL,
        "approval_wait": _N.APPROVAL,
        "approved_push": _N.APPROVAL,
        # kill
        "kill_engaged": _N.KILL,
        "auto_stop": _N.KILL,
        "killed": _N.KILL,
        "paused": _N.KILL,
        "resumed": _N.KILL,
        "revoked": _N.CRED,
        # report
        "outcome": _N.REPORT,
        "proof_bundle": _N.REPORT,
        "report_post_failed": _N.REPORT,
    }
)


class UnknownTraceKindError(KeyError):
    """A trace event kind that is not in ``EVENT_TYPES``."""


def is_known(kind: str) -> bool:
    return kind in EVENT_TYPES


def namespace(kind: str) -> Namespace:
    try:
        return EVENT_TYPES[kind]
    except KeyError:
        raise UnknownTraceKindError(kind) from None


def require_known(kind: str) -> None:
    namespace(kind)

"""Tails the trace and flags: a forge write without an intent ID, any write after a kill, spend
over budget, and a denied action retried. The agent has no write access to its output.

Build plan: "Standing out (v3)" build notes ("Auditor").
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel

from bugaboo.trace.chain import TraceEvent


class AlertKind(StrEnum):
    WRITE_WITHOUT_INTENT = "write_without_intent"
    WRITE_AFTER_KILL = "write_after_kill"
    OVER_BUDGET = "over_budget"
    DENIED_RETRIED = "denied_retried"


class Alert(BaseModel):
    kind: AlertKind
    run_id: str
    seq: int
    detail: str


def audit(events: list[TraceEvent]) -> list[Alert]:
    raise NotImplementedError("TODO(C29)")

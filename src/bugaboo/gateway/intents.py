"""Two-phase side effects: every forge write is an intent first, then executed.

Build plan: WOW feature 4 ("Two-phase writes"), "Durable execution and approvals" (idempotency
keys) and "Commit-tied intents".
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.actions import ActionProposal


class IntentStatus(StrEnum):
    PENDING = "PENDING"
    APPROVAL_WAIT = "APPROVAL_WAIT"
    EXECUTED = "EXECUTED"
    DENIED = "DENIED"
    CANCELLED = "CANCELLED"
    LAPSED = "LAPSED"


class Intent(BaseModel):
    model_config = ConfigDict(frozen=True)

    intent_id: str
    idempotency_key: str
    proposal: ActionProposal
    status: IntentStatus
    created_at: datetime


class IntentStore(Protocol):
    """SQLite-backed in production. A cancelled or lapsed intent is never executed."""

    async def record(self, proposal: ActionProposal) -> Intent: ...

    async def transition(self, intent_id: str, status: IntentStatus) -> Intent: ...

    async def lapse_other_heads(self, run_repo: str, pr_number: int, head_sha: str) -> int: ...

    async def cancel_pending(self, run_id: str) -> int: ...


class SqliteIntentStore:
    """TODO(C11): implement; TODO(C17): head-SHA lapse and re-check at execute time."""

    def __init__(self, path: str) -> None:
        self._path = path

    async def record(self, proposal: ActionProposal) -> Intent:
        raise NotImplementedError("TODO(C11)")

    async def transition(self, intent_id: str, status: IntentStatus) -> Intent:
        raise NotImplementedError("TODO(C11)")

    async def lapse_other_heads(self, run_repo: str, pr_number: int, head_sha: str) -> int:
        raise NotImplementedError("TODO(C17)")

    async def cancel_pending(self, run_id: str) -> int:
        raise NotImplementedError("TODO(C20)")

"""Two-phase side effects: every forge write is an intent first, then executed at most once.

Build plan: WOW feature 4 ("Two-phase writes"), "Durable execution and approvals" (idempotency
keys: a retried run never double-pushes) and "Commit-tied intents" (head-SHA lapse, C17).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.actions import ActionProposal

SCHEMA = """
CREATE TABLE IF NOT EXISTS intents (
    intent_id       TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    run_id          TEXT NOT NULL,
    kind            TEXT NOT NULL,
    head_sha        TEXT NOT NULL,
    status          TEXT NOT NULL,
    proposal_json   TEXT NOT NULL,
    result_json     TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS intents_run ON intents (run_id);
CREATE TABLE IF NOT EXISTS approvals (
    run_id      TEXT PRIMARY KEY,
    intent_id   TEXT NOT NULL,
    approver    TEXT NOT NULL,
    head_sha    TEXT NOT NULL,
    diff_sha256 TEXT NOT NULL,
    approved_at TEXT NOT NULL
);
"""
MIGRATIONS = (("repo", "TEXT"), ("pr_number", "INTEGER"))


class IntentStatus(StrEnum):
    PENDING = "PENDING"
    APPROVAL_WAIT = "APPROVAL_WAIT"
    EXECUTING = "EXECUTING"  # claimed by exactly one submit; kill and lapse leave it alone
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"
    DENIED = "DENIED"
    CANCELLED = "CANCELLED"
    LAPSED = "LAPSED"


TERMINAL = frozenset(
    {IntentStatus.EXECUTED, IntentStatus.DENIED, IntentStatus.CANCELLED, IntentStatus.LAPSED}
)
# Never executed and still executable: these lapse when the PR gets a new head.
OPEN = (IntentStatus.PENDING, IntentStatus.APPROVAL_WAIT, IntentStatus.FAILED)
# What a submit may claim for execution (APPROVAL_WAIT needs an approval first, C24).
CLAIMABLE = (IntentStatus.PENDING, IntentStatus.FAILED)


class Intent(BaseModel):
    model_config = ConfigDict(frozen=True)

    intent_id: str
    idempotency_key: str
    run_id: str
    kind: str
    head_sha: str
    status: IntentStatus
    result: dict[str, Any] | None = None
    created_at: datetime


def idempotency_key(proposal: ActionProposal) -> str:
    """Computed by the gateway from the whole proposal: same proposal, same key, one effect."""
    canonical = json.dumps(proposal.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(canonical.encode()).hexdigest()[:24]
    return f"{proposal.run_id}:{proposal.kind.value}:{digest}"


class Approval(BaseModel):
    """A maintainer's `/bugaboo approve`, checked by the API (forge identity and permission)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    intent_id: str
    approver: str
    head_sha: str
    diff_sha256: str
    approved_at: datetime


class IntentStore(Protocol):
    async def record(self, proposal: ActionProposal) -> Intent: ...

    async def transition(
        self, intent_id: str, status: IntentStatus, result: dict[str, Any] | None = None
    ) -> Intent: ...

    async def lapse_other_heads(
        self, run_repo: str, pr_number: int, head_sha: str
    ) -> list[Intent]: ...

    async def claim(self, intent_id: str) -> bool: ...

    async def cancel_pending(self, run_id: str | None = None) -> list[Intent]: ...


def _row(row: sqlite3.Row) -> Intent:
    return Intent(
        intent_id=row["intent_id"],
        idempotency_key=row["idempotency_key"],
        run_id=row["run_id"],
        kind=row["kind"],
        head_sha=row["head_sha"],
        status=IntentStatus(row["status"]),
        result=json.loads(row["result_json"]) if row["result_json"] else None,
        created_at=datetime.fromisoformat(row["created_at"]),
    )


class SqliteIntentStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            have = {r["name"] for r in conn.execute("PRAGMA table_info(intents)")}
            for column, sql_type in MIGRATIONS:
                if column not in have:
                    conn.execute(f"ALTER TABLE intents ADD COLUMN {column} {sql_type}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            yield conn
        finally:
            conn.close()

    def _record(self, proposal: ActionProposal) -> Intent:
        key = idempotency_key(proposal)
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO intents (intent_id, idempotency_key, run_id, kind, head_sha,"
                " status, proposal_json, result_json, created_at, updated_at, repo, pr_number)"
                " VALUES (?,?,?,?,?,?,?,NULL,?,?,?,?)",
                (
                    f"int-{uuid.uuid4().hex[:16]}",
                    key,
                    proposal.run_id,
                    proposal.kind.value,
                    proposal.head_sha,
                    IntentStatus.PENDING.value,
                    proposal.model_dump_json(),
                    now,
                    now,
                    proposal.repo,
                    proposal.pr_number,
                ),
            )
            row = conn.execute("SELECT * FROM intents WHERE idempotency_key = ?", (key,)).fetchone()
        return _row(row)

    def _transition(
        self, intent_id: str, status: IntentStatus, result: dict[str, Any] | None
    ) -> Intent:
        with self._connect() as conn:
            conn.execute(
                "UPDATE intents SET status = ?, result_json = ?, updated_at = ?"
                " WHERE intent_id = ?",
                (
                    status.value,
                    json.dumps(result) if result is not None else None,
                    datetime.now(UTC).isoformat(),
                    intent_id,
                ),
            )
            row = conn.execute("SELECT * FROM intents WHERE intent_id = ?", (intent_id,)).fetchone()
        if row is None:
            raise KeyError(intent_id)
        return _row(row)

    def _claim(self, intent_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE intents SET status = ?, updated_at = ? WHERE intent_id = ?"
                " AND status IN (?, ?)",
                (
                    IntentStatus.EXECUTING.value,
                    datetime.now(UTC).isoformat(),
                    intent_id,
                    *(s.value for s in CLAIMABLE),
                ),
            )
        return cur.rowcount == 1

    def _get(self, intent_id: str) -> Intent:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM intents WHERE intent_id = ?", (intent_id,)).fetchone()
        if row is None:
            raise KeyError(intent_id)
        return _row(row)

    def _for_run(self, run_id: str) -> list[Intent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM intents WHERE run_id = ? ORDER BY created_at", (run_id,)
            ).fetchall()
        return [_row(r) for r in rows]

    async def record(self, proposal: ActionProposal) -> Intent:
        """Insert as PENDING, or return the existing intent with the same idempotency key."""
        return await asyncio.to_thread(self._record, proposal)

    async def transition(
        self, intent_id: str, status: IntentStatus, result: dict[str, Any] | None = None
    ) -> Intent:
        return await asyncio.to_thread(self._transition, intent_id, status, result)

    async def claim(self, intent_id: str) -> bool:
        """Compare-and-set PENDING/FAILED -> EXECUTING. Exactly one concurrent caller wins; the
        others see the intent in flight (or already final) and never execute it."""
        return await asyncio.to_thread(self._claim, intent_id)

    async def get(self, intent_id: str) -> Intent:
        return await asyncio.to_thread(self._get, intent_id)

    def _waiting(self, run_id: str) -> tuple[Intent, ActionProposal] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM intents WHERE run_id = ? AND status = ? AND kind = 'push_commit'"
                " ORDER BY created_at DESC LIMIT 1",
                (run_id, IntentStatus.APPROVAL_WAIT.value),
            ).fetchone()
        if row is None:
            return None
        return _row(row), ActionProposal.model_validate_json(row["proposal_json"])

    async def waiting_for(self, run_id: str) -> tuple[Intent, ActionProposal] | None:
        """The run's push intent that waits for an approval (with its proposal), if any."""
        return await asyncio.to_thread(self._waiting, run_id)

    def _approve(self, approval: Approval) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "UPDATE intents SET status = ?, updated_at = ? WHERE intent_id = ? AND status = ?",
                (
                    IntentStatus.PENDING.value,
                    datetime.now(UTC).isoformat(),
                    approval.intent_id,
                    IntentStatus.APPROVAL_WAIT.value,
                ),
            )
            if cur.rowcount != 1:
                conn.execute("ROLLBACK")
                return False
            conn.execute(
                "INSERT OR REPLACE INTO approvals VALUES (?,?,?,?,?,?)",
                (
                    approval.run_id,
                    approval.intent_id,
                    approval.approver,
                    approval.head_sha,
                    approval.diff_sha256,
                    approval.approved_at.isoformat(),
                ),
            )
            conn.execute("COMMIT")
        return True

    async def approve(self, approval: Approval) -> bool:
        """Record the approval and release the waiting intent (APPROVAL_WAIT -> PENDING), in one
        transaction. False if the intent no longer waits (lapsed, cancelled, already approved)."""
        return await asyncio.to_thread(self._approve, approval)

    def _approval(self, run_id: str) -> Approval | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM approvals WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return Approval(  # sqlite3.Row iterates values, not keys: name every column
            run_id=row["run_id"],
            intent_id=row["intent_id"],
            approver=row["approver"],
            head_sha=row["head_sha"],
            diff_sha256=row["diff_sha256"],
            approved_at=datetime.fromisoformat(row["approved_at"]),
        )

    async def approval_for(self, run_id: str) -> Approval | None:
        return await asyncio.to_thread(self._approval, run_id)

    async def for_run(self, run_id: str) -> list[Intent]:
        return await asyncio.to_thread(self._for_run, run_id)

    def _lapse(self, repo: str, pr_number: int, head_sha: str) -> list[Intent]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT * FROM intents WHERE repo = ? AND pr_number = ? AND head_sha != ?"
                " AND status IN (?, ?, ?)",
                (repo, pr_number, head_sha, *(s.value for s in OPEN)),
            ).fetchall()
            now = datetime.now(UTC).isoformat()
            for row in rows:
                conn.execute(
                    "UPDATE intents SET status = ?, updated_at = ? WHERE intent_id = ?",
                    (IntentStatus.LAPSED.value, now, row["intent_id"]),
                )
            conn.execute("COMMIT")
        return [_row(r).model_copy(update={"status": IntentStatus.LAPSED}) for r in rows]

    async def lapse_other_heads(self, run_repo: str, pr_number: int, head_sha: str) -> list[Intent]:
        """The PR moved to ``head_sha``: every open intent for another head lapses (never runs)."""
        return await asyncio.to_thread(self._lapse, run_repo, pr_number, head_sha)

    def _cancel(self, run_id: str | None) -> list[sqlite3.Row]:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            where = f"status IN ({', '.join('?' * len(OPEN))})"
            args: list[str] = [s.value for s in OPEN]
            if run_id is not None:
                where += " AND run_id = ?"
                args.append(run_id)
            rows = conn.execute(f"SELECT * FROM intents WHERE {where}", args).fetchall()  # noqa: S608 - fixed SQL, values bound
            conn.executemany(
                "UPDATE intents SET status = ?, updated_at = ? WHERE intent_id = ?",
                [(IntentStatus.CANCELLED.value, now, r["intent_id"]) for r in rows],
            )
            conn.execute("COMMIT")
        return rows

    async def cancel_pending(self, run_id: str | None = None) -> list[Intent]:
        """Kill switch ``stop``: every open intent (of one run, or of all) is CANCELLED, which is
        final — it never executes, not even on resubmit."""
        rows = await asyncio.to_thread(self._cancel, run_id)
        return [_row(r).model_copy(update={"status": IntentStatus.CANCELLED}) for r in rows]

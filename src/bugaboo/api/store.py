"""SQLite run store: webhook deliveries and runs.

Build plan: "Technical architecture" (Storage: SQLite for runs, intents and case file) and
"Run lifecycle" step 1 ("dedupe the webhook, open the run").

Only identifiers are stored here (repo, PR number, SHAs, refs, author login). PR title, body
and comments are untrusted text and are fetched later by the quarantined ingest stage, never
persisted from the webhook.
"""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

RUNS_TABLE = """CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    repo        TEXT NOT NULL,
    pr_number   INTEGER NOT NULL,
    head_sha    TEXT NOT NULL,
    base_sha    TEXT NOT NULL,
    head_ref    TEXT NOT NULL,
    base_ref    TEXT NOT NULL,
    head_repo   TEXT NOT NULL,
    author      TEXT NOT NULL,
    action      TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    status      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    attempt     INTEGER NOT NULL DEFAULT 1
)"""
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS deliveries (
    delivery_id TEXT PRIMARY KEY,
    event       TEXT NOT NULL,
    received_at TEXT NOT NULL,
    run_id      TEXT
);
{RUNS_TABLE};
CREATE INDEX IF NOT EXISTS runs_created ON runs (created_at DESC);
"""
# Columns added after the first schema; applied in place on startup (SQLite ADD COLUMN).
MIGRATIONS = (
    ("runs", "outcome", "TEXT"),
    ("runs", "detail", "TEXT"),
    ("runs", "finished_at", "TEXT"),
    ("runs", "attempt", "INTEGER NOT NULL DEFAULT 1"),
)


class RunStatus(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"  # NEEDS_APPROVAL, interrupted, resumable (C24)
    FINISHED = "FINISHED"


class NewRun(BaseModel):
    """What a webhook contributes to a run. Identifiers only, no untrusted free text."""

    model_config = ConfigDict(frozen=True)

    repo: str
    pr_number: int
    head_sha: str
    base_sha: str
    head_ref: str
    base_ref: str
    head_repo: str
    author: str
    action: str
    rerun: bool = False  # a person asked to run this head again (reopen, `/bugaboo rerun`)


class Run(NewRun):
    run_id: str
    delivery_id: str
    status: RunStatus
    created_at: datetime
    outcome: str | None = None
    detail: str | None = None
    finished_at: datetime | None = None
    attempt: int = 1


class OpenResult(StrEnum):
    CREATED = "created"
    DUPLICATE_DELIVERY = "duplicate"
    DUPLICATE_HEAD = "duplicate_head"


class RunStore(Protocol):
    async def open_run(
        self, delivery_id: str, event: str, new: NewRun
    ) -> tuple[OpenResult, Run | None]: ...

    async def record_ignored(self, delivery_id: str, event: str) -> bool: ...

    async def forget_delivery(self, delivery_id: str) -> None: ...

    async def get(self, run_id: str) -> Run | None: ...

    async def list_recent(self, limit: int = 50) -> list[Run]: ...

    async def ping(self) -> None: ...

    async def mark_running(self, run_id: str) -> None: ...

    async def finish(self, run_id: str, outcome: str, detail: str) -> None: ...

    async def mark_waiting(self, run_id: str, outcome: str, detail: str) -> None: ...


def new_run_id(now: datetime | None = None) -> str:
    """Time-sortable, unique: ``run-20261128T153000-1a2b3c4d``."""
    ts = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%S")
    return f"run-{ts}-{uuid.uuid4().hex[:8]}"


def _row_to_run(row: sqlite3.Row) -> Run:
    return Run(
        run_id=row["run_id"],
        repo=row["repo"],
        pr_number=row["pr_number"],
        head_sha=row["head_sha"],
        base_sha=row["base_sha"],
        head_ref=row["head_ref"],
        base_ref=row["base_ref"],
        head_repo=row["head_repo"],
        author=row["author"],
        action=row["action"],
        delivery_id=row["delivery_id"],
        status=RunStatus(row["status"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        outcome=row["outcome"],
        detail=row["detail"],
        finished_at=datetime.fromisoformat(row["finished_at"]) if row["finished_at"] else None,
        attempt=row["attempt"],
    )


class SqliteRunStore:
    """Every method opens its own connection in a worker thread; SQLite serialises writes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            self._drop_head_unique(conn)
            conn.executescript(SCHEMA)
            for table, column, sql_type in MIGRATIONS:
                existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS runs_head_attempt"
                " ON runs (repo, pr_number, head_sha, attempt)"
            )

    @staticmethod
    def _drop_head_unique(conn: sqlite3.Connection) -> None:
        """Databases from before reruns have UNIQUE (repo, pr_number, head_sha) on ``runs``,
        which allows one run per head forever. SQLite cannot drop a constraint, so the table is
        rebuilt once without it; every row is kept as it is."""
        if not any(r["name"] == "runs" for r in conn.execute("PRAGMA table_list")):
            return
        if not any(
            r["unique"] and r["origin"] == "u" for r in conn.execute("PRAGMA index_list(runs)")
        ):
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            columns = ", ".join(r["name"] for r in conn.execute("PRAGMA table_info(runs)"))
            conn.execute("ALTER TABLE runs RENAME TO runs_old")
            conn.execute("DROP INDEX IF EXISTS runs_created")
            conn.execute(RUNS_TABLE)
            for table, column, sql_type in MIGRATIONS:
                if table == "runs" and column in columns.split(", ") and column != "attempt":
                    conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {sql_type}")
            copy = f"INSERT INTO runs ({columns}) SELECT {columns} FROM runs_old"  # noqa: S608
            conn.execute(copy)
            conn.execute("DROP TABLE runs_old")
            conn.execute("COMMIT")
        except sqlite3.Error:
            conn.execute("ROLLBACK")
            raise

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    # -- sync bodies (run in a thread) -----------------------------------------------------

    def _open_run(self, delivery_id: str, event: str, new: NewRun) -> tuple[OpenResult, Run | None]:
        now = datetime.now(UTC)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if conn.execute(
                    "SELECT 1 FROM deliveries WHERE delivery_id = ?", (delivery_id,)
                ).fetchone():
                    conn.execute("ROLLBACK")
                    return OpenResult.DUPLICATE_DELIVERY, None
                existing = conn.execute(
                    "SELECT * FROM runs WHERE repo = ? AND pr_number = ? AND head_sha = ?"
                    " ORDER BY attempt DESC LIMIT 1",
                    (new.repo, new.pr_number, new.head_sha),
                ).fetchone()
                attempt = 1
                if existing is not None and new.rerun and existing["status"] == "FINISHED":
                    attempt = existing["attempt"] + 1  # asked again, and the last run is over
                    existing = None
                if existing is not None:
                    run = _row_to_run(existing)
                    conn.execute(
                        "INSERT INTO deliveries VALUES (?, ?, ?, ?)",
                        (delivery_id, event, now.isoformat(), run.run_id),
                    )
                    conn.execute("COMMIT")
                    return OpenResult.DUPLICATE_HEAD, run
                run = Run(
                    **new.model_dump(),
                    attempt=attempt,
                    run_id=new_run_id(now),
                    delivery_id=delivery_id,
                    status=RunStatus.QUEUED,
                    created_at=now,
                )
                conn.execute(
                    "INSERT INTO runs (run_id, repo, pr_number, head_sha, base_sha, head_ref,"
                    " base_ref, head_repo, author, action, delivery_id, status, created_at,"
                    " attempt)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run.run_id,
                        run.repo,
                        run.pr_number,
                        run.head_sha,
                        run.base_sha,
                        run.head_ref,
                        run.base_ref,
                        run.head_repo,
                        run.author,
                        run.action,
                        run.delivery_id,
                        run.status.value,
                        run.created_at.isoformat(),
                        run.attempt,
                    ),
                )
                conn.execute(
                    "INSERT INTO deliveries VALUES (?, ?, ?, ?)",
                    (delivery_id, event, now.isoformat(), run.run_id),
                )
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
            return OpenResult.CREATED, run

    def _record_ignored(self, delivery_id: str, event: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO deliveries VALUES (?, ?, ?, NULL)",
                (delivery_id, event, datetime.now(UTC).isoformat()),
            )
            return cur.rowcount == 1

    def _forget_delivery(self, delivery_id: str) -> None:
        """Undo ``open_run`` when the run could not be queued, so a redelivery succeeds."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT run_id FROM deliveries WHERE delivery_id = ?", (delivery_id,)
            ).fetchone()
            conn.execute("DELETE FROM deliveries WHERE delivery_id = ?", (delivery_id,))
            if row is not None and row["run_id"] is not None:
                conn.execute(
                    "DELETE FROM runs WHERE run_id = ? AND delivery_id = ? AND status = ?",
                    (row["run_id"], delivery_id, RunStatus.QUEUED.value),
                )
            conn.execute("COMMIT")

    def _get(self, run_id: str) -> Run | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return _row_to_run(row) if row else None

    def _list_recent(self, limit: int) -> list[Run]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY created_at DESC, run_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row_to_run(r) for r in rows]

    def _mark_running(self, run_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ? WHERE run_id = ?", (RunStatus.RUNNING.value, run_id)
            )

    def _finish(self, run_id: str, outcome: str, detail: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, outcome = ?, detail = ?, finished_at = ?"
                " WHERE run_id = ?",
                (RunStatus.FINISHED.value, outcome, detail, datetime.now(UTC).isoformat(), run_id),
            )

    # -- async API -------------------------------------------------------------------------

    async def open_run(
        self, delivery_id: str, event: str, new: NewRun
    ) -> tuple[OpenResult, Run | None]:
        """Record the delivery and open a run, atomically. Deduped by delivery ID, then by
        (repo, PR, head SHA), so a retried or repeated event never opens a second run."""
        return await asyncio.to_thread(self._open_run, delivery_id, event, new)

    async def record_ignored(self, delivery_id: str, event: str) -> bool:
        """Remember an ignored delivery. Returns False if it was already seen."""
        return await asyncio.to_thread(self._record_ignored, delivery_id, event)

    async def forget_delivery(self, delivery_id: str) -> None:
        await asyncio.to_thread(self._forget_delivery, delivery_id)

    async def get(self, run_id: str) -> Run | None:
        return await asyncio.to_thread(self._get, run_id)

    async def list_recent(self, limit: int = 50) -> list[Run]:
        return await asyncio.to_thread(self._list_recent, limit)

    def _ping(self) -> None:
        with self._connect() as conn:
            conn.execute("SELECT 1").fetchone()

    async def ping(self) -> None:
        """A round trip to SQLite (the worker's K-005 watchdog)."""
        await asyncio.to_thread(self._ping)

    async def mark_running(self, run_id: str) -> None:
        await asyncio.to_thread(self._mark_running, run_id)

    def _mark_waiting(self, run_id: str, outcome: str, detail: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE runs SET status = ?, outcome = ?, detail = ? WHERE run_id = ?",
                (RunStatus.WAITING_APPROVAL.value, outcome, detail, run_id),
            )

    async def mark_waiting(self, run_id: str, outcome: str, detail: str) -> None:
        await asyncio.to_thread(self._mark_waiting, run_id, outcome, detail)

    async def finish(self, run_id: str, outcome: str, detail: str) -> None:
        await asyncio.to_thread(self._finish, run_id, outcome, detail)

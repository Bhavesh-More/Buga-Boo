"""Trace events and the SHA-256 hash chain.

Build plan: WOW feature 5 ("Each event holds the previous event's SHA-256 and records what was
seen, decided, called and returned") and "Safety bonus" (Audit Trail).

File format: one JSON object per line (``TraceEvent``). ``hash`` is the SHA-256 of the
canonical JSON (sorted keys, no spaces, UTF-8) of every other field, so editing any byte of
an event, or removing, reordering or inserting events, breaks the chain at that point.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bugaboo.trace import bus

GENESIS = "0" * 64


class TraceEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    seq: int
    ts: datetime
    run_id: str
    kind: str = Field(description="e.g. stage_start, tool_call, gateway_verdict, outcome")
    actor: str = Field(description="agent | gateway | sandbox | human_* | kill")
    data: dict[str, Any] = Field(default_factory=dict)
    prev_hash: str
    hash: str


class TraceError(RuntimeError):
    """Raised when an existing trace cannot be continued (corrupt or foreign run)."""


def compute_hash(event: TraceEvent) -> str:
    """SHA-256 over the canonical JSON of every field except ``hash``."""
    body = event.model_dump(mode="json", exclude={"hash"})
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _last_line(fh: BinaryIO) -> bytes:
    """Last non-empty line of an open binary file, read backwards from the end."""
    fh.seek(0, os.SEEK_END)
    end = fh.tell()
    pos, chunk, buf = end, 4096, b""
    while pos > 0:
        step = min(chunk, pos)
        pos -= step
        fh.seek(pos)
        buf = fh.read(step) + buf
        stripped = buf.rstrip(b"\n")
        if b"\n" in stripped:
            return stripped.rsplit(b"\n", 1)[1]
    return buf.rstrip(b"\n")


def _parse_last(path: Path, raw: bytes) -> TraceEvent | None:
    if not raw.strip():
        return None
    try:
        return TraceEvent.model_validate_json(raw)
    except ValidationError as exc:
        raise TraceError(f"{path}: last line is not a valid trace event") from exc


class TraceWriter:
    """One JSONL file per run. Writes are append-only, fsynced, and safe across processes.

    Each append takes an exclusive ``flock`` on the file and re-reads the last event, so the
    worker (agent events) and the API (forge and gateway events) can extend the same chain.
    """

    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id
        self._head = GENESIS
        if path.is_file():
            with path.open("rb") as fh:
                last = _parse_last(path, _last_line(fh))
            if last is not None:
                if last.run_id != run_id:
                    raise TraceError(f"{path} belongs to run {last.run_id!r}, not {run_id!r}")
                self._head = last.hash

    @property
    def head_hash(self) -> str:
        """Hash of the newest event this writer saw (``GENESIS`` when empty)."""
        return self._head

    def append(self, kind: str, actor: str, data: dict[str, Any]) -> TraceEvent:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                last = _parse_last(self.path, _last_line(fh))
                if last is not None and last.run_id != self.run_id:
                    raise TraceError(f"{self.path} belongs to run {last.run_id!r}")
                draft = TraceEvent(
                    seq=last.seq + 1 if last else 0,
                    ts=datetime.now(UTC),
                    run_id=self.run_id,
                    kind=kind,
                    actor=actor,
                    data=data,
                    prev_hash=last.hash if last else GENESIS,
                    hash="",
                )
                event = draft.model_copy(update={"hash": compute_hash(draft)})
                line = json.dumps(event.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
                fh.seek(0, os.SEEK_END)
                fh.write(line.encode("utf-8") + b"\n")
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        self._head = event.hash
        bus.publish(event.model_dump(mode="json"))  # after the fsync: the file is the truth
        return event


class ChainReport(BaseModel):
    ok: bool
    events: int
    head_hash: str
    first_bad_seq: int | None = None
    reason: str = ""


def verify_chain(path: Path) -> ChainReport:
    """Recompute every hash. Reports the first sequence number where the chain breaks."""
    prev = GENESIS
    count = 0
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                event = TraceEvent.model_validate_json(line)
            except ValidationError:
                return ChainReport(
                    ok=False,
                    events=count,
                    head_hash=prev,
                    first_bad_seq=count,
                    reason="unparseable",
                )
            if event.seq != count:
                reason = f"expected seq {count}, found {event.seq}"
            elif event.prev_hash != prev:
                reason = "prev_hash does not match the previous event"
            elif event.hash != compute_hash(event):
                reason = "hash does not match event contents"
            else:
                prev = event.hash
                count += 1
                continue
            return ChainReport(
                ok=False, events=count, head_hash=prev, first_bad_seq=count, reason=reason
            )
    return ChainReport(ok=True, events=count, head_hash=prev)

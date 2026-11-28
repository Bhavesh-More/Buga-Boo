"""Trace events and the SHA-256 hash chain.

Build plan: WOW feature 5 ("Each event holds the previous event's SHA-256 and records what was
seen, decided, called and returned") and "Safety bonus" (Audit Trail).
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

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


class TraceWriter:
    """One JSONL file per run. Writes are append-only and fsynced."""

    def __init__(self, path: Path, run_id: str) -> None:
        self.path = path
        self.run_id = run_id

    def append(self, kind: str, actor: str, data: dict[str, Any]) -> TraceEvent:
        raise NotImplementedError("TODO(C02)")


class ChainReport(BaseModel):
    ok: bool
    events: int
    head_hash: str
    first_bad_seq: int | None = None


def verify_chain(path: Path) -> ChainReport:
    """Recompute every hash. Used by ``bb verify`` and the tampered-fixture test."""
    raise NotImplementedError("TODO(C28)")

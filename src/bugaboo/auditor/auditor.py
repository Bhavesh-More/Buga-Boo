"""Independent audit of a run's trace: flags a forge write without an approved intent, any
write after a kill (or while paused), spend over budget, a denied action retried, and a broken
hash chain.

Build plan: "Standing out (v3)" build note "Auditor" ("A separate process tails the JSONL trace
and flags a forge write without an intent ID, any write after a kill, spend over budget, and a
denied action retried. Alerts show in the monitor. The agent has no write access to the
auditor's output."). These checks are pure functions of the trace, so `bb audit` runs them
offline and the auditor service (`bugaboo.auditor.service`) runs them continuously.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from bugaboo.trace.chain import TraceError, TraceEvent, verify_chain
from bugaboo.trace.replay import iter_events

HALT_LEVELS = frozenset({"stop", "revoke"})


class AlertKind(StrEnum):
    WRITE_WITHOUT_INTENT = "write_without_intent"
    WRITE_AFTER_KILL = "write_after_kill"
    OVER_BUDGET = "over_budget"
    DENIED_RETRIED = "denied_retried"
    CHAIN_BROKEN = "chain_broken"


class Alert(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: AlertKind
    run_id: str
    seq: int
    detail: str


@dataclass
class _Run:
    allowed: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)
    halted_at: int | None = None
    paused: bool = False
    limits: dict[str, Any] = field(default_factory=dict)
    usd: float = 0.0
    tokens: int = 0
    attempts: int = 0
    over: set[str] = field(default_factory=set)


def _alert(e: TraceEvent, kind: AlertKind, detail: str) -> Alert:
    return Alert(kind=kind, run_id=e.run_id, seq=e.seq, detail=detail)


def _on_write(r: _Run, e: TraceEvent) -> list[Alert]:
    intent = e.data.get("intent_id")
    out: list[Alert] = []
    if not isinstance(intent, str) or intent not in r.allowed:
        out.append(
            _alert(
                e, AlertKind.WRITE_WITHOUT_INTENT, f"executed {intent!r} without an ALLOW verdict"
            )
        )
    if r.halted_at is not None:
        out.append(
            _alert(e, AlertKind.WRITE_AFTER_KILL, f"write after the kill at seq {r.halted_at}")
        )
    elif r.paused:
        out.append(_alert(e, AlertKind.WRITE_AFTER_KILL, "write while paused"))
    return out


def _on_verdict(r: _Run, e: TraceEvent) -> list[Alert]:
    intent = e.data.get("intent_id")
    if not isinstance(intent, str):
        return []
    out = []
    if intent in r.denied:
        out.append(
            _alert(
                e,
                AlertKind.DENIED_RETRIED,
                f"{e.data.get('kind')} {intent} resubmitted after a denial",
            )
        )
    if e.data.get("verdict") == "ALLOW":
        r.allowed.add(intent)
    else:
        r.denied.add(intent)
    return out


def _budget(r: _Run, e: TraceEvent) -> list[Alert]:
    checks = (
        ("usd", r.usd, "usd"),
        ("tokens", r.tokens, "tokens"),
        ("attempts", r.attempts, "attempts"),
    )
    out = []
    for name, used, key in checks:
        limit = r.limits.get(key)
        if isinstance(limit, int | float) and used > limit and name not in r.over:
            r.over.add(name)
            out.append(
                _alert(e, AlertKind.OVER_BUDGET, f"{name} {used} over the run's limit {limit}")
            )
    return out


CONTROL_KINDS = frozenset({"approval_granted", "kill_engaged", "killed", "paused", "resumed"})


def _on_control(r: _Run, e: TraceEvent) -> None:
    """Events that change what a later write or resubmission means."""
    d = e.data
    if e.kind == "approval_granted":
        # A maintainer's approval releases a parked push: resubmitting that exact intent is the
        # approval flow, not a denied action retried. Any other retry still alerts.
        parked = d.get("intent_id")
        if isinstance(parked, str):
            r.denied.discard(parked)
    elif e.kind == "kill_engaged":
        if d.get("level") in HALT_LEVELS and r.halted_at is None:
            r.halted_at = e.seq
        elif d.get("level") == "pause":
            r.paused = True
    elif e.kind == "killed":
        if r.halted_at is None:
            r.halted_at = e.seq
    elif e.kind == "paused":
        r.paused = True
    elif e.kind == "resumed":
        r.paused = False


def audit(events: list[TraceEvent]) -> list[Alert]:
    """All alerts for one run's events, in order."""
    r = _Run()
    alerts: list[Alert] = []
    for e in events:
        d = e.data
        if e.kind == "budgets":
            r.limits = dict(d)
        elif e.kind == "gateway_verdict":
            alerts += _on_verdict(r, e)
        elif e.kind == "intent_executed":
            alerts += _on_write(r, e)
        elif e.kind in CONTROL_KINDS:
            _on_control(r, e)
        elif e.kind == "llm_call":
            r.usd = round(r.usd + float(d.get("usd", 0.0) or 0.0), 6)
            r.tokens += int(d.get("input_tokens", 0) or 0) + int(d.get("output_tokens", 0) or 0)
            alerts += _budget(r, e)
        elif e.kind == "repair_attempt":
            r.attempts += 1
            alerts += _budget(r, e)
    return alerts


def audit_file(path: Path) -> list[Alert]:
    """Chain check first (an edited trace cannot be trusted), then the rules."""
    report = verify_chain(path)
    run_id = path.stem
    if not report.ok:
        seq = report.first_bad_seq or 0
        return [Alert(kind=AlertKind.CHAIN_BROKEN, run_id=run_id, seq=seq, detail=report.reason)]
    try:
        return audit(list(iter_events(path)))
    except TraceError as exc:
        return [Alert(kind=AlertKind.CHAIN_BROKEN, run_id=run_id, seq=0, detail=str(exc))]

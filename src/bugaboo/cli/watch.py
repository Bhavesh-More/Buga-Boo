"""``bb watch``: the terminal monitor (fallback for the web monitor).

Build plan: WOW feature 6 ("A Rich terminal UI is the fallback; the brief accepts a terminal UI
too"). Reads the API's SSE stream (``GET /events``), folds trace events into one row per run
(stage, candidates, gateway verdicts, cost, kill, outcome) and renders a Rich live table, or
one plain line per event with ``--plain`` (pipes, CI logs, AI judges).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
from rich.console import Console
from rich.live import Live
from rich.table import Table

from bugaboo.config import get_settings

MAX_ROWS = 15


@dataclass
class Row:
    run_id: str
    stage: str = "queued"
    candidates: int = 0
    passing: int = 0
    allowed: int = 0
    denied: list[str] = field(default_factory=list)
    tokens: int = 0
    usd: float = 0.0
    replayed: bool = False
    outcome: str = ""
    killed_ms: float | None = None
    paused: bool = False
    last_seq: int = -1


@dataclass
class Board:
    rows: dict[str, Row] = field(default_factory=dict)
    mode: str = "unknown"

    def apply(self, event: dict[str, Any]) -> Row | None:
        """Fold one trace event; returns the row it changed, or None if ignored."""
        run_id, seq, kind = event.get("run_id"), event.get("seq"), event.get("kind")
        if not isinstance(run_id, str) or not isinstance(seq, int) or not isinstance(kind, str):
            return None
        row = self.rows.setdefault(run_id, Row(run_id))
        if seq <= row.last_seq:
            return None  # replayed after a reconnect
        row.last_seq = seq
        raw = event.get("data")
        data: dict[str, Any] = raw if isinstance(raw, dict) else {}
        _fold(row, kind, data)
        if len(self.rows) > MAX_ROWS:
            oldest = min(self.rows.values(), key=lambda r: (r.outcome == "", r.last_seq))
            if oldest is not row:
                del self.rows[oldest.run_id]
        return row


def _fold(row: Row, kind: str, data: dict[str, Any]) -> None:
    if kind == "stage_start":
        row.stage = str(data.get("stage", row.stage))
    elif kind == "repair_attempt":
        row.candidates += 1
        row.passing += data.get("failing_tests_pass") is True
    elif kind == "gateway_verdict":
        if data.get("verdict") == "ALLOW":
            row.allowed += 1
        else:
            row.denied += [str(r) for r in data.get("rules", []) if isinstance(r, str)]
    elif kind == "llm_call":
        row.tokens += int(data.get("input_tokens", 0) or 0) + int(data.get("output_tokens", 0) or 0)
        row.usd = round(row.usd + float(data.get("usd", 0.0) or 0.0), 6)
        row.replayed = row.replayed or data.get("replayed") is True
    elif kind == "outcome":
        row.outcome = str(data.get("outcome", row.outcome))
    elif kind == "run_finished":
        row.stage = "finished"
        row.outcome = row.outcome or str(data.get("outcome", ""))
    elif kind == "paused":
        row.paused = True
    elif kind == "resumed":
        row.paused = False
    elif kind == "killed":
        row.stage, row.outcome, row.paused = "killed", "KILLED", False
        row.killed_ms = float(data.get("latency_ms", 0.0) or 0.0)


def parse_sse(lines: Iterable[str]) -> Iterator[tuple[str, str]]:
    """(event, data) pairs from SSE text lines (``event:``, ``data:``, blank line ends one)."""
    event, data = "message", list[str]()
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = "message", list[str]()
        elif line.startswith(":"):
            continue
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        yield event, "\n".join(data)


def render(board: Board) -> Table:
    table = Table(title=f"Bugaboo runs · {board.mode} mode", expand=True)
    table.add_column("run", no_wrap=True)
    for col in ("stage", "candidates", "gateway", "cost", "outcome"):
        table.add_column(col)
    for row in sorted(board.rows.values(), key=lambda r: -r.last_seq):
        stage = "PAUSED" if row.paused else row.stage
        gateway = f"{row.allowed} allowed" + (
            f", denied {', '.join(row.denied[:3])}" if row.denied else ""
        )
        cost = f"{row.tokens} tok ${row.usd:.4f}" + (" (replayed)" if row.replayed else "")
        outcome = row.outcome + (f" in {row.killed_ms:.0f} ms" if row.killed_ms is not None else "")
        table.add_row(row.run_id, stage, f"{row.passing}/{row.candidates}", gateway, cost, outcome)
    return table


def plain(row: Row, kind: str) -> str:
    return (
        f"{row.run_id} {kind:<18} stage={row.stage} cand={row.passing}/{row.candidates} "
        f"denied={','.join(row.denied) or '-'} usd={row.usd:.4f} outcome={row.outcome or '-'}"
    )


def watch(
    *,
    run_id: str | None = None,
    plain_output: bool = False,
    timeout_s: float | None = None,
    until_done: bool = False,
    console: Console | None = None,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Follow ``/events``. Ends after ``timeout_s`` seconds, or (``until_done``) once the run
    named by ``run_id`` has an outcome. Returns the exit code."""
    out = console or Console()
    board = Board()
    deadline = time.monotonic() + timeout_s if timeout_s else None
    params = {"run_id": run_id} if run_id else None
    client = httpx.Client(
        base_url=get_settings().api_url, transport=transport, timeout=httpx.Timeout(10, read=20)
    )
    try:
        with client, client.stream("GET", "/events", params=params) as resp:
            if resp.status_code != 200:  # noqa: PLR2004
                out.print(f"[red]events stream failed: HTTP {resp.status_code}[/red]")
                return 2
            live = None if plain_output else Live(render(board), console=out, refresh_per_second=4)
            with live or _Null():
                for event, data in parse_sse(resp.iter_lines()):
                    if event == "hello":
                        board.mode = str(_json(data).get("mode", "unknown"))
                    elif event == "trace":
                        parsed = _json(data)
                        row = board.apply(parsed)
                        if row is not None and plain_output:
                            line = plain(row, str(parsed.get("kind")))
                            out.print(line, highlight=False, soft_wrap=True)
                    if live is not None:
                        live.update(render(board))
                    done = board.rows.get(run_id or "", Row("")).stage in {"finished", "killed"}
                    if until_done and run_id and done:
                        return 0
                    if deadline is not None and time.monotonic() > deadline:
                        return 0
    except httpx.HTTPError as exc:
        out.print(f"[red]API unreachable at {client.base_url} ({type(exc).__name__})[/red]")
        return 2
    return 0


def _json(data: str) -> dict[str, Any]:
    try:
        value = json.loads(data)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


class _Null:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> None:
        return None

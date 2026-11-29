"""Read traces back: ``iter_events``, ``bb verify <trace>`` and ``bb replay <run>``.

Build plan: WOW feature 5 ("`pw verify-trace` checks the chain. `pw replay <run>` re-renders the
run step by step") and the Audit Trail bonus ("every action logged in enough detail for a human
to reconstruct and replay the run"). Replay only renders: it never re-executes anything.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from bugaboo.trace.chain import TraceError, TraceEvent, verify_chain

MAX_SUMMARY = 120


def iter_events(path: Path) -> Iterator[TraceEvent]:
    """Every event of a JSONL trace, in file order. A line that is not an event raises."""
    with path.open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                yield TraceEvent.model_validate_json(line)
            except ValidationError as exc:
                raise TraceError(f"{path.name}:{n}: not a trace event") from exc


def trace_files(target: Path) -> list[Path]:
    if target.is_dir():
        return sorted(p for p in target.glob("*.jsonl") if p.is_file())
    return [target] if target.is_file() else []


def verify_traces(target: Path, console: Console) -> int:
    """``bb verify`` on one trace or a directory of traces. Exit 0 only if every chain holds."""
    files = trace_files(target)
    if not files:
        console.print(f"[red]no traces found at {target}[/red]")
        return 1
    bad = 0
    for path in files:
        report = verify_chain(path)
        if report.ok:
            console.print(
                f"{path.name}: chain OK, {report.events} events, head {report.head_hash[:16]}"
            )
        else:
            bad += 1
            console.print(
                f"[red]{path.name}: chain BROKEN at seq {report.first_bad_seq}: {report.reason}"
                f"[/red] ({report.events} events verified before it)"
            )
    console.print(f"{len(files) - bad} of {len(files)} trace(s) verified")
    return 0 if bad == 0 else 1


def summary(event: TraceEvent) -> str:  # noqa: PLR0911 - one line per event kind
    d = event.data
    match event.kind:
        case "stage_start" | "stage_end" | "stage_skipped":
            return str(d.get("stage", ""))
        case "gateway_verdict":
            rules = ", ".join(d.get("rules") or []) or "no rule denied"
            return f"{d.get('kind')} → {d.get('verdict')} ({rules})"
        case "intent_executed" | "intent_cancelled" | "intent_lapsed" | "intent_held":
            return f"{d.get('kind', '')} {d.get('intent_id', '')}".strip()
        case "llm_call":
            return f"{d.get('purpose')} · {d.get('model')} · ${float(d.get('usd', 0)):.4f}" + (
                " (replayed)" if d.get("replayed") else ""
            )
        case "sandbox_run":
            return f"{d.get('label')} exit={d.get('exit_code')} {d.get('duration_s')}s"
        case "outcome":
            return f"{d.get('outcome')} {d.get('refusal') or ''} {d.get('detail', '')}"[:160]
        case "killed":
            boxes = d.get("containers_killed")
            return f"{d.get('level')} in {d.get('latency_ms')} ms, {boxes} container(s)"
        case _:
            text = json.dumps(d, sort_keys=True)
            return text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 3] + "..."


def locate(run: str, dirs: list[Path]) -> Path | None:
    """A trace by path, or by run ID in the given directories (committed ``traces/`` first)."""
    as_path = Path(run)
    if as_path.suffix == ".jsonl" and as_path.is_file():
        return as_path
    if not run.startswith("run-") or "/" in run or ".." in run:
        return None
    return next((d / f"{run}.jsonl" for d in dirs if (d / f"{run}.jsonl").is_file()), None)


def render(
    events: list[TraceEvent],
    console: Console,
    *,
    chain_ok: bool,
    step: bool = False,
    wait: Callable[[], object] = input,
) -> None:
    """Print the run as a table, or one event at a time with ``step`` (Enter for the next)."""
    if not events:
        console.print("[yellow]empty trace[/yellow]")
        return
    title = (
        f"replay {events[0].run_id} · {len(events)} events · chain {'OK' if chain_ok else 'BROKEN'}"
    )
    if step:
        console.print(title)
        for e in events:
            console.print(
                f"{e.seq:>4} {e.ts:%H:%M:%S} {e.actor:<8} {e.kind:<20} {summary(e)}",
                highlight=False,
            )
            wait()
        return
    table = Table(title=title)
    for col in ("seq", "time", "actor", "kind", "what"):
        table.add_column(col, overflow="fold")
    for e in events:
        table.add_row(str(e.seq), f"{e.ts:%H:%M:%S}", e.actor, e.kind, summary(e))
    console.print(table)

"""``bb replay <run>``: find the run's trace (committed ``traces/``, the local trace dir, or
the running API) and render it step by step."""

from __future__ import annotations

from pathlib import Path

import httpx
from pydantic import ValidationError
from rich.console import Console

from bugaboo.config import get_settings
from bugaboo.trace.chain import TraceError, TraceEvent, verify_chain
from bugaboo.trace.replay import iter_events, locate, render

HTTP_OK = 200


def _from_api(
    run_id: str, transport: httpx.BaseTransport | None
) -> tuple[list[TraceEvent], bool] | None:
    try:
        with httpx.Client(base_url=get_settings().api_url, timeout=10, transport=transport) as c:
            resp = c.get(f"/runs/{run_id}/trace")
    except httpx.HTTPError:
        return None
    if resp.status_code != HTTP_OK:
        return None
    body = resp.json()
    try:
        events = [TraceEvent.model_validate(e) for e in body.get("events", [])]
    except ValidationError:
        return None
    return events, bool(body.get("chain_ok"))


def replay_run(
    run: str,
    *,
    step: bool = False,
    console: Console | None = None,
    transport: httpx.BaseTransport | None = None,
    dirs: list[Path] | None = None,
) -> int:
    out = console or Console()
    path = locate(run, dirs if dirs is not None else [Path("traces"), get_settings().trace_dir])
    if path is not None:
        try:
            events = list(iter_events(path))
        except TraceError as exc:
            out.print(f"[red]{exc}[/red]")
            return 1
        chain_ok = verify_chain(path).ok
    else:
        fetched = _from_api(run, transport) if run.startswith("run-") else None
        if fetched is None:
            out.print(f"[red]no trace for {run!r} in traces/, the trace dir, or the API[/red]")
            return 1
        events, chain_ok = fetched
    render(events, out, chain_ok=chain_ok, step=step and out.is_terminal)
    return 0 if chain_ok else 1

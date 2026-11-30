"""``bb run``: ask the API to open a run, wait for its terminal outcome, print the trace.

Build plan: "Functional specification" (``run --pr N`` for manual) and "AI-judge-specific
choices" (no interactive prompts; exit 0 only when the run reaches a terminal outcome).
"""

from __future__ import annotations

import time
from typing import Any

import httpx
from rich.console import Console
from rich.table import Table

from bugaboo.config import get_settings

out = Console()
POLL_S = 1.0


class ApiError(RuntimeError):
    pass


def _client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(base_url=get_settings().api_url, timeout=10.0, transport=transport)


def _request(client: httpx.Client, method: str, path: str, **kw: Any) -> httpx.Response:
    try:
        return client.request(method, path, **kw)
    except httpx.HTTPError as exc:
        raise ApiError(
            f"API unreachable at {client.base_url} ({type(exc).__name__}); is `pnpm run up` done?"
        ) from exc


def _print_trace(client: httpx.Client, run_id: str) -> None:
    resp = _request(client, "GET", f"/runs/{run_id}/trace")
    if resp.status_code != 200:  # noqa: PLR2004
        out.print(f"(no trace: HTTP {resp.status_code})")
        return
    view = resp.json()
    table = Table(title=f"trace {run_id}  chain={'OK' if view['chain_ok'] else 'BROKEN'}")
    for col in ("seq", "actor", "kind", "detail"):
        table.add_column(col)
    for ev in view["events"]:
        data = ev["data"]
        detail = data.get("stage") or data.get("outcome") or data.get("reason") or ""
        table.add_row(str(ev["seq"]), ev["actor"], ev["kind"], str(detail))
    out.print(table)


def run_and_wait(
    *,
    pr: int | None,
    scenario: str | None,
    wait: bool,
    timeout_s: float,
    repo: str | None = None,
    force: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> int:
    """Exit code: 0 terminal outcome reached, 1 timed out waiting, 2 could not start."""
    body: dict[str, object] = {"pr_number": pr} if pr is not None else {"scenario": scenario}
    if repo:
        body["repo"] = repo
    if force:
        body["force"] = True
    with _client(transport) as client:
        resp = _request(client, "POST", "/runs", json=body)
        ack = (
            resp.json()
            if resp.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        run_id = ack.get("run_id")
        if run_id is None:
            out.print(f"[red]could not start a run[/red]: HTTP {resp.status_code} {ack}")
            return 2
        out.print(f"run [bold]{run_id}[/bold]: {ack.get('status')}")
        if not wait:
            return 0
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            run = _request(client, "GET", f"/runs/{run_id}").json()
            if run.get("status") in {"FINISHED", "WAITING_APPROVAL"}:
                _print_trace(client, run_id)
                out.print(f"outcome [bold]{run['outcome']}[/bold]: {run.get('detail') or ''}")
                if run.get("status") == "WAITING_APPROVAL":  # parked, not finished: say so
                    out.print(f"waiting for a maintainer: comment `/bugaboo approve {run_id}`")
                return 0
            time.sleep(POLL_S)
        out.print(f"[yellow]timed out after {timeout_s:.0f}s waiting for {run_id}[/yellow]")
        return 1

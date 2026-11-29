"""``bb kill`` and ``bb resume``: thin wrappers over ``POST /kill`` and ``POST /kill/resume``."""

from __future__ import annotations

import json

import httpx

from bugaboo.cli.runs import ApiError, _client, _request, out
from bugaboo.config import get_settings
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.kill.switch import KillLevel

HTTP_OK = 200


def kill(level: KillLevel, run_id: str | None, transport: httpx.BaseTransport | None = None) -> int:
    with _client(transport) as client:
        resp = _request(
            client, "POST", "/kill", json={"level": level.value, "run_id": run_id, "actor": "cli"}
        )
    if resp.status_code != HTTP_OK:
        raise ApiError(f"kill failed: HTTP {resp.status_code} {resp.text[:200]}")
    r = resp.json()
    scope = r["run_id"] or "all runs"
    credential = r.get("credential", "ACTIVE")
    token = {
        "REVOKED": "token revoked (confirmed by the forge)",
        "REVOKE_FAILED": "[bold red]REVOKE FAILED: the token is NOT confirmed revoked[/bold red]",
    }.get(credential, "token kept")
    out.print(
        f"[bold red]{r['level'].upper()}[/bold red] engaged for {scope}: "
        f"{r['cancelled_intents']} pending intent(s) cancelled, {token}, {r['latency_ms']} ms"
    )
    for note in r.get("notes", []):
        out.print(f"  {note}")
    return 0


def resume(run_id: str | None, transport: httpx.BaseTransport | None = None) -> int:
    body = json.dumps({"run_id": run_id}).encode()
    secret = get_settings().gateway_secret.get_secret_value()
    headers = {"content-type": "application/json", SIGNATURE_HEADER: sign(secret, body)}
    with _client(transport) as client:
        resp = _request(client, "POST", "/kill/resume", content=body, headers=headers)
    if resp.status_code != HTTP_OK:
        raise ApiError(f"resume failed: HTTP {resp.status_code} {resp.text[:200]}")
    was = resp.json()["engaged"]
    out.print(f"resumed {run_id or 'all runs'} (was: {was['level'] if was else 'not engaged'})")
    return 0

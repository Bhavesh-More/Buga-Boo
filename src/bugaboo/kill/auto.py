"""Automatic STOP: the agent stops itself on clear signs of trouble (feature 8).

Deterministic rules only. No model, and not the decider, can trigger one or cancel one: each
rule is a count or a string match on facts the code observed itself.

- K-001: a write attempted after the run was stopped (``Gateway._fenced`` / ``_killed``).
- K-002: three policy denials in one run (``Gateway._refuse``).
- K-003: the sandbox layer rejects a request, an unexpected container config
  (``pipeline.stage``).
- K-004: spend over the budget; the run ends ``GAVE_UP_BUDGET`` (``pipeline.stage``, recorded).
- K-005: the worker cannot reach SQLite for 10 s (``worker.main.RunConsumer``).

K-004 differs on purpose: a run that is over budget has nothing left to stop, so it ends by
itself with ``GAVE_UP_BUDGET`` (the outcome name the build plan uses) and the rule is recorded.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from enum import StrEnum

import httpx

from bugaboo.gateway.rules import RuleId
from bugaboo.kill.switch import KillLevel, KillSwitch
from bugaboo.log import get_logger

log = get_logger(__name__)

POLICY_DENIALS_TO_STOP = 3
STORE_DOWN_S = 10.0  # K-005: SQLite unreachable this long
STORE_PROBE_EVERY_S = 2.0
API_TIMEOUT_S = 5.0


class AutoRule(StrEnum):
    K001 = "K-001"
    K002 = "K-002"
    K003 = "K-003"
    K004 = "K-004"
    K005 = "K-005"


# (run id, rule, detail) -> stops the run: in-process (gateway) or over the API (worker).
AutoStop = Callable[[str, AutoRule, str], Awaitable[None]]

# Denials that are not the run misbehaving: the operator's kill, a duplicate, a moved head.
NOT_VIOLATIONS = frozenset(
    {
        RuleId.KILL_PAUSED,
        RuleId.KILL_STOPPED,
        RuleId.KILL_REVOKED,
        RuleId.INTENT_DUPLICATE,
        RuleId.HEAD_MOVED,
    }
)
_LAUNCHER_REJECTS = (
    "HTTP 403",  # the Docker proxy refused the request
    "refusing to mount",
    "sandbox network must be",
    "is not under",
)


def counts_as_policy_denial(rules: Iterable[RuleId]) -> bool:
    """K-002 counts a denial only if some rule in it is a policy rule (P, F or O)."""
    return any(r not in NOT_VIOLATIONS for r in rules)


def should_stop_after_denials(denied_intents: int) -> bool:
    return denied_intents >= POLICY_DENIALS_TO_STOP


def launcher_rejected(message: str) -> bool:
    """K-003: the sandbox layer refused a request, i.e. one the runner itself would not build
    (a mount, a network or a Docker endpoint outside what it is allowed)."""
    return any(marker in message for marker in _LAUNCHER_REJECTS)


def stop_via_switch(switch: KillSwitch) -> AutoStop:
    """In-process (the API, next to the gateway): record the rule, then STOP the run."""

    async def stop(run_id: str, rule: AutoRule, detail: str) -> None:
        await switch.record(run_id, "auto_stop", {"rule": rule.value, "detail": detail[:200]})
        await switch.engage(KillLevel.STOP, run_id, actor=f"auto:{rule.value}")

    return stop


def stop_via_api(api_url: str, transport: httpx.AsyncBaseTransport | None = None) -> AutoStop:
    """From the worker: an engage needs no key (it can only make the system safer), so the
    worker asks the API's kill endpoint, which holds the gateway's intents and the fence."""

    async def stop(run_id: str, rule: AutoRule, detail: str) -> None:
        body = {"level": "stop", "run_id": run_id, "actor": f"auto:{rule.value}"}
        try:
            async with httpx.AsyncClient(timeout=API_TIMEOUT_S, transport=transport) as client:
                resp = await client.post(f"{api_url.rstrip('/')}/kill", json=body)
            if resp.status_code != httpx.codes.OK:
                log.warning("kill.auto_failed", rule=rule.value, status=resp.status_code)
        except httpx.HTTPError as exc:
            log.warning("kill.auto_failed", rule=rule.value, error=type(exc).__name__)

    return stop

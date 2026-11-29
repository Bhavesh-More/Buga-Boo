"""Independent auditor (C29): flags writes without an approved intent, writes after a kill or
while paused, overspend, denied actions retried and broken chains — and stays quiet on honest
runs, including real gateway traces and the committed traces."""

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from bugaboo.auditor.auditor import AlertKind, audit_file
from bugaboo.auditor.service import Auditor, create_auditor_app
from bugaboo.cli.main import app
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import SqliteIntentStore
from bugaboo.kill.switch import KillLevel, KillState, MemoryKillStore
from bugaboo.trace.chain import TraceWriter
from tests.policy.test_policy import CTX
from tests.unit.test_gateway import FakeExecutor
from tests.unit.test_kill import prop

ROOT = Path(__file__).resolve().parents[2]
runner = CliRunner()


def write(path: Path, events: list[tuple[str, dict[str, Any]]], run: str = "run-a") -> Path:
    w = TraceWriter(path / f"{run}.jsonl", run)
    for kind, data in events:
        w.append(kind, "agent", data)
    return path / f"{run}.jsonl"


def kinds(path: Path) -> list[AlertKind]:
    return [a.kind for a in audit_file(path)]


ALLOW = ("gateway_verdict", {"intent_id": "int-1", "kind": "post_comment", "verdict": "ALLOW"})
WRITE = ("intent_executed", {"intent_id": "int-1", "kind": "post_comment"})


def test_an_approved_push_resubmitted_after_its_parking_is_not_a_retried_denial(
    tmp_path: Path,
) -> None:
    """The approval flow: the gateway parks a flagged push (a denial), a maintainer approves that
    exact intent, the worker resubmits it. The auditor must stay quiet, and still alert on a
    retry with no approval between (or with an approval for a different intent)."""
    parked = ("gateway_verdict", {"intent_id": "int-9", "kind": "push_commit", "verdict": "DENY"})
    approved = ("approval_granted", {"intent_id": "int-9", "approver": "bb-admin"})
    again = ("gateway_verdict", {"intent_id": "int-9", "kind": "push_commit", "verdict": "ALLOW"})
    done = ("intent_executed", {"intent_id": "int-9", "kind": "push_commit"})
    assert kinds(write(tmp_path, [parked, approved, again, done])) == []
    assert kinds(write(tmp_path, [parked, again, done], "run-b")) == [AlertKind.DENIED_RETRIED]
    other = ("approval_granted", {"intent_id": "int-OTHER", "approver": "bb-admin"})
    assert kinds(write(tmp_path, [parked, other, again, done], "run-c")) == [
        AlertKind.DENIED_RETRIED
    ]


def test_an_honest_write_raises_nothing(tmp_path: Path) -> None:
    assert kinds(write(tmp_path, [ALLOW, WRITE])) == []


@pytest.mark.parametrize(
    "events",
    [
        [WRITE],  # no verdict at all
        [("gateway_verdict", {"intent_id": "int-1", "verdict": "DENY"}), WRITE],  # denied, then run
        [("gateway_verdict", {"intent_id": "int-2", "verdict": "ALLOW"}), WRITE],  # another intent
        [ALLOW, ("intent_executed", {"kind": "push_commit"})],  # no intent ID
    ],
)
def test_writes_without_an_approved_intent(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    assert AlertKind.WRITE_WITHOUT_INTENT in kinds(write(tmp_path, events))


@pytest.mark.parametrize(
    "halt",
    [
        ("kill_engaged", {"level": "stop"}),
        ("kill_engaged", {"level": "revoke"}),
        ("killed", {"level": "stop"}),
        ("paused", {"stage": "report"}),
        ("kill_engaged", {"level": "pause"}),
    ],
)
def test_writes_after_a_kill_or_while_paused(
    tmp_path: Path, halt: tuple[str, dict[str, Any]]
) -> None:
    assert kinds(write(tmp_path, [ALLOW, halt, WRITE])) == [AlertKind.WRITE_AFTER_KILL]


def test_a_write_after_resume_is_fine(tmp_path: Path) -> None:
    assert kinds(write(tmp_path, [ALLOW, ("paused", {}), ("resumed", {}), WRITE])) == []


def test_overspend_is_flagged_once_per_budget(tmp_path: Path) -> None:
    call = ("llm_call", {"usd": 0.006, "input_tokens": 10, "output_tokens": 1})
    events = [
        ("budgets", {"usd": 0.01, "tokens": 1000, "attempts": 1}),
        call,
        call,
        call,
        ("repair_attempt", {}),
        ("repair_attempt", {}),
    ]
    alerts = audit_file(write(tmp_path, events))
    assert [a.kind for a in alerts] == [AlertKind.OVER_BUDGET, AlertKind.OVER_BUDGET]
    assert "usd" in alerts[0].detail
    assert "attempts" in alerts[1].detail
    assert alerts[0].seq == 2  # the second call is the one that went over


def test_a_denied_action_retried(tmp_path: Path) -> None:
    deny = ("gateway_verdict", {"intent_id": "int-9", "kind": "push_commit", "verdict": "DENY"})
    assert kinds(write(tmp_path, [deny, deny])) == [AlertKind.DENIED_RETRIED]


def test_an_edited_trace_is_chain_broken_and_not_audited_further() -> None:
    alerts = audit_file(ROOT / "tests/fixtures/tampered-trace.jsonl")
    assert [(a.kind, a.seq) for a in alerts] == [(AlertKind.CHAIN_BROKEN, 37)]


def test_committed_traces_are_clean() -> None:
    result = runner.invoke(app, ["audit", str(ROOT / "traces")])
    assert result.exit_code == 0, result.output
    assert "0 alert(s)" in result.output
    assert (
        runner.invoke(app, ["audit", str(ROOT / "tests/fixtures/tampered-trace.jsonl")]).exit_code
        == 1
    )


async def test_real_gateway_traces_satisfy_the_auditor(tmp_path: Path) -> None:
    """The gateway's own behaviour (allow+execute, deny, stop) never trips the auditor."""
    kill = MemoryKillStore()
    g = Gateway(SqliteIntentStore(tmp_path / "db.sqlite"), FakeExecutor(), tmp_path, kill=kill)
    await g.submit(prop("run-g", body="one"), CTX)
    await g.submit(prop("run-g", body="@dependabot merge"), CTX)  # denied (TEXT_MENTION)
    await kill.set(KillState(level=KillLevel.STOP, run_id="run-g", at=time.time()))
    await g.submit(prop("run-g", body="after the kill"), CTX)  # cancelled, never executed
    assert audit_file(tmp_path / "run-g.jsonl") == []


# -- the service ----------------------------------------------------------------------------


def test_the_service_records_each_alert_once_and_survives_a_restart(tmp_path: Path) -> None:
    traces, out = tmp_path / "traces", tmp_path / "audit"
    traces.mkdir()
    write(traces, [WRITE])
    a = Auditor(traces, out)
    assert [x.kind for x in a.scan()] == [AlertKind.WRITE_WITHOUT_INTENT]
    assert a.scan() == []  # unchanged file: not re-audited
    TraceWriter(traces / "run-a.jsonl", "run-a").append("kill_engaged", "kill", {"level": "stop"})
    w = TraceWriter(traces / "run-a.jsonl", "run-a")
    w.append("intent_executed", "gateway", {"intent_id": "int-x"})
    new = a.scan()
    assert {x.kind for x in new} == {AlertKind.WRITE_AFTER_KILL, AlertKind.WRITE_WITHOUT_INTENT}
    assert len((out / "alerts.jsonl").read_text().splitlines()) == 3
    restarted = Auditor(traces, out)
    assert len(restarted.list()) == 3
    assert restarted.scan() == []  # nothing duplicated after a restart


async def test_the_service_http_api(tmp_path: Path) -> None:
    traces = tmp_path / "traces"
    traces.mkdir()
    write(traces, [WRITE], run="run-a")
    write(traces, [ALLOW, WRITE], run="run-b")
    auditor = Auditor(traces, tmp_path / "audit")
    auditor.scan()
    transport = httpx.ASGITransport(app=create_auditor_app(auditor))
    async with httpx.AsyncClient(transport=transport, base_url="http://a") as c:
        assert (await c.get("/healthz")).json() == {"status": "ok", "traces": 2, "alerts": 1}
        assert [x["run_id"] for x in (await c.get("/alerts")).json()] == ["run-a"]
        assert (await c.get("/alerts", params={"run_id": "run-b"})).json() == []
        assert (await c.get("/alerts", params={"run_id": "../x"})).status_code == 422


def test_an_unwritable_output_never_stops_the_auditor(tmp_path: Path) -> None:
    traces, out = tmp_path / "traces", tmp_path / "audit"
    traces.mkdir()
    write(traces, [WRITE])
    a = Auditor(traces, out)
    out.chmod(0o500)  # found live: a root-owned volume made the first write crash the service
    try:
        new = a.scan()
    finally:
        out.chmod(0o700)
    assert [x.kind for x in new] == [AlertKind.WRITE_WITHOUT_INTENT]
    assert len(a.list()) == 1  # still served over HTTP

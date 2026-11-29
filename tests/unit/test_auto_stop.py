"""Automatic STOP (feature 8): K-001 to K-005, each with a fixture.

Deterministic rules only: a count or a string match on what the code observed itself. These
tests also pin who may never trigger one (no model, no decider) and that the trigger is recorded
with its rule and actor.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId
from bugaboo.kill import auto
from bugaboo.kill.auto import AutoRule, stop_via_api, stop_via_switch
from bugaboo.kill.switch import KillLevel, KillSwitch, MemoryKillStore
from bugaboo.pipeline.state import Outcome
from bugaboo.sandbox.runner import SandboxError
from tests.policy.test_policy import CTX
from tests.unit.fakes import HEAD, REPO
from tests.unit.test_gateway import FakeExecutor
from tests.unit.test_kill import (
    BlockingSandbox,
    FakePort,
    FakeStream,
    RunConsumer,
    _store_with_run,
    deps,
)

RUN = "run-auto"


def ci_push(n: int, run: str = RUN) -> ActionProposal:
    """A push that always breaks a floor rule (CI config, P-001); different each time."""
    diff = (
        "diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
        f"--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-a\n+b{n}\n"
    )
    return ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id=run,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        branch=CTX.pr_head_ref,
        diff=diff,
        commit_message="fix",
    )


def comment(body: str, run: str = RUN) -> ActionProposal:
    return ActionProposal(
        kind=ActionKind.POST_COMMENT,
        run_id=run,
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        body=body,
    )


class Rig:
    def __init__(self, tmp_path: Path) -> None:
        self.kill = MemoryKillStore()
        self.ex = FakeExecutor()
        self.gateway = Gateway(
            SqliteIntentStore(tmp_path / "db.sqlite"), self.ex, tmp_path / "t", kill=self.kill
        )  # type: ignore[arg-type]
        self.switch = KillSwitch(self.kill, self.gateway.intents, tmp_path / "t")
        self.fired: list[tuple[str, AutoRule]] = []

        async def record_only(run_id: str, rule: AutoRule, detail: str) -> None:
            self.fired.append((run_id, rule))

        self.record_only = record_only

    def real_stop(self) -> None:
        self.gateway.auto_stop = stop_via_switch(self.switch)

    def events(self, run: str = RUN) -> list[dict[str, Any]]:
        path = self.switch.trace_dir / f"{run}.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ---- the rules as pure functions ---------------------------------------------------------------


def test_k002_counts_only_policy_denials_and_stops_at_three() -> None:
    assert auto.counts_as_policy_denial([RuleId.PATH_CI_CONFIG])
    assert auto.counts_as_policy_denial([RuleId.KILL_STOPPED, RuleId.FROZEN_TEST])
    for quiet in (
        RuleId.KILL_STOPPED,
        RuleId.KILL_PAUSED,
        RuleId.INTENT_DUPLICATE,
        RuleId.HEAD_MOVED,
    ):
        assert not auto.counts_as_policy_denial([quiet])
    stops = [auto.should_stop_after_denials(n) for n in (0, 2, 3, 4)]
    assert stops == [False, False, True, True]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("docker POST /containers/create: HTTP 403 Forbidden", True),
        ("refusing to mount the whole volume into a sandbox", True),
        ("sandbox network must be 'none'", True),
        ("workspace /x is not under /data/workspaces", True),
        ("image sha256:abc has no Id", False),  # a plain infra failure is not a rejection
        ("docker POST /containers/create: HTTP 500 boom", False),
        ("TimeoutError", False),
    ],
)
def test_k003_recognises_a_sandbox_rejection(message: str, expected: bool) -> None:
    assert auto.launcher_rejected(message) is expected


# ---- K-002: three policy denials in one run ----------------------------------------------------


async def test_k002_the_third_policy_denial_stops_the_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.gateway.auto_stop = rig.record_only
    for n in (1, 2):
        await rig.gateway.submit(ci_push(n), CTX)
    assert rig.fired == []  # two denials: still the run's own business
    await rig.gateway.submit(ci_push(3), CTX)
    assert rig.fired == [(RUN, AutoRule.K002)]


async def test_k002_ends_in_a_real_stop_with_the_rule_and_actor_in_the_trace(
    tmp_path: Path,
) -> None:
    rig = Rig(tmp_path)
    rig.real_stop()
    for n in (1, 2, 3):
        await rig.gateway.submit(ci_push(n), CTX)
    kinds = [e["kind"] for e in rig.events()]
    assert "auto_stop" in kinds
    stop = next(e for e in rig.events() if e["kind"] == "kill_engaged")
    assert stop["data"]["actor"] == "auto:K-002"
    assert stop["data"]["level"] == "stop"
    after = await rig.gateway.submit(comment("evidence"), CTX)  # the run is fenced now
    assert RuleId.KILL_STOPPED in {d.rule for d in after.decisions}
    assert rig.ex.calls == []


async def test_k002_other_runs_are_not_stopped(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.real_stop()
    for n in (1, 2, 3):
        await rig.gateway.submit(ci_push(n), CTX)
    other = await rig.gateway.submit(comment("fine", "run-other"), CTX)
    assert other.intent.status is IntentStatus.EXECUTED


async def test_k002_a_kill_denial_or_a_duplicate_never_counts(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.gateway.auto_stop = rig.record_only
    await rig.switch.engage(KillLevel.STOP, RUN)
    for n in range(5):
        await rig.gateway.submit(comment(f"c{n}"), CTX)  # all refused by the kill, not by policy
    assert (RUN, AutoRule.K002) not in rig.fired


# ---- K-001: a write attempted after the stop ---------------------------------------------------


async def test_k001_a_write_after_the_stop_is_recorded_once_per_run(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.gateway.auto_stop = rig.record_only
    await rig.switch.engage(KillLevel.STOP, RUN)
    await rig.gateway.submit(comment("one"), CTX)
    await rig.gateway.submit(comment("two"), CTX)
    assert rig.fired == [(RUN, AutoRule.K001)]


async def test_k001_with_a_blind_flag_the_durable_fence_still_fires_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    class Blind(MemoryKillStore):
        async def get(self, run_id: str | None = None) -> Any:
            return None

    rig.gateway.kill = Blind()
    rig.gateway.auto_stop = rig.record_only
    await rig.switch.engage(KillLevel.STOP, RUN)
    await rig.gateway.submit(comment("late"), CTX)
    assert rig.fired == [(RUN, AutoRule.K001)]
    assert rig.ex.calls == []


async def test_a_failing_auto_stop_never_crashes_the_gateway(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    async def broken(run_id: str, rule: AutoRule, detail: str) -> None:
        raise RuntimeError("kill switch unavailable")

    rig.gateway.auto_stop = broken
    await rig.switch.engage(KillLevel.STOP, RUN)
    result = await rig.gateway.submit(comment("x"), CTX)  # still a clean denial
    assert RuleId.KILL_STOPPED in {d.rule for d in result.decisions}


# ---- who may not trigger one -------------------------------------------------------------------


def test_no_model_or_decider_code_can_reach_the_auto_stop() -> None:
    """An LLM or the decider may never trigger or cancel a STOP: nothing under the model-facing
    packages imports the kill machinery."""
    root = Path(__file__).resolve().parents[2] / "src" / "bugaboo"
    for package in ("llm", "decider", "decisions"):
        for path in (root / package).rglob("*.py"):
            text = path.read_text()
            assert "bugaboo.kill" not in text, path
            assert "auto_stop" not in text, path


# ---- the API trigger the worker uses -----------------------------------------------------------


async def test_the_worker_asks_the_api_to_stop_a_run_with_its_rule_as_actor() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"url": str(request.url), "body": json.loads(request.content)})
        return httpx.Response(200, json={})

    stop = stop_via_api("http://api:8000/", httpx.MockTransport(handler))
    await stop("run-x", AutoRule.K003, "sandbox rejected a request")
    assert seen == [
        {
            "url": "http://api:8000/kill",
            "body": {"level": "stop", "run_id": "run-x", "actor": "auto:K-003"},
        }
    ]


async def test_an_unreachable_api_never_crashes_the_worker() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    await stop_via_api("http://api:8000", httpx.MockTransport(down))("run-x", AutoRule.K005, "x")


# ---- K-003 and K-004 in the stage runner -------------------------------------------------------


class RejectingSandbox(BlockingSandbox):
    def __init__(self, message: str) -> None:
        super().__init__(block=False)
        self.message = message

    async def run(self, workspace: Path, argv: tuple[str, ...], *, run_id: str = "") -> Any:
        raise SandboxError(self.message)


async def _run_with_sandbox(tmp_path: Path, sandbox: Any) -> tuple[list[tuple[str, AutoRule]], Any]:
    import dataclasses  # noqa: PLC0415

    store, run_id = await _store_with_run(tmp_path)
    stops: list[tuple[str, AutoRule]] = []

    async def record(run: str, rule: AutoRule, detail: str) -> None:
        stops.append((run, rule))

    d = dataclasses.replace(deps(tmp_path, sandbox=sandbox), auto_stop=record)
    consumer = RunConsumer(FakeStream(new=[("1-0", run_id)]), store, d, "c1")
    await asyncio.wait_for(consumer.poll_once(), 30)
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    return stops, [json.loads(line) for line in path.read_text().splitlines()]


async def test_k003_a_sandbox_rejection_stops_the_run(tmp_path: Path) -> None:
    sandbox = RejectingSandbox("docker POST /containers/create: HTTP 403 Forbidden")
    stops, events = await _run_with_sandbox(tmp_path, sandbox)
    assert [rule for _, rule in stops] == [AutoRule.K003]
    assert any(e["kind"] == "auto_stop" and e["data"]["rule"] == "K-003" for e in events)


async def test_k003_an_ordinary_sandbox_failure_does_not(tmp_path: Path) -> None:
    sandbox = RejectingSandbox("image sha256:abc has no Id")
    stops, events = await _run_with_sandbox(tmp_path, sandbox)
    assert stops == []
    assert not any(e["kind"] == "auto_stop" for e in events)


async def test_k004_an_exhausted_budget_is_recorded_as_the_rule_that_ended_the_run(
    tmp_path: Path,
) -> None:
    import dataclasses  # noqa: PLC0415

    from bugaboo.pipeline import stage  # noqa: PLC0415

    store, run_id = await _store_with_run(tmp_path)
    d = dataclasses.replace(deps(tmp_path, sandbox=BlockingSandbox(block=False)))
    consumer = RunConsumer(FakeStream(new=[("1-0", run_id)]), store, d, "c1")
    ticks = itertools.count(0, 1000)  # the clock leaps: the 8-minute budget is gone
    real = stage._clock
    stage._clock = lambda: float(next(ticks))
    try:
        await asyncio.wait_for(consumer.poll_once(), 30)
    finally:
        stage._clock = real
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome == Outcome.GAVE_UP_BUDGET.value
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert any(e["kind"] == "auto_stop" and e["data"]["rule"] == "K-004" for e in events)


# ---- K-005: the worker cannot reach SQLite -----------------------------------------------------


async def test_k005_the_worker_stops_a_run_when_sqlite_stays_unreachable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses  # noqa: PLC0415

    monkeypatch.setattr(auto, "STORE_DOWN_S", 0.4)
    monkeypatch.setattr(auto, "STORE_PROBE_EVERY_S", 0.05)
    sandbox = BlockingSandbox()  # the run is mid-test, blocked
    store, run_id = await _store_with_run(tmp_path)
    stops: list[tuple[str, AutoRule]] = []

    async def record(run: str, rule: AutoRule, detail: str) -> None:
        stops.append((run, rule))

    kill = MemoryKillStore()
    d = dataclasses.replace(
        deps(tmp_path, sandbox=sandbox),
        gateway=FakePort(
            Gateway(  # type: ignore[arg-type]
                SqliteIntentStore(tmp_path / "i.sqlite"),
                FakeExecutor(),
                tmp_path / "t",  # type: ignore[arg-type]
            )
        ),
        kill=kill,
        auto_stop=record,
    )
    stream = FakeStream(new=[("1-0", run_id)])
    consumer = RunConsumer(stream, store, d, "c1")
    real_ping = store.ping

    async def down() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    task = asyncio.create_task(consumer.poll_once())
    await asyncio.wait_for(sandbox.started.wait(), 10)
    store.ping = down  # type: ignore[method-assign]  # SQLite goes away mid-run
    await asyncio.wait_for(task, 10)
    store.ping = real_ping  # type: ignore[method-assign]
    assert sandbox.killed == [run_id]  # containers killed
    assert sandbox.cancelled  # the run's tasks were cancelled
    assert stops == [(run_id, AutoRule.K005)]
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert any(e["kind"] == "auto_stop" and e["data"]["rule"] == "K-005" for e in events)
    assert "1-0" not in stream.acked  # type: ignore[attr-defined]  # redelivered when SQLite is back
    run = await store.get(run_id)
    assert run is not None
    assert run.status.value != "FINISHED"  # never claims a finished run it could not record


async def test_k005_a_brief_blip_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses  # noqa: PLC0415

    monkeypatch.setattr(auto, "STORE_DOWN_S", 0.6)
    monkeypatch.setattr(auto, "STORE_PROBE_EVERY_S", 0.05)
    store, run_id = await _store_with_run(tmp_path)
    real_ping = store.ping
    calls = {"n": 0}

    async def blip() -> None:
        calls["n"] += 1
        if 3 <= calls["n"] <= 5:  # a short outage, well under the limit
            raise sqlite3.OperationalError("database is locked")
        await real_ping()

    store.ping = blip  # type: ignore[method-assign]
    d = dataclasses.replace(deps(tmp_path, sandbox=BlockingSandbox(block=False)))
    stream = FakeStream(new=[("1-0", run_id)])
    await asyncio.wait_for(RunConsumer(stream, store, d, "c1").poll_once(), 30)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome != "STORE_DOWN"
    assert "1-0" in stream.acked  # type: ignore[attr-defined]


# ---- who pressed it is recorded ----------------------------------------------------------------


async def test_every_engage_records_its_actor_and_the_level_before(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    (tmp_path / "t").mkdir(exist_ok=True)
    (tmp_path / "t" / f"{RUN}.jsonl").touch()
    await rig.switch.engage(KillLevel.PAUSE, RUN, actor="monitor")
    result = await rig.switch.engage(KillLevel.STOP, RUN, actor="cli")
    assert (result.actor, result.previous) == ("cli", "pause")
    engaged = [e["data"] for e in rig.events() if e["kind"] == "kill_engaged"]
    assert [(d["actor"], d["previous"]) for d in engaged] == [("monitor", None), ("cli", "pause")]

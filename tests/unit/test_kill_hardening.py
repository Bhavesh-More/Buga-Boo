"""Kill switch, hardened (review of C20): an unsigned kill only tightens; a Redis outage never
lets a write through, never orphans a run and never crashes the worker; pause holds before the
report too and does not burn the wall-time budget; a forge outage during revoke is reported."""

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import redis.exceptions

from bugaboo.forge.client import ForgeUnavailableError, GiteaClient, RetryPolicy
from bugaboo.gateway.intents import IntentStatus
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.kill.revoke import ForgeRevoker
from bugaboo.kill.switch import (
    KillFlagUnavailableError,
    KillLevel,
    KillState,
    KillSwitch,
    MemoryKillStore,
    RedisKillStore,
)
from bugaboo.pipeline.stage import RunTrace, stage_node
from bugaboo.pipeline.state import Outcome, RunRef, RunState, Stage
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, REPO, deps
from tests.unit.test_gateway import FakeExecutor
from tests.unit.test_kill import BlockingSandbox, FakeRedis, _setup, gw, prop
from tests.unit.test_sandbox_flags import LIMITS, FakeDocker, _runner


class FlakyStore(MemoryKillStore):
    """A kill store whose backend is down for the first ``down`` reads (or always)."""

    def __init__(self, down: int | None = None) -> None:
        super().__init__()
        self.down = down
        self.reads = 0

    async def get(self, run_id: str | None = None) -> KillState | None:
        self.reads += 1
        if self.down is None or self.reads <= self.down:
            raise KillFlagUnavailableError("ConnectionError")
        return await super().get(run_id)

    async def set(self, state: KillState) -> None:
        if self.down is None:
            raise KillFlagUnavailableError("ConnectionError")
        await super().set(state)


# -- engage ---------------------------------------------------------------------------------


@pytest.mark.parametrize("strong", [KillLevel.STOP, KillLevel.REVOKE])
async def test_an_unsigned_pause_never_weakens_an_engaged_stop(
    tmp_path: Path, strong: KillLevel
) -> None:
    store = MemoryKillStore()
    switch = KillSwitch(store, gw(tmp_path, FakeExecutor(), store).intents, tmp_path)
    await switch.engage(strong)
    result = await switch.engage(KillLevel.PAUSE)
    assert result.level is strong
    assert "kept" in result.notes[0]
    assert (await store.get(None)).level is strong


async def test_a_run_pause_does_not_hide_a_global_stop(tmp_path: Path) -> None:
    store = MemoryKillStore()
    switch = KillSwitch(store, gw(tmp_path, FakeExecutor(), store).intents, tmp_path)
    await switch.engage(KillLevel.STOP)
    await switch.engage(KillLevel.PAUSE, "run-k")
    assert (await store.get("run-k")).level is KillLevel.STOP


async def test_stop_with_redis_down_still_voids_every_pending_intent(tmp_path: Path) -> None:
    store = FlakyStore(down=None)
    g = gw(tmp_path, FakeExecutor(), store)  # type: ignore[arg-type]
    pending = await g.intents.record(prop())
    result = await KillSwitch(store, g.intents, tmp_path).engage(KillLevel.STOP)
    assert result.flag_set is False
    assert result.cancelled_intents == 1
    assert (await g.intents.get(pending.intent_id)).status is IntentStatus.CANCELLED


async def test_redis_errors_become_one_typed_error() -> None:
    class Down(FakeRedis):
        async def mget(self, keys: list[str]) -> list[str | None]:
            raise redis.exceptions.ConnectionError("down")

        async def set(self, name: str, value: str, ex: int | None = None) -> bool:
            raise OSError("down")

    store = RedisKillStore(Down())
    with pytest.raises(KillFlagUnavailableError):
        await store.get("r")
    with pytest.raises(KillFlagUnavailableError):
        await store.set(KillState(level=KillLevel.STOP, at=1.0))


# -- the gateway fails closed but recoverable ------------------------------------------------


async def test_gateway_holds_writes_while_the_flag_is_unreadable(tmp_path: Path) -> None:
    ex, store = FakeExecutor(), FlakyStore(down=1)
    g = gw(tmp_path, ex, store)  # type: ignore[arg-type]
    held = await g.submit(prop(), CTX)
    assert held.verdict is Verdict.DENY
    assert RuleId.KILL_PAUSED in {d.rule for d in held.decisions}
    assert held.intent.status is IntentStatus.PENDING  # not cancelled for a Redis blip
    assert ex.calls == []
    again = await g.submit(prop(), CTX)  # Redis is back
    assert again.intent.status is IntentStatus.EXECUTED
    assert ex.calls == [("comment", "evidence")]


# -- the worker never orphans or crashes ------------------------------------------------------


async def test_a_kill_flag_outage_neither_crashes_nor_orphans_the_run(tmp_path: Path) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, store, run_id, _, _, _ = await _setup(tmp_path, sandbox)
    consumer.kill = FlakyStore(down=None)
    consumer.deps = dataclasses.replace(consumer.deps, kill=consumer.kill)
    await asyncio.wait_for(consumer.poll_once(), 30)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome not in {None, Outcome.KILLED.value}  # it ran to a real outcome
    assert "1-0" in consumer.stream.acked  # type: ignore[attr-defined]


async def test_a_broken_watcher_falls_back_to_waiting_for_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, store, run_id, _, _, _ = await _setup(tmp_path, sandbox)

    async def broken(run_id: str) -> KillState:
        raise RuntimeError("watcher bug")

    monkeypatch.setattr(consumer, "_watch", broken)
    await asyncio.wait_for(consumer.poll_once(), 30)
    run = await store.get(run_id)
    assert run is not None
    assert run.status.value == "FINISHED"
    assert run.outcome != Outcome.KILLED.value


async def test_kill_waits_for_the_task_without_swallowing_its_own_cancellation(
    tmp_path: Path,
) -> None:
    consumer, _, run_id, _, _, _ = await _setup(tmp_path, BlockingSandbox())

    async def slow_to_unwind() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            await asyncio.sleep(2)
            raise

    run_task = asyncio.create_task(slow_to_unwind())
    await asyncio.sleep(0)
    flag = KillState(level=KillLevel.STOP, run_id=run_id, at=time.time())
    killer = asyncio.create_task(consumer._killed(run_id, flag, run_task))
    await asyncio.sleep(0.2)
    killer.cancel()  # the worker itself shuts down mid-kill: that must propagate
    with pytest.raises(asyncio.CancelledError):
        await killer
    run_task.cancel()


# -- pause: before the report too, and off the wall-time clock --------------------------------


def _state() -> RunState:
    ref = RunRef(run_id="run-p", repo=REPO, pr_number=1, base_sha=BASE, head_sha=HEAD)
    return RunState(ref=ref)


async def test_pause_holds_before_the_report_stage(tmp_path: Path) -> None:
    store = MemoryKillStore()
    d = dataclasses.replace(deps(tmp_path), kill=store)
    calls: list[str] = []

    async def body(state: RunState, deps: Any, trace: RunTrace) -> dict[str, Any]:
        calls.append("report")
        return {}

    await store.set(KillState(level=KillLevel.PAUSE, at=time.time()))
    node = stage_node(Stage.REPORT, body, d, RunTrace(d, "run-p"))
    task = asyncio.create_task(node(_state()))
    await asyncio.sleep(0.4)
    assert calls == []  # the evidence comment waits instead of being held and lost
    await store.clear(None)
    await asyncio.wait_for(task, 5)
    assert calls == ["report"]


async def test_time_spent_paused_does_not_burn_the_wall_time_budget(tmp_path: Path) -> None:
    from bugaboo.gateway.budget import BudgetLimits  # noqa: PLC0415

    store = MemoryKillStore()
    d = dataclasses.replace(deps(tmp_path), kill=store)
    trace = RunTrace(d, "run-p")

    async def body(state: RunState, deps: Any, trace: RunTrace) -> dict[str, Any]:
        return {"detail": "ran"}

    limits = BudgetLimits(tokens=10, usd=1, attempts=1, wall_time_s=1, diff_lines=60)
    state = _state().model_copy(update={"budgets": limits})
    await store.set(KillState(level=KillLevel.PAUSE, at=time.time()))
    task = asyncio.create_task(stage_node(Stage.LOCALIZE, body, d, trace)(state))
    await asyncio.sleep(1.3)  # paused longer than the whole wall-time budget
    await store.clear(None)
    out = await asyncio.wait_for(task, 5)
    assert out.get("outcome") is None
    assert out["detail"] == "ran"
    kinds = [
        json.loads(ln)["kind"]
        for ln in (tmp_path / "traces" / "run-p.jsonl").read_text().splitlines()
    ]
    assert "budget_exhausted" not in kinds


async def test_an_unreadable_flag_does_not_hold_a_stage(tmp_path: Path) -> None:
    d = dataclasses.replace(deps(tmp_path), kill=FlakyStore(down=None))

    async def body(state: RunState, deps: Any, trace: RunTrace) -> dict[str, Any]:
        return {"detail": "ran"}

    out = await asyncio.wait_for(
        stage_node(Stage.LOCALIZE, body, d, RunTrace(d, "run-p"))(_state()), 5
    )
    assert out["detail"] == "ran"


# -- revoke when the forge is unreachable ---------------------------------------------------


async def test_revoke_token_transport_errors_are_forge_errors() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = GiteaClient(
        "http://gitea:3000",
        "t",
        retry=RetryPolicy(max_attempts=1),
        transport=httpx.MockTransport(down),
    )
    with pytest.raises(ForgeUnavailableError):
        await client.revoke_token("bugaboo-bot", "pw", "bugaboo-gateway")


async def test_revoker_reports_a_forge_outage_and_still_drops_the_token(tmp_path: Path) -> None:
    (tmp_path / "forge_token").write_text("tok")
    (tmp_path / "bot_password").write_text("pw")

    class Holder:
        dropped = False

        def drop_token(self) -> None:
            self.dropped = True

    class Down:
        async def revoke_token(self, username: str, password: str, token_name: str) -> bool:
            raise ForgeUnavailableError("down", 503)

    holder = Holder()
    note = await ForgeRevoker(holder, Down(), tmp_path / "forge_token", "bugaboo-bot")()
    assert holder.dropped
    assert not (tmp_path / "forge_token").exists()
    assert "FAILED" in note.detail
    assert note.status.value == "REVOKE_FAILED"  # never REVOKED without Gitea's confirmation


# -- no orphan containers (found live: a kill during container create left one behind) -------


class SlowCreateDocker(FakeDocker):
    """Container create takes a while (Docker creates it before answering)."""

    def __init__(self) -> None:
        super().__init__()
        self.listed: list[dict[str, Any]] = []
        self.create_started = asyncio.Event()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1.47")
        if path == "/containers/create":
            self.calls.append(f"POST {path}")
            self.create_started.set()
            await asyncio.sleep(0.3)
            return httpx.Response(201, json={"Id": "d" * 64})
        if path == "/containers/json":
            self.calls.append(f"GET {path}?{request.url.query.decode()}")
            return httpx.Response(200, json=self.listed)
        return await super().handle(request)


async def test_a_kill_during_container_create_leaves_no_container(tmp_path: Path) -> None:
    fake = SlowCreateDocker()
    runner = _runner(fake, LIMITS)
    task = asyncio.create_task(runner.run(tmp_path, ("pytest",), run_id="run-k"))
    await asyncio.wait_for(fake.create_started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert f"DELETE /containers/{'d' * 64}" in fake.calls
    assert not any(c.endswith("/start") for c in fake.calls)


async def test_kill_run_also_removes_containers_it_never_tracked(tmp_path: Path) -> None:
    fake = SlowCreateDocker()
    fake.listed = [{"Id": "e" * 64, "State": "created"}]
    runner = _runner(fake, LIMITS)
    assert await runner.kill_run("run-k") == 1
    listing = next(c for c in fake.calls if c.startswith("GET /containers/json"))
    assert "bugaboo.run_id%3Drun-k" in listing or "bugaboo.run_id=run-k" in listing
    assert f"DELETE /containers/{'e' * 64}" in fake.calls

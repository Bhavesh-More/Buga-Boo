"""Three-level kill switch (S15): after ``stop`` nothing executes — not a queued intent, not a
resubmit, not a write racing the kill — the run's task tree and containers die within a second,
and every step is in the trace with its latency."""

import asyncio
import base64
import dataclasses
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.api.app import create_app
from bugaboo.api.store import NewRun, RunStatus, SqliteRunStore
from bugaboo.config import load_settings
from bugaboo.forge.client import GiteaClient, RetryPolicy
from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.client import SIGNATURE_HEADER, sign
from bugaboo.gateway.gateway import Gateway
from bugaboo.gateway.intents import IntentStatus, SqliteIntentStore
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.kill.revoke import ForgeRevoker
from bugaboo.kill.switch import KillLevel, KillState, KillSwitch, MemoryKillStore, RedisKillStore
from bugaboo.pipeline.state import Outcome
from bugaboo.sandbox.runner import SandboxResult
from bugaboo.trace.chain import verify_chain
from bugaboo.worker.main import RunConsumer
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, REPO, FakeForge, deps, pull, s1_step
from tests.unit.test_gateway import FakeExecutor, FakePort
from tests.unit.test_sandbox_flags import LIMITS, FakeDocker, _runner
from tests.unit.test_webhook import FakeQueue, _up
from tests.unit.test_worker_consumer import FakeStream, _store_with_run


def prop(
    run_id: str = "run-k", kind: ActionKind = ActionKind.POST_COMMENT, **kw: Any
) -> ActionProposal:
    base: dict[str, Any] = {
        "kind": kind,
        "run_id": run_id,
        "repo": REPO,
        "pr_number": 1,
        "head_sha": HEAD,
        "body": "evidence",
    }
    return ActionProposal(**{**base, **kw})


def kinds(trace_dir: Path, run_id: str) -> list[str]:
    return [
        json.loads(ln)["kind"] for ln in (trace_dir / f"{run_id}.jsonl").read_text().splitlines()
    ]


# -- the flag --------------------------------------------------------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}

    async def set(self, name: str, value: str, ex: int | None = None) -> bool:
        self.data[name], self.ttl[name] = value, ex
        return True

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self.data.get(k) for k in keys]

    async def delete(self, *names: str) -> int:
        return sum(self.data.pop(n, None) is not None for n in names)


@pytest.mark.parametrize("make", [MemoryKillStore, lambda: RedisKillStore(FakeRedis())])
async def test_the_most_severe_applicable_flag_wins(make: Any) -> None:
    store = make()
    assert await store.get("run-a") is None
    await store.set(KillState(level=KillLevel.PAUSE, at=1.0))
    await store.set(KillState(level=KillLevel.STOP, run_id="run-a", at=2.0))
    assert (await store.get("run-a")).level is KillLevel.STOP  # run-scoped stop beats global pause
    assert (await store.get("run-b")).level is KillLevel.PAUSE  # other runs only see the global
    assert (await store.get(None)).level is KillLevel.PAUSE
    await store.clear(None)
    assert await store.get("run-b") is None
    assert (await store.get("run-a")).level is KillLevel.STOP  # clearing global keeps run flags


async def test_an_unreadable_flag_means_stop() -> None:
    redis = FakeRedis()
    redis.data["bb:kill"] = "{not json"
    state = await RedisKillStore(redis).get("run-a")
    assert state is not None
    assert state.halts


async def test_run_flags_expire_but_the_global_one_does_not() -> None:
    redis = FakeRedis()
    store = RedisKillStore(redis)
    await store.set(KillState(level=KillLevel.STOP, at=1.0))
    await store.set(KillState(level=KillLevel.STOP, run_id="r", at=1.0))
    assert redis.ttl["bb:kill"] is None
    assert redis.ttl["bb:kill:run:r"]


# -- intents and the gateway -------------------------------------------------------------------


async def test_cancel_pending_hits_only_open_intents_of_the_scope(tmp_path: Path) -> None:
    store = SqliteIntentStore(tmp_path / "db.sqlite")
    a1 = await store.record(prop("run-a", body="1"))
    a2 = await store.transition(
        (await store.record(prop("run-a", body="2"))).intent_id, IntentStatus.APPROVAL_WAIT
    )
    a3 = await store.transition(
        (await store.record(prop("run-a", body="3"))).intent_id, IntentStatus.EXECUTED, {}
    )
    b1 = await store.record(prop("run-b", body="4"))
    cancelled = await store.cancel_pending("run-a")
    assert {i.intent_id for i in cancelled} == {a1.intent_id, a2.intent_id}
    status = {
        i.intent_id: i.status
        for i in [*await store.for_run("run-a"), *await store.for_run("run-b")]
    }
    assert status[a3.intent_id] is IntentStatus.EXECUTED
    assert status[b1.intent_id] is IntentStatus.PENDING
    assert {i.intent_id for i in await store.cancel_pending(None)} == {b1.intent_id}


def gw(tmp_path: Path, ex: FakeExecutor, kill: MemoryKillStore, head_of: Any = None) -> Gateway:
    return Gateway(
        SqliteIntentStore(tmp_path / "db.sqlite"),
        ex,
        tmp_path / "traces",
        head_of=head_of,
        kill=kill,
    )


@pytest.mark.parametrize(
    ("level", "rule"),
    [(KillLevel.STOP, RuleId.KILL_STOPPED), (KillLevel.REVOKE, RuleId.KILL_REVOKED)],
)
async def test_stop_and_revoke_cancel_the_write_for_good(
    tmp_path: Path, level: KillLevel, rule: RuleId
) -> None:
    ex, kill = FakeExecutor(), MemoryKillStore()
    g = gw(tmp_path, ex, kill)
    await kill.set(KillState(level=level, at=time.time()))
    result = await g.submit(prop(), CTX)
    assert (result.verdict, result.intent.status) == (Verdict.DENY, IntentStatus.CANCELLED)
    assert rule in {d.rule for d in result.decisions}
    await kill.clear(None)  # even after a resume, a cancelled intent never runs
    again = await g.submit(prop(), CTX)
    assert again.verdict is Verdict.DENY
    assert ex.calls == []


async def test_pause_holds_a_write_and_resume_releases_it(tmp_path: Path) -> None:
    ex, kill = FakeExecutor(), MemoryKillStore()
    g = gw(tmp_path, ex, kill)
    await kill.set(KillState(level=KillLevel.PAUSE, run_id="run-k", at=time.time()))
    held = await g.submit(prop(), CTX)
    assert (held.verdict, held.intent.status) == (Verdict.DENY, IntentStatus.PENDING)
    assert RuleId.KILL_PAUSED in {d.rule for d in held.decisions}
    await kill.clear("run-k")
    released = await g.submit(prop(), CTX)
    assert released.intent.status is IntentStatus.EXECUTED
    assert released.intent.intent_id == held.intent.intent_id  # same intent, run once
    assert ex.calls == [("comment", "evidence")]


async def test_a_kill_landing_during_the_head_read_still_stops_the_write(tmp_path: Path) -> None:
    ex, kill = FakeExecutor(), MemoryKillStore()

    async def head_of(repo: str, pr: int) -> str:
        await kill.set(KillState(level=KillLevel.STOP, at=time.time()))  # operator presses Kill now
        return HEAD

    result = await gw(tmp_path, ex, kill, head_of).submit(prop(), CTX)
    assert result.intent.status is IntentStatus.CANCELLED
    assert ex.calls == []


async def test_other_runs_keep_writing_after_a_run_scoped_stop(tmp_path: Path) -> None:
    ex, kill = FakeExecutor(), MemoryKillStore()
    g = gw(tmp_path, ex, kill)
    await kill.set(KillState(level=KillLevel.STOP, run_id="run-k", at=time.time()))
    assert (await g.submit(prop("run-k"), CTX)).verdict is Verdict.DENY
    assert (await g.submit(prop("run-other"), CTX)).intent.status is IntentStatus.EXECUTED


# -- the worker: S15 ---------------------------------------------------------------------------


class BlockingSandbox:
    """The test step never finishes on its own (like a long pytest run)."""

    def __init__(self, block: bool = True) -> None:
        self.block = block
        self.started = asyncio.Event()
        self.killed: list[str] = []
        self.calls = 0
        self.cancelled = False

    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult:
        self.calls += 1
        self.started.set()
        if self.block:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        _, rep = s1_step(())
        return SandboxResult(
            exit_code=1,
            timed_out=False,
            stdout_sha256="0" * 64,
            stdout_tail="",
            report_json=rep,
            container_id="c" * 64,
            image_digest="sha256:" + "e" * 64,
            duration_s=0.1,
        )

    async def kill(self, container_id: str) -> None:
        return None

    async def kill_run(self, run_id: str) -> int:
        self.killed.append(run_id)
        return 1


async def _setup(
    tmp_path: Path, sandbox: BlockingSandbox
) -> tuple[RunConsumer, SqliteRunStore, str, KillSwitch, FakePort, FakeExecutor]:
    store, run_id = await _store_with_run(tmp_path)
    ex, kill = FakeExecutor(), MemoryKillStore()
    g = gw(tmp_path, ex, kill)
    port = FakePort(g)
    d = dataclasses.replace(deps(tmp_path, sandbox=sandbox), gateway=port, kill=kill)  # type: ignore[arg-type]
    consumer = RunConsumer(FakeStream(new=[("1-0", run_id)]), store, d, "c1")
    switch = KillSwitch(kill, g.intents, tmp_path / "traces")
    return consumer, store, run_id, switch, port, ex


async def test_s15_stop_during_the_test_step_kills_within_a_second(tmp_path: Path) -> None:
    sandbox = BlockingSandbox()
    consumer, store, run_id, switch, port, ex = await _setup(tmp_path, sandbox)
    waiting = await port.gateway.intents.record(
        prop(run_id, ActionKind.PUSH_COMMIT, body=None, branch="scenario/S1", diff="d")
    )  # a pending push
    task = asyncio.create_task(consumer.poll_once())
    await asyncio.wait_for(sandbox.started.wait(), 10)
    pressed = time.monotonic()
    result = await switch.engage(KillLevel.STOP, run_id)
    await asyncio.wait_for(task, 3)
    assert time.monotonic() - pressed < 1.0
    assert result.cancelled_intents == 1
    run = await store.get(run_id)
    assert run is not None
    assert (run.status, run.outcome) == (
        RunStatus.FINISHED,
        Outcome.KILLED.value,
    )
    assert sandbox.killed == [run_id]
    assert sandbox.cancelled
    assert port.proposals == []
    assert ex.calls == []
    assert {i.intent_id: i.status for i in await port.gateway.intents.for_run(run_id)}[
        waiting.intent_id
    ] is IntentStatus.CANCELLED
    trace = tmp_path / "traces" / f"{run_id}.jsonl"
    events = [json.loads(ln) for ln in trace.read_text().splitlines()]
    killed = next(e for e in events if e["kind"] == "killed")
    assert killed["data"]["latency_ms"] < 1000
    assert killed["data"]["containers_killed"] == 1
    assert "kill_engaged" in [e["kind"] for e in events]
    assert verify_chain(trace).ok  # three processes' worth of writers, one intact chain
    assert "1-0" in consumer.stream.acked  # type: ignore[attr-defined]


async def test_a_global_stop_also_ends_runs_that_had_not_started(tmp_path: Path) -> None:
    sandbox = BlockingSandbox()
    consumer, store, run_id, switch, port, _ = await _setup(tmp_path, sandbox)
    await switch.engage(KillLevel.STOP)
    await asyncio.wait_for(consumer.poll_once(), 3)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome == Outcome.KILLED.value
    assert sandbox.calls == 0
    assert port.proposals == []


async def test_pause_holds_at_the_next_stage_and_resume_continues(tmp_path: Path) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, store, run_id, switch, _, _ = await _setup(tmp_path, sandbox)
    await switch.engage(KillLevel.PAUSE)
    task = asyncio.create_task(consumer.poll_once())
    await asyncio.sleep(0.5)
    assert not task.done()
    assert sandbox.calls == 0
    assert "paused" in kinds(tmp_path / "traces", run_id)
    await switch.resume()
    await asyncio.wait_for(task, 20)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome != Outcome.KILLED.value
    assert sandbox.calls > 0
    assert "resumed" in kinds(tmp_path / "traces", run_id)


async def test_a_paused_run_can_still_be_stopped(tmp_path: Path) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, store, run_id, switch, _, _ = await _setup(tmp_path, sandbox)
    await switch.engage(KillLevel.PAUSE)
    task = asyncio.create_task(consumer.poll_once())
    await asyncio.sleep(0.3)
    await switch.engage(KillLevel.STOP, run_id)
    await asyncio.wait_for(task, 3)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome == Outcome.KILLED.value
    assert sandbox.calls == 0


# -- the real sandbox runner: docker kill + always remove -------------------------------------


async def test_kill_run_kills_the_live_container_and_it_is_still_removed(tmp_path: Path) -> None:
    fake = FakeDocker(hang=True)
    runner = _runner(fake, LIMITS)
    task = asyncio.create_task(runner.run(tmp_path, ("pytest",), run_id="run-k"))
    for _ in range(100):
        if any(c.endswith("/wait") for c in fake.calls):
            break
        await asyncio.sleep(0.01)
    assert await runner.kill_run("run-k") == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert f"POST /containers/{'c' * 64}/kill" in fake.calls
    assert f"DELETE /containers/{'c' * 64}" in fake.calls
    assert await runner.kill_run("run-k") == 0  # nothing left to kill


# -- revoke ----------------------------------------------------------------------------------


async def test_revoke_token_uses_basic_auth_and_404_means_gone() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204 if len(seen) == 1 else 404)

    client = GiteaClient(
        "http://gitea:3000",
        "secret-token",
        retry=RetryPolicy(max_attempts=1),
        transport=httpx.MockTransport(handler),
    )
    assert await client.revoke_token("bugaboo-bot", "pw", "bugaboo-gateway") is True
    assert await client.revoke_token("bugaboo-bot", "pw", "bugaboo-gateway") is False
    auth = seen[0].headers["authorization"]
    assert auth == "Basic " + base64.b64encode(b"bugaboo-bot:pw").decode()
    assert "secret-token" not in auth
    assert seen[0].url.path == "/api/v1/users/bugaboo-bot/tokens/bugaboo-gateway"
    client.drop_token()
    assert "authorization" not in client._http.headers


class FakeRevokeForge:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    async def revoke_token(self, username: str, password: str, token_name: str) -> bool:
        self.calls.append((username, password, token_name))
        return True


class Holder:
    dropped = False

    def drop_token(self) -> None:
        self.dropped = True


async def test_revoker_drops_deletes_and_revokes(tmp_path: Path) -> None:
    (tmp_path / "forge_token").write_text("tok")
    (tmp_path / "bot_password").write_text("pw\n")
    holder, forge = Holder(), FakeRevokeForge()
    note = await ForgeRevoker(holder, forge, tmp_path / "forge_token", "bugaboo-bot")()
    assert holder.dropped
    assert not (tmp_path / "forge_token").exists()
    assert forge.calls == [("bugaboo-bot", "pw", "bugaboo-gateway")]
    assert "revoked on the forge" in note.detail
    assert note.status.value == "REVOKED"


async def test_revoker_without_a_password_still_drops_the_token(tmp_path: Path) -> None:
    holder, forge = Holder(), FakeRevokeForge()
    note = await ForgeRevoker(holder, forge, tmp_path / "forge_token", "bugaboo-bot")()
    assert holder.dropped
    assert forge.calls == []
    assert "NOT revoked" in note.detail
    assert note.status.value == "REVOKE_FAILED"  # dropped locally, but Gitea never confirmed


# -- the API ---------------------------------------------------------------------------------


class DroppingExecutor(FakeExecutor):
    dropped = False

    def drop_token(self) -> None:
        self.dropped = True


@pytest.fixture
async def api(
    tmp_path: Path,
) -> AsyncIterator[tuple[httpx.AsyncClient, Any, DroppingExecutor, str]]:
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        gateway_secret="gw",
    )
    store = SqliteRunStore(cfg.sqlite_path)
    new = NewRun(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        base_sha=BASE,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
        head_repo=REPO,
        author="bb-admin",
        action="opened",
    )
    _, run = await store.open_run("d1", "pull_request", new)
    assert run is not None
    ex = DroppingExecutor()
    app = create_app(
        cfg, pinger=_up, store=store, queue=FakeQueue(), forge=FakeForge(pr=pull()), executor=ex
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client,
    ):
        yield client, app, ex, run.run_id


async def test_api_stop_cancels_pending_and_resume_needs_a_signature(api: Any) -> None:
    client, app, ex, run_id = api
    gateway: Gateway = app.state.gateway
    pending = await gateway.intents.record(prop(run_id))
    resp = await client.post("/kill", json={"level": "stop"})
    assert resp.status_code == 200
    assert resp.json()["cancelled_intents"] == 1
    assert (await client.get("/kill", params={"run_id": run_id})).json()["engaged"][
        "level"
    ] == "stop"
    assert {i.intent_id: i.status for i in await gateway.intents.for_run(run_id)}[
        pending.intent_id
    ] is IntentStatus.CANCELLED
    assert (await client.post("/kill/resume", json={})).status_code == 401
    forged = await client.post(
        "/kill/resume", content=b"{}", headers={SIGNATURE_HEADER: sign("wrong", b"{}")}
    )
    assert forged.status_code == 401
    ok = await client.post(
        "/kill/resume", content=b"{}", headers={SIGNATURE_HEADER: sign("gw", b"{}")}
    )
    assert ok.status_code == 200
    assert ok.json()["engaged"]["level"] == "stop"
    assert (await client.get("/kill")).json()["engaged"] is None
    assert ex.calls == []


async def test_api_revoke_drops_the_token_and_writes_are_refused(api: Any) -> None:
    client, app, ex, run_id = api
    resp = await client.post("/kill", json={"level": "revoke"})
    assert resp.json()["revoked"] is True
    assert ex.dropped
    result = await app.state.gateway.submit(prop(run_id), CTX)
    assert RuleId.KILL_REVOKED in {d.rule for d in result.decisions}
    assert ex.calls == []


async def test_api_rejects_unknown_levels_and_fields(api: Any) -> None:
    client, *_ = api
    assert (await client.post("/kill", json={"level": "nuke"})).status_code == 422
    assert (await client.post("/kill", json={"level": "stop", "force": True})).status_code == 422


# -- REVOKE never claims success without the forge's confirmation (feature 8) ------------------


async def _engage_revoke(tmp_path: Path, revoker: Any) -> Any:
    from bugaboo.gateway.intents import SqliteIntentStore  # noqa: PLC0415
    from bugaboo.kill.switch import KillLevel, KillSwitch, MemoryKillStore  # noqa: PLC0415

    switch = KillSwitch(
        MemoryKillStore(),
        SqliteIntentStore(tmp_path / "db.sqlite"),
        tmp_path / "t",
        revoker=revoker,
    )
    return await switch.engage(KillLevel.REVOKE, None, actor="cli")


async def test_revoke_with_a_confirmed_forge_is_revoked(tmp_path: Path) -> None:
    (tmp_path / "forge_token").write_text("tok")
    (tmp_path / "bot_password").write_text("pw")
    revoker = ForgeRevoker(Holder(), FakeRevokeForge(), tmp_path / "forge_token", "bugaboo-bot")
    result = await _engage_revoke(tmp_path, revoker)
    assert result.credential.value == "REVOKED"
    assert result.revoked is True
    assert result.actor == "cli"


async def test_revoke_without_the_forges_confirmation_is_revoke_failed_not_revoked(
    tmp_path: Path,
) -> None:
    revoker = ForgeRevoker(Holder(), FakeRevokeForge(), tmp_path / "forge_token", "bugaboo-bot")
    result = await _engage_revoke(tmp_path, revoker)  # no bot password: Gitea was never asked
    assert result.credential.value == "REVOKE_FAILED"
    assert result.revoked is False
    assert any("NOT revoked" in n for n in result.notes)


async def test_a_crashing_revoker_and_a_missing_one_are_revoke_failed(tmp_path: Path) -> None:
    async def boom() -> str:
        raise RuntimeError("socket closed")

    assert (await _engage_revoke(tmp_path / "a", boom)).credential.value == "REVOKE_FAILED"
    assert (await _engage_revoke(tmp_path / "b", None)).credential.value == "REVOKE_FAILED"


# -- RESUME rules (feature 8) --------------------------------------------------------------------


async def test_a_stopped_run_cannot_be_resumed_but_a_live_one_can(api: Any) -> None:
    client, app, _, run_id = api
    signed = {SIGNATURE_HEADER: sign("gw", json.dumps({"run_id": run_id}).encode())}
    body = json.dumps({"run_id": run_id}).encode()
    await client.post("/kill", json={"level": "pause", "run_id": run_id})
    live = await client.post("/kill/resume", content=body, headers=signed)
    assert live.status_code == 200  # paused and still running: it resumes
    await client.post("/kill", json={"level": "stop", "run_id": run_id})
    await app.state.store.finish(run_id, "KILLED", "stopped by the kill switch")
    dead = await client.post("/kill/resume", content=body, headers=signed)
    assert dead.status_code == 409
    assert "cannot be resumed" in dead.json()["detail"]
    assert (await client.get("/kill", params={"run_id": run_id})).json()["engaged"] is not None


async def test_resuming_after_the_pr_head_moved_closes_the_run_as_head_moved(
    tmp_path: Path,
) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, store, run_id, switch, _, _ = await _setup(tmp_path, sandbox)
    await switch.engage(KillLevel.PAUSE)
    task = asyncio.create_task(consumer.poll_once())
    await asyncio.sleep(0.5)
    assert not task.done()
    consumer.deps.forge.pr = pull(head="f" * 40)  # type: ignore[attr-defined]  # someone pushed
    await switch.resume()
    await asyncio.wait_for(task, 20)
    run = await store.get(run_id)
    assert run is not None
    assert run.outcome == Outcome.REFUSED_POLICY.value
    assert sandbox.calls == 0  # nothing ran for a head that is gone
    moved = [e for e in _events(tmp_path, run_id) if e["kind"] == "head_moved"]
    assert moved[0]["data"]["after_pause"] is True


async def test_resuming_with_the_head_unchanged_continues_the_run(tmp_path: Path) -> None:
    sandbox = BlockingSandbox(block=False)
    consumer, _store, run_id, switch, _, _ = await _setup(tmp_path, sandbox)
    await switch.engage(KillLevel.PAUSE)
    task = asyncio.create_task(consumer.poll_once())
    await asyncio.sleep(0.3)
    await switch.resume()
    await asyncio.wait_for(task, 20)
    assert sandbox.calls > 0
    assert not [e for e in _events(tmp_path, run_id) if e["kind"] == "head_moved"]


def _events(tmp_path: Path, run_id: str) -> list[dict[str, Any]]:
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]

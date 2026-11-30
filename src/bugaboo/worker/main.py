"""Worker loop: picks runs off the queue and drives the pipeline graph in an asyncio TaskGroup.

Build plan: "Technical architecture" ("asyncio task groups give clean cancellation of all
workers") and WOW feature 4 (kill cancels the task tree, C20). Runs are consumed from the
``bb:runs`` stream with a consumer group, so a run is acknowledged only after it has a
terminal outcome, and a restarted worker first finishes its own pending entries.

The worker holds no forge token: it reads the forge anonymously and will propose writes to
the gateway (C11).
"""

from __future__ import annotations

import asyncio
import socket
import sqlite3
import time
from pathlib import Path
from typing import Any, Protocol

import redis
import redis.asyncio as aioredis

from bugaboo.api.queue import RUNS_STREAM
from bugaboo.api.store import Run, RunStatus, RunStore, SqliteRunStore
from bugaboo.config import Settings, TregMode, get_settings
from bugaboo.decisions.build import build_provider
from bugaboo.forge.client import GiteaClient
from bugaboo.gateway.client import GatewayClient
from bugaboo.kill import auto
from bugaboo.kill.switch import (
    WATCH_EVERY_S,
    KillFlagUnavailableError,
    KillState,
    KillStore,
    RedisKillStore,
)
from bugaboo.llm.client import build_client
from bugaboo.log import configure_logging, get_logger
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.state import Outcome, RunRef
from bugaboo.sandbox.runner import DockerSandboxRunner
from bugaboo.sandbox.workspace import Workspaces
from bugaboo.tools.research import ResearchClient
from bugaboo.trace import bus
from bugaboo.trace.chain import TraceWriter

log = get_logger(__name__)

HEARTBEAT_FILE = Path("/tmp/bugaboo-worker-heartbeat")  # noqa: S108 - container-local liveness file
HEARTBEAT_EVERY_S = 5.0
HEARTBEAT_STALE_S = 30.0
GROUP = "bb-workers"
BLOCK_MS = 5000
# The Redis socket must outlive a blocking XREADGROUP, or every idle poll times out.
SOCKET_TIMEOUT_S = BLOCK_MS / 1000 + 10
RETRY_DELAY_S = 2.0
TRANSIENT_REDIS = (aioredis.ConnectionError, aioredis.TimeoutError, TimeoutError, OSError)

Entry = tuple[str, dict[str, str]]


class Stream(Protocol):
    """The subset of Redis stream commands the consumer needs (fakeable in tests)."""

    async def xgroup_create(self, name: str, groupname: str, id: str, mkstream: bool) -> Any: ...

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int,
        block: int | None,
    ) -> Any: ...

    async def xack(self, name: str, groupname: str, *ids: str) -> Any: ...


def _decode(raw: Any) -> list[Entry]:
    """Redis XREADGROUP reply -> [(entry_id, fields)] with bytes decoded."""
    entries: list[Entry] = []
    for _stream, items in raw or []:
        for entry_id, fields in items:
            eid = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
            decoded = {
                (k.decode() if isinstance(k, bytes) else str(k)): (
                    v.decode() if isinstance(v, bytes) else str(v)
                )
                for k, v in (fields or {}).items()
            }
            entries.append((eid, decoded))
    return entries


def run_ref(run: Run) -> RunRef:
    return RunRef(
        run_id=run.run_id,
        repo=run.repo,
        pr_number=run.pr_number,
        base_sha=run.base_sha,
        head_sha=run.head_sha,
        head_ref=run.head_ref,
        base_ref=run.base_ref,
    )


KILL_GRACE_S = 5.0  # how long a cancelled run may take to unwind before we stop waiting
STORE_PROBE_TIMEOUT_S = 3.0
STORE_DOWN = "STORE_DOWN"  # not an outcome: the run was stopped but is not finished (no ack)


class RunConsumer:
    def __init__(self, stream: Stream, store: RunStore, deps: Deps, consumer: str) -> None:
        self.stream = stream
        self.store = store
        self.deps = deps
        self.consumer = consumer
        self.kill = deps.kill

    async def _watch(self, run_id: str) -> KillState:
        """Returns as soon as a stop or revoke applies to this run."""
        assert self.kill is not None
        while True:
            try:
                state = await self.kill.get(run_id)
            except KillFlagUnavailableError as exc:  # keep watching; the gateway still checks it
                log.warning("worker.kill_flag_unreadable", error=type(exc).__name__)
                state = None
            if state is not None and state.halts:
                return state
            await asyncio.sleep(WATCH_EVERY_S)

    async def _watch_store(self) -> None:
        """K-005: returns once SQLite has been unreachable for ``STORE_DOWN_S`` seconds.

        A probe that fails or hangs counts as down; one success resets the clock. A store with
        no ``ping`` (a test double) is never watched.
        """
        if getattr(self.store, "ping", None) is None:
            await asyncio.Event().wait()
            return
        down_since: float | None = None
        while True:
            try:
                await asyncio.wait_for(self.store.ping(), timeout=STORE_PROBE_TIMEOUT_S)
                down_since = None
            except (OSError, sqlite3.Error, TimeoutError):  # no answer in time is "down"
                down_since = down_since if down_since is not None else time.monotonic()
                if time.monotonic() - down_since >= auto.STORE_DOWN_S:
                    return
            await asyncio.sleep(auto.STORE_PROBE_EVERY_S)

    async def _store_down(
        self, run: Run, task: asyncio.Task[Any], watcher: asyncio.Task[Any] | None
    ) -> str:
        """K-005: cancel the run, say so in its trace, and leave the queue entry unacknowledged
        so the run is picked up again once SQLite is back. Never claims a finished run."""
        task.cancel()
        if watcher is not None:
            watcher.cancel()
        containers = await self.deps.sandbox.kill_run(run.run_id) if self.deps.sandbox else 0
        await asyncio.wait({task}, timeout=KILL_GRACE_S)
        detail = f"SQLite unreachable for {auto.STORE_DOWN_S:.0f} s: the worker stopped the run"
        path = self.deps.trace_dir / f"{run.run_id}.jsonl"
        await asyncio.to_thread(
            TraceWriter(path, run.run_id).append,
            "auto_stop",
            "kill",
            {"rule": auto.AutoRule.K005.value, "detail": detail, "containers_killed": containers},
        )
        if self.deps.auto_stop is not None:  # the API may still be up: fence the run there too
            await self.deps.auto_stop(run.run_id, auto.AutoRule.K005, detail)
        log.error("worker.store_unreachable", run_id=run.run_id, containers=containers)
        return STORE_DOWN

    async def _killed(self, run_id: str, flag: KillState, task: asyncio.Task[Any] | None) -> str:
        """Cancel the task tree, kill the run's containers, record the kill and its latency."""
        if task is not None:
            task.cancel()
        containers = await self.deps.sandbox.kill_run(run_id) if self.deps.sandbox else 0
        if task is not None:  # let it unwind (sandbox removal is shielded), but never for long
            done, _ = await asyncio.wait({task}, timeout=KILL_GRACE_S)
            if task in done and not task.cancelled() and task.exception() is not None:
                log.warning("worker.killed_run_error", run_id=run_id, error=repr(task.exception()))
        latency_ms = round((time.time() - flag.at) * 1000, 1)
        detail = f"stopped by the kill switch ({flag.level.value}); nothing more was written"
        path = self.deps.trace_dir / f"{run_id}.jsonl"
        await asyncio.to_thread(
            TraceWriter(path, run_id).append,
            "killed",
            "kill",
            {
                "level": flag.level.value,
                "latency_ms": latency_ms,
                "containers_killed": containers,
                "task_cancelled": task is not None,
            },
        )
        await self.store.finish(run_id, Outcome.KILLED.value, detail)
        log.warning(
            "worker.run_killed", run_id=run_id, latency_ms=latency_ms, containers=containers
        )
        return Outcome.KILLED.value

    async def _execute(self, run: Run, resume: dict[str, Any] | None = None) -> str:
        if self.kill is not None:
            try:
                flag = await self.kill.get(run.run_id)
            except KillFlagUnavailableError as exc:  # the watcher and the gateway keep checking
                log.warning("worker.kill_flag_unreadable", error=str(exc))
                flag = None
            if flag is not None and flag.halts:  # engaged before this run started
                return await self._killed(run.run_id, flag, None)
        await self.store.mark_running(run.run_id)
        log.info("worker.run_start", run_id=run.run_id, pr=run.pr_number)
        task = asyncio.create_task(run_pipeline(run_ref(run), self.deps, resume=resume))
        store_watch = asyncio.create_task(self._watch_store())
        watcher = asyncio.create_task(self._watch(run.run_id)) if self.kill is not None else None
        watching = {task, store_watch} | ({watcher} if watcher is not None else set())
        done, _ = await asyncio.wait(watching, return_when=asyncio.FIRST_COMPLETED)
        if task not in done:
            if store_watch in done:  # K-005: unsafe connectivity means stopping
                return await self._store_down(run, task, watcher)
            assert watcher is not None
            store_watch.cancel()
            if watcher.exception() is None:
                return await self._killed(run.run_id, watcher.result(), task)
            # The watcher itself broke: never orphan the run; the gateway still checks kill.
            log.warning("worker.kill_watch_failed", error=repr(watcher.exception()))
            await asyncio.wait({task})
        for extra in (store_watch, watcher):
            if extra is not None:
                extra.cancel()
        state = task.result()
        outcome = state.outcome.value if state.outcome else "UNKNOWN"
        if state.waiting_approval:  # interrupted at the approval step; resumable (C24)
            await self.store.mark_waiting(run.run_id, outcome, state.detail)
            log.info("worker.run_waiting", run_id=run.run_id, outcome=outcome)
            return outcome
        await self.store.finish(run.run_id, outcome, state.detail)
        log.info("worker.run_done", run_id=run.run_id, outcome=outcome)
        return outcome

    async def ensure_group(self) -> None:
        """Create the group at the stream start, so runs queued before the worker existed run."""
        try:
            await self.stream.xgroup_create(RUNS_STREAM, GROUP, id="0", mkstream=True)
        except aioredis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def read(self, pending: bool) -> list[Entry]:
        """``pending=True`` re-reads this consumer's unacknowledged entries (after a restart)."""
        raw = await self.stream.xreadgroup(
            GROUP,
            self.consumer,
            {RUNS_STREAM: "0" if pending else ">"},
            count=1,
            block=None if pending else BLOCK_MS,  # None: return at once (0 would block forever)
        )
        return _decode(raw)

    async def handle(self, entry_id: str, fields: dict[str, str]) -> str | None:
        """Run one queued run to a terminal outcome, then ack. Returns the outcome (or None)."""
        run_id = fields.get("run_id", "")
        run = await self.store.get(run_id) if run_id else None
        if run is None:
            log.warning("worker.unknown_run", entry=entry_id, run_id=run_id)
        elif fields.get("resume") == "approve":
            if run.status is RunStatus.WAITING_APPROVAL:
                resume = {"approver": fields.get("approver", "")}
                outcome = await self._execute(run, resume=resume)
                if outcome == STORE_DOWN:
                    return outcome  # unacknowledged: redelivered when SQLite is back
                await self.stream.xack(RUNS_STREAM, GROUP, entry_id)
                return outcome
            log.info("worker.resume_ignored", run_id=run_id, status=run.status.value)
        elif run.status in {RunStatus.FINISHED, RunStatus.WAITING_APPROVAL}:
            log.info("worker.already_finished", run_id=run_id, outcome=run.outcome)
        else:
            outcome = await self._execute(run)
            if outcome == STORE_DOWN:
                return outcome  # unacknowledged: redelivered when SQLite is back
            await self.stream.xack(RUNS_STREAM, GROUP, entry_id)
            return outcome
        await self.stream.xack(RUNS_STREAM, GROUP, entry_id)
        return None

    async def drain_pending(self) -> int:
        handled = 0
        while entries := await self.read(pending=True):
            for entry_id, fields in entries:
                await self.handle(entry_id, fields)
                handled += 1
        return handled

    async def poll_once(self) -> int:
        """Read and handle new entries once. Transient Redis errors are logged, not raised."""
        try:
            entries = await self.read(pending=False)
        except TRANSIENT_REDIS as exc:
            log.warning("worker.redis_unavailable", error=type(exc).__name__)
            await asyncio.sleep(RETRY_DELAY_S)
            return 0
        for entry_id, fields in entries:
            await self.handle(entry_id, fields)
        return len(entries)

    async def serve(self) -> None:
        await self.ensure_group()
        recovered = await self.drain_pending()
        if recovered:
            log.info("worker.recovered_pending", count=recovered)
        while True:
            await self.poll_once()


async def heartbeat(path: Path = HEARTBEAT_FILE) -> None:
    while True:
        await asyncio.to_thread(path.write_text, str(time.time()), encoding="utf-8")
        await asyncio.sleep(HEARTBEAT_EVERY_S)


def build_deps(settings: Settings, kill: KillStore | None = None) -> Deps:
    return Deps(
        settings=settings,
        forge=GiteaClient(settings.gitea_url, None),
        llm=build_client(settings),
        trace_dir=settings.trace_dir,
        sandbox=DockerSandboxRunner.from_settings(settings),
        workspaces=Workspaces(settings.workspace_dir, settings.gitea_url),
        gateway=GatewayClient(settings.gateway_url, settings.gateway_secret.get_secret_value()),
        kill=kill,
        auto_stop=auto.stop_via_api(settings.gateway_url),
        decider=build_provider(settings),
        research=(
            ResearchClient(settings.gateway_url, settings.gateway_secret.get_secret_value())
            if settings.treg_mode is not TregMode.OFF
            else None
        ),
    )


async def amain() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    log.info("worker.start", mode=settings.bb_mode.value)
    client = aioredis.from_url(settings.redis_url, socket_timeout=SOCKET_TIMEOUT_S)
    events = redis.Redis.from_url(settings.redis_url, socket_timeout=2)
    restore = bus.install(bus.RedisPublisher(events))  # every trace event goes to the monitor
    deps = build_deps(settings, RedisKillStore(client))
    consumer = RunConsumer(
        client,  # type: ignore[arg-type]
        SqliteRunStore(settings.sqlite_path),
        deps,
        consumer=socket.gethostname(),
    )
    try:
        async with asyncio.TaskGroup() as tg:
            tg.create_task(heartbeat())
            tg.create_task(consumer.serve())
    finally:
        restore()
        events.close()
        close_decider = getattr(deps.decider, "aclose", None)
        if close_decider is not None:
            await close_decider()
        await client.aclose()


def is_healthy(path: Path = HEARTBEAT_FILE, now: float | None = None) -> bool:
    try:
        beat = float(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return False
    return ((now or time.time()) - beat) < HEARTBEAT_STALE_S


def main() -> None:
    asyncio.run(amain())

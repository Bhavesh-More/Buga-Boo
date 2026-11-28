"""RunConsumer: one terminal outcome per run, ack after finishing, pending entries recovered."""

from pathlib import Path
from typing import Any

import pytest
import redis.asyncio as aioredis

from bugaboo.api.queue import RUNS_STREAM
from bugaboo.api.store import NewRun, RunStatus, SqliteRunStore
from bugaboo.worker import main as worker
from bugaboo.worker.main import BLOCK_MS, GROUP, SOCKET_TIMEOUT_S, RunConsumer
from tests.unit.fakes import BASE, HEAD, REPO, deps


class FakeStream:
    def __init__(
        self, pending: list[tuple[str, str]] | None = None, new: list[tuple[str, str]] | None = None
    ) -> None:
        self.pending = list(pending or [])
        self.new = list(new or [])
        self.acked: list[str] = []
        self.groups = 0

    async def xgroup_create(self, name: str, groupname: str, id: str, mkstream: bool) -> Any:
        self.groups += 1
        if self.groups > 1:
            raise aioredis.ResponseError("BUSYGROUP Consumer Group name already exists")
        return True

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int,
        block: int | None,
    ) -> Any:
        assert groupname == GROUP
        source = self.pending if streams[RUNS_STREAM] == "0" else self.new
        if streams[RUNS_STREAM] == "0":
            assert block is None  # never block on the pending read
        items = [e for e in source if e[0] not in self.acked][:count]
        if source is self.new:
            del self.new[: len(items)]
        return [
            [
                RUNS_STREAM.encode(),
                [(eid.encode(), {b"run_id": rid.encode()}) for eid, rid in items],
            ]
        ]

    async def xack(self, name: str, groupname: str, *ids: str) -> Any:
        self.acked.extend(ids)
        return len(ids)


async def _store_with_run(tmp_path: Path) -> tuple[SqliteRunStore, str]:
    store = SqliteRunStore(tmp_path / "db.sqlite")
    new = NewRun(
        repo=REPO,
        pr_number=1,
        head_sha=HEAD,
        base_sha=BASE,
        head_ref="scenario/S1",
        base_ref="main",
        head_repo=REPO,
        author="bb-admin",
        action="opened",
    )
    _, run = await store.open_run("d1", "pull_request", new)
    assert run is not None
    return store, run.run_id


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_handle_runs_to_outcome_then_acks(tmp_path: Path) -> None:
    store, run_id = await _store_with_run(tmp_path)
    stream = FakeStream()
    outcome = await RunConsumer(stream, store, deps(tmp_path), "w1").handle(
        "1-0", {"run_id": run_id}
    )
    assert outcome == "REFUSED_POLICY"  # replay mode, no recorded model reply for repair
    run = await store.get(run_id)
    assert run is not None
    assert run.status is RunStatus.FINISHED
    assert run.outcome == "REFUSED_POLICY"
    assert run.finished_at is not None
    assert stream.acked == ["1-0"]


async def test_redelivered_finished_run_is_not_rerun(tmp_path: Path) -> None:
    store, run_id = await _store_with_run(tmp_path)
    consumer = RunConsumer(FakeStream(), store, deps(tmp_path), "w1")
    await consumer.handle("1-0", {"run_id": run_id})
    trace = tmp_path / "traces" / f"{run_id}.jsonl"
    size = trace.stat().st_size
    assert await consumer.handle("2-0", {"run_id": run_id}) is None
    assert trace.stat().st_size == size  # nothing appended


async def test_unknown_run_is_acked_and_skipped(tmp_path: Path) -> None:
    stream = FakeStream()
    consumer = RunConsumer(stream, SqliteRunStore(tmp_path / "db.sqlite"), deps(tmp_path), "w1")
    assert await consumer.handle("9-0", {"run_id": "run-missing"}) is None
    assert stream.acked == ["9-0"]


async def test_pending_entries_are_recovered_first(tmp_path: Path) -> None:
    store, run_id = await _store_with_run(tmp_path)
    stream = FakeStream(pending=[("1-0", run_id)])
    consumer = RunConsumer(stream, store, deps(tmp_path), "w1")
    await consumer.ensure_group()
    await consumer.ensure_group()  # BUSYGROUP on restart is fine
    assert await consumer.drain_pending() == 1
    assert stream.acked == ["1-0"]
    run = await store.get(run_id)
    assert run is not None
    assert run.status is RunStatus.FINISHED


async def test_transient_redis_errors_do_not_kill_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Live bug (C07): an idle blocking read hit the socket timeout and crashed the TaskGroup."""
    monkeypatch.setattr(worker, "RETRY_DELAY_S", 0.0)
    store, run_id = await _store_with_run(tmp_path)

    class Flaky(FakeStream):
        def __init__(self) -> None:
            super().__init__(new=[("5-0", run_id)])
            self.failures = [
                aioredis.TimeoutError("Timeout reading from socket"),
                aioredis.ConnectionError("reset"),
            ]

        async def xreadgroup(self, *a: Any, **k: Any) -> Any:
            if self.failures:
                raise self.failures.pop(0)
            return await super().xreadgroup(*a, **k)

    stream = Flaky()
    consumer = RunConsumer(stream, store, deps(tmp_path), "w1")
    assert await consumer.poll_once() == 0
    assert await consumer.poll_once() == 0
    assert await consumer.poll_once() == 1
    assert stream.acked == ["5-0"]


def test_socket_timeout_outlives_the_blocking_read() -> None:
    assert SOCKET_TIMEOUT_S > BLOCK_MS / 1000

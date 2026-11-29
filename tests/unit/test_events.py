"""SSE event stream and cost ledger (C25): every trace event reaches the monitor, filtered and
resumable, with running cost totals; the ledger re-derives tokens and dollars from the traces."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import redis.exceptions

import bugaboo.api.events as events_mod
from bugaboo.api.app import create_app
from bugaboo.api.events import (
    HEARTBEAT_S,
    SOCKET_TIMEOUT_S,
    MemoryEventSource,
    RedisEventSource,
    _decode,
    stream,
)
from bugaboo.api.ledger import ledger, run_cost
from bugaboo.config import load_settings
from bugaboo.llm.client import LLMRequest, LLMResponse
from bugaboo.pipeline.quarantine import read_description
from bugaboo.trace import bus
from bugaboo.trace.chain import TraceWriter, verify_chain
from tests.unit.test_webhook import FakeQueue, _up


def ev(run: str, seq: int, kind: str = "stage_start", **data: Any) -> dict[str, Any]:
    return {"run_id": run, "seq": seq, "kind": kind, "actor": "agent", "data": data}


async def collect(gen: AsyncIterator[dict[str, str]], n: int = 100) -> list[dict[str, str]]:
    out = []
    async for m in gen:
        out.append(m)
        if len(out) >= n:
            break
    return out


# -- publishing -----------------------------------------------------------------------------


@pytest.mark.trace_kinds_unchecked
def test_every_trace_append_is_published_after_it_is_written(tmp_path: Path) -> None:
    pub = bus.MemoryPublisher()
    restore = bus.install(pub)
    try:
        w = TraceWriter(tmp_path / "run-a.jsonl", "run-a")
        w.append("stage_start", "agent", {"stage": "trigger"})
        w.append("stage_end", "agent", {"stage": "trigger"})
    finally:
        restore()
    assert [e["kind"] for e in pub.events] == ["stage_start", "stage_end"]
    assert pub.events[1]["prev_hash"] == pub.events[0]["hash"]  # the same events as the file
    TraceWriter(tmp_path / "run-a.jsonl", "run-a").append("x", "agent", {})
    assert len(pub.events) == 2  # restored: nothing published any more


@pytest.mark.trace_kinds_unchecked
def test_a_redis_outage_never_breaks_a_trace_write(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class Down:
        calls = 0

        def xadd(self, *a: Any, **k: Any) -> None:
            self.calls += 1
            raise redis.exceptions.ConnectionError("down")

    down = Down()
    restore = bus.install(bus.RedisPublisher(down))
    try:
        w = TraceWriter(tmp_path / "run-b.jsonl", "run-b")
        for i in range(3):
            w.append("e", "agent", {"i": i})
    finally:
        restore()
    assert down.calls == 3
    assert verify_chain(tmp_path / "run-b.jsonl").events == 3


# -- the stream -----------------------------------------------------------------------------


async def test_history_then_live_with_cost_totals_per_run() -> None:
    src = MemoryEventSource()
    src.add(ev("run-a", 0))
    src.add(ev("run-a", 1, "llm_call", input_tokens=100, output_tokens=10, usd=0.01))
    src.add(ev("run-b", 0, "llm_call", input_tokens=5, output_tokens=5, usd=0.5))
    src.add(ev("run-a", 2, "llm_call", input_tokens=100, output_tokens=10, usd=0.02, replayed=True))
    msgs = await collect(stream(src, max_idle_beats=0))
    costs = [json.loads(m["data"]) for m in msgs if m["event"] == "cost"]
    assert costs == [
        {"run_id": "run-a", "tokens": 110, "usd": 0.01, "replayed": False},
        {"run_id": "run-b", "tokens": 10, "usd": 0.5, "replayed": False},
        {"run_id": "run-a", "tokens": 220, "usd": 0.03, "replayed": True},
    ]
    assert [m["id"] for m in msgs if m["event"] == "trace"] == ["1-0", "2-0", "3-0", "4-0"]


async def test_run_filter() -> None:
    src = MemoryEventSource()
    for i, run in enumerate(["run-a", "run-b", "run-a"]):
        src.add(ev(run, i))
    msgs = await collect(stream(src, run_id="run-a", max_idle_beats=0))
    assert [json.loads(m["data"])["run_id"] for m in msgs if m["event"] == "trace"] == [
        "run-a",
        "run-a",
    ]


async def test_last_event_id_resumes_without_gaps_or_repeats() -> None:
    src = MemoryEventSource()
    for i in range(5):
        src.add(ev("run-a", i))
    msgs = await collect(stream(src, last_event_id="3-0", max_idle_beats=0))
    assert [m["id"] for m in msgs if m["event"] == "trace"] == ["4-0", "5-0"]


@pytest.mark.parametrize("bad", ["../../etc", "1-0; DROP", "$", ""])
async def test_a_bad_last_event_id_falls_back_to_history(bad: str) -> None:
    src = MemoryEventSource()
    src.add(ev("run-a", 0))
    msgs = await collect(stream(src, last_event_id=bad, max_idle_beats=0))
    assert [m["id"] for m in msgs if m["event"] == "trace"] == ["1-0"]


async def test_idle_stream_sends_heartbeats() -> None:
    msgs = await collect(stream(MemoryEventSource(), max_idle_beats=2))
    assert [m["event"] for m in msgs] == ["heartbeat", "heartbeat"]


def test_malformed_entries_are_skipped() -> None:
    raw = [
        (b"1-0", {b"event": b"{not json"}),
        (b"2-0", {b"other": b"x"}),
        (b"3-0", {b"event": json.dumps(ev("run-a", 0)).encode()}),
    ]
    assert [eid for eid, _ in _decode(raw)] == ["3-0"]


async def test_redis_source_reads_and_orders() -> None:
    class Fake:
        async def xrevrange(self, name: str, count: int) -> list[Any]:
            return [
                (b"2-0", {b"event": json.dumps(ev("run-a", 1)).encode()}),
                (b"1-0", {b"event": json.dumps(ev("run-a", 0)).encode()}),
            ]

        async def xread(self, streams: dict[str, str], count: int, block: int) -> list[Any]:
            assert streams == {"bb:events": "2-0"}
            return [[b"bb:events", [(b"3-0", {b"event": json.dumps(ev("run-a", 2)).encode()})]]]

    src = RedisEventSource(Fake())
    assert [e for e, _ in await src.history(10)] == ["1-0", "2-0"]
    assert [e for e, _ in await src.read("2-0", 10)] == ["3-0"]


# -- cost ledger ----------------------------------------------------------------------------


def _trace(path: Path, run: str, calls: list[dict[str, Any]]) -> None:
    w = TraceWriter(path / f"{run}.jsonl", run)
    w.append("stage_start", "agent", {"stage": "repair"})
    for c in calls:
        w.append("llm_call", "agent", c)


def test_run_cost_and_ledger_totals(tmp_path: Path) -> None:
    _trace(
        tmp_path,
        "run-a",
        [
            {
                "purpose": "repair 1",
                "model": "m1",
                "input_tokens": 1000,
                "output_tokens": 100,
                "usd": 0.006,
            },
            {
                "purpose": "repair 2 schema-retry",
                "model": "m1",
                "input_tokens": 1000,
                "output_tokens": 100,
                "usd": 0.006,
            },
            {
                "purpose": "quarantine read",
                "model": "m0",
                "input_tokens": 50,
                "output_tokens": 10,
                "usd": 0.0001,
                "replayed": True,
            },
        ],
    )
    _trace(tmp_path, "run-b", [])
    a = run_cost(tmp_path / "run-a.jsonl")
    assert (a.llm_calls, a.replayed_calls, a.tokens, a.usd) == (3, 1, 2260, 0.0121)
    assert a.by_purpose == {"repair": 0.012, "quarantine": 0.0001}
    assert a.models == ["m0", "m1"]
    total = ledger(tmp_path)
    assert (total.llm_calls, total.tokens, total.usd) == (3, 2260, 0.0121)
    assert {r.run_id for r in total.runs} == {"run-a", "run-b"}


async def test_reader_calls_are_traced_for_the_ledger(tmp_path: Path) -> None:
    seen: list[LLMResponse] = []

    class LLM:
        async def complete(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(
                text='{"files": [], "test_ids": [], "symptom": ""}',
                model="m",
                input_tokens=9,
                output_tokens=1,
                usd=0.001,
            )

    async def record(reply: LLMResponse) -> None:
        seen.append(reply)

    await read_description(LLM(), "t", "b", tmp_path, set(), on_reply=record)  # type: ignore[arg-type]
    assert [r.input_tokens for r in seen] == [9]


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    cfg = load_settings(
        bb_mode="replay", sqlite_path=tmp_path / "db.sqlite", trace_dir=tmp_path / "traces"
    )
    _trace(
        tmp_path / "traces",
        "run-a",
        [{"purpose": "repair 1", "input_tokens": 10, "output_tokens": 1, "usd": 0.5}],
    )
    app = create_app(cfg, pinger=_up, queue=FakeQueue())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


async def test_ledger_endpoints(api: httpx.AsyncClient) -> None:
    assert (await api.get("/ledger")).json()["usd"] == 0.5
    cost = await api.get("/runs/run-a/cost")
    assert cost.json()["llm_calls"] == 1
    for bad in ("/runs/run-zz/cost", "/runs/..%2Fsecrets/cost", "/runs/x/cost"):
        assert (await api.get(bad)).status_code == 404, bad


async def test_events_rejects_a_bad_run_filter(api: httpx.AsyncClient) -> None:
    assert (await api.get("/events", params={"run_id": "../x"})).status_code == 422


async def test_a_redis_timeout_or_outage_yields_heartbeats_not_a_dead_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(events_mod, "RETRY_S", 0)

    class Flaky:
        reads = 0

        async def xrevrange(self, name: str, count: int) -> list[Any]:
            return []

        async def xread(self, streams: dict[str, str], count: int, block: int) -> list[Any]:
            self.reads += 1
            if self.reads == 1:
                raise redis.exceptions.TimeoutError("Timeout reading from redis:6379")
            if self.reads == 2:
                raise redis.exceptions.ConnectionError("down")
            return [[b"bb:events", [(b"7-0", {b"event": json.dumps(ev("run-a", 0)).encode()})]]]

    msgs = await collect(stream(RedisEventSource(Flaky())), n=3)
    assert [m["event"] for m in msgs] == ["heartbeat", "heartbeat", "trace"]


def test_the_events_socket_outlives_the_blocking_read() -> None:
    assert SOCKET_TIMEOUT_S > HEARTBEAT_S

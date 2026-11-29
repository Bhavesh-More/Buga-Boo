"""``GET /events``: the live event stream (SSE) for the monitor and ``bb watch``.

Build plan: WOW feature 6 (SSE stream: current node, tool calls, gateway verdicts, tokens and
dollars so far) and "Technical architecture" (Redis event stream). Each SSE message is one
trace event (``event: trace``, ``id`` = Redis stream ID, so a reconnect with ``Last-Event-ID``
resumes without gaps). After every ``llm_call`` a ``cost`` message carries the run's running
totals; with no traffic a ``heartbeat`` is sent every ``HEARTBEAT_S``.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any, Protocol

from bugaboo.log import get_logger
from bugaboo.trace.bus import EVENTS_STREAM

log = get_logger(__name__)

HEARTBEAT_S = 15
HISTORY = 200
STREAM_ID = re.compile(r"^\d{1,20}-\d{1,20}$")

Entry = tuple[str, dict[str, Any]]


class EventSource(Protocol):
    async def history(self, count: int) -> list[Entry]:
        """The newest ``count`` events, oldest first."""
        ...

    async def read(self, after: str, block_ms: int) -> list[Entry]:
        """Events newer than stream ID ``after`` (waits up to ``block_ms``)."""
        ...


def _decode(raw: Any) -> list[Entry]:
    out: list[Entry] = []
    for entry_id, fields in raw or []:
        eid = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
        blob = (fields or {}).get(b"event") or (fields or {}).get("event")
        if blob is None:
            continue
        try:
            out.append((eid, json.loads(blob)))
        except ValueError:
            continue  # a malformed entry never breaks the stream
    return out


# The socket must outlive a blocking XREAD, or every idle read times out (and the stream dies).
SOCKET_TIMEOUT_S = HEARTBEAT_S + 10
RETRY_S = 1.0


class RedisEventSource:
    def __init__(self, client: Any) -> None:  # redis.asyncio.Redis, socket_timeout > block
        self.client = client

    async def history(self, count: int) -> list[Entry]:
        return list(reversed(_decode(await self.client.xrevrange(EVENTS_STREAM, count=count))))

    async def read(self, after: str, block_ms: int) -> list[Entry]:
        from redis.exceptions import RedisError  # noqa: PLC0415

        try:
            raw = await self.client.xread({EVENTS_STREAM: after}, count=100, block=block_ms)
        except (RedisError, OSError, TimeoutError) as exc:  # Redis blip: heartbeat, then retry
            log.warning("events.read_failed", error=type(exc).__name__)
            await asyncio.sleep(RETRY_S)
            return []
        return _decode(raw[0][1]) if raw else []


class MemoryEventSource:
    """Test double: entries appended by the test, IDs ``<n>-0``."""

    def __init__(self) -> None:
        self.entries: list[Entry] = []

    def add(self, event: dict[str, Any]) -> str:
        eid = f"{len(self.entries) + 1}-0"
        self.entries.append((eid, event))
        return eid

    async def history(self, count: int) -> list[Entry]:
        return self.entries[-count:]

    async def read(self, after: str, block_ms: int) -> list[Entry]:
        n = int(after.split("-", 1)[0]) if after not in {"$", ""} else len(self.entries)
        return self.entries[n:]


def _matches(event: dict[str, Any], run_id: str | None) -> bool:
    return run_id is None or event.get("run_id") == run_id


async def stream(
    source: EventSource,
    *,
    run_id: str | None = None,
    last_event_id: str | None = None,
    history: int = HISTORY,
    max_idle_beats: int | None = None,
) -> AsyncIterator[dict[str, str]]:
    """SSE messages. ``max_idle_beats`` ends the stream after that many idle heartbeats
    (``bb watch --once`` and tests); ``None`` streams until the client disconnects."""
    totals: dict[str, tuple[int, float]] = {}
    if last_event_id and STREAM_ID.fullmatch(last_event_id):
        after = last_event_id  # resume exactly after what the client already saw
        backlog: list[Entry] = []
    else:
        backlog = await source.history(history)
        after = backlog[-1][0] if backlog else "$"
    beats = 0
    while True:
        entries = backlog or await source.read(after, HEARTBEAT_S * 1000)
        backlog = []
        if not entries:
            beats += 1
            if max_idle_beats is not None and beats > max_idle_beats:
                return
            yield {"event": "heartbeat", "data": "{}"}
            continue
        beats = 0
        for eid, event in entries:
            after = eid
            if not _matches(event, run_id):
                continue
            yield {"event": "trace", "id": eid, "data": json.dumps(event, sort_keys=True)}
            if event.get("kind") == "llm_call":
                yield {"event": "cost", "id": eid, "data": json.dumps(_add(totals, event))}


def _add(totals: dict[str, tuple[int, float]], event: dict[str, Any]) -> dict[str, Any]:
    data = event.get("data") or {}
    rid = str(event.get("run_id", ""))
    tokens, usd = totals.get(rid, (0, 0.0))
    tokens += int(data.get("input_tokens", 0)) + int(data.get("output_tokens", 0))
    usd = round(usd + float(data.get("usd", 0.0)), 6)
    totals[rid] = (tokens, usd)
    return {"run_id": rid, "tokens": tokens, "usd": usd, "replayed": bool(data.get("replayed"))}

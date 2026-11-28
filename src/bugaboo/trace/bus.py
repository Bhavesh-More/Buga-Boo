"""Event bus: every trace event, as it is written, also goes to a Redis stream the monitor and
``bb watch`` follow over SSE.

Build plan: WOW feature 6 ("an SSE stream from the orchestrator ... showing current node, tool
calls with arguments, gateway verdicts, tokens and dollars so far") and "Technical
architecture" (Redis for the event stream). The JSONL trace stays the source of truth:
publishing is best effort and never blocks or fails a write. Events carry only what the trace
already holds (no untrusted PR text is ever traced).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from typing import Any, Protocol

from bugaboo.log import get_logger

log = get_logger(__name__)

EVENTS_STREAM = "bb:events"
STREAM_MAXLEN = 20_000  # approximate trim: the monitor needs recent history, the trace keeps all


class Publisher(Protocol):
    def publish(self, event: dict[str, Any]) -> None: ...


class RedisPublisher:
    """Synchronous XADD (trace appends run in worker threads)."""

    def __init__(self, client: Any) -> None:  # redis.Redis
        self.client = client
        self._warned = False

    def publish(self, event: dict[str, Any]) -> None:
        from redis.exceptions import RedisError  # noqa: PLC0415 - keep import local to the bus

        try:
            self.client.xadd(
                EVENTS_STREAM,
                {"event": json.dumps(event, sort_keys=True, ensure_ascii=False)},
                maxlen=STREAM_MAXLEN,
                approximate=True,
            )
            self._warned = False
        except (RedisError, OSError) as exc:
            if not self._warned:  # log once per outage, not once per event
                log.warning("bus.publish_failed", error=type(exc).__name__)
                self._warned = True


class MemoryPublisher:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def publish(self, event: dict[str, Any]) -> None:
        self.events.append(event)


_lock = threading.Lock()
_publisher: Publisher | None = None


def install(publisher: Publisher | None) -> Callable[[], None]:
    """Set the process-wide publisher; returns a function restoring the previous one."""
    global _publisher
    with _lock:
        previous, _publisher = _publisher, publisher

    def restore() -> None:
        global _publisher  # noqa: PLW0603
        with _lock:
            _publisher = previous

    return restore


def publish(event: dict[str, Any]) -> None:
    with _lock:
        target = _publisher
    if target is not None:
        target.publish(event)

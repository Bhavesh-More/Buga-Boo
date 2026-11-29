"""Run queue: the API appends run IDs to a Redis stream; the worker consumes it (C07).

Build plan: "Technical architecture" (Redis for the event stream and kill flag).
"""

from __future__ import annotations

from typing import Protocol

import redis.asyncio as aioredis

RUNS_STREAM = "bb:runs"


class QueueError(RuntimeError):
    """The run could not be queued (Redis down or refused)."""


class RunQueue(Protocol):
    async def enqueue(self, run_id: str) -> str: ...

    async def enqueue_resume(self, run_id: str, approver: str) -> str: ...


class RedisRunQueue:
    def __init__(self, client: aioredis.Redis) -> None:
        self.client = client

    async def enqueue(self, run_id: str) -> str:
        """XADD the run ID. Returns the stream entry ID."""
        try:
            entry = await self.client.xadd(RUNS_STREAM, {"run_id": run_id})
        except (aioredis.RedisError, OSError) as exc:
            raise QueueError(str(exc)) from exc
        return entry.decode() if isinstance(entry, bytes) else str(entry)

    async def enqueue_resume(self, run_id: str, approver: str) -> str:
        """Resume a run that waits for an approval (C24); the API checked the approver."""
        try:
            entry = await self.client.xadd(
                RUNS_STREAM, {"run_id": run_id, "resume": "approve", "approver": approver}
            )
        except (aioredis.RedisError, OSError) as exc:
            raise QueueError(str(exc)) from exc
        return entry.decode() if isinstance(entry, bytes) else str(entry)

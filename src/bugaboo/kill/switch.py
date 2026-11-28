"""Kill levels and the switch that applies them.

Build plan: "Standing out (v3)" build notes ("Kill levels"): ``pause`` finishes the current step
and starts no new one; ``stop`` cancels the task groups, runs ``docker kill`` and voids pending
intents; ``revoke`` deletes the forge token and revokes it on Gitea. No write after ``stop``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel


class KillLevel(StrEnum):
    PAUSE = "pause"
    STOP = "stop"
    REVOKE = "revoke"


KILL_FLAG_KEY = "bb:kill"


class KillResult(BaseModel):
    level: KillLevel
    run_id: str | None
    cancelled_intents: int
    killed_containers: int
    latency_ms: float


class KillSwitch(Protocol):
    async def engage(self, level: KillLevel, run_id: str | None = None) -> KillResult: ...

    async def current(self) -> KillLevel | None: ...


class RedisKillSwitch:
    """Sets the Redis flag every stage checks, then cancels and cleans up."""

    def __init__(self, redis_url: str) -> None:
        self.redis_url = redis_url

    async def engage(self, level: KillLevel, run_id: str | None = None) -> KillResult:
        raise NotImplementedError("TODO(C20)")

    async def current(self) -> KillLevel | None:
        raise NotImplementedError("TODO(C20)")

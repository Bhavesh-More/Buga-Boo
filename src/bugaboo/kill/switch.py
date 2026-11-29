"""Kill levels, the shared kill flag, and the switch that engages them.

Build plan: "Standing out (v3)" build notes ("Kill levels"): ``pause`` finishes the current step
and starts no new one; ``stop`` cancels the task groups, runs ``docker kill`` and voids pending
intents; ``revoke`` deletes the forge token from the gateway's secret store and revokes it on
Gitea, so no process can write. WOW feature 4 (two-phase writes: a cancelled intent is never
executed; kill latency logged).

Three places enforce a kill, so no single one has to be perfect:
1. the gateway re-reads the flag just before executing any write (no write after ``stop``);
2. the worker's watcher cancels the run's task tree and kills its sandbox containers;
3. every stage boundary waits while paused.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from bugaboo.core.credentials import CredentialStatus
from bugaboo.kill.revoke import RevokeResult
from bugaboo.log import get_logger
from bugaboo.trace.chain import TraceWriter

log = get_logger(__name__)


class KillLevel(StrEnum):
    PAUSE = "pause"
    STOP = "stop"
    REVOKE = "revoke"


SEVERITY = {KillLevel.PAUSE: 1, KillLevel.STOP: 2, KillLevel.REVOKE: 3}
KILL_FLAG_KEY = "bb:kill"
RUN_FLAG_TTL_S = 24 * 3600
WATCH_EVERY_S = 0.1


class KillFlagUnavailableError(RuntimeError):
    """The shared kill flag could not be read (Redis down). Callers fail safe: the gateway holds
    writes, the worker keeps watching."""


class KillState(BaseModel):
    model_config = ConfigDict(frozen=True)

    level: KillLevel
    run_id: str | None = None  # None: every run
    at: float = Field(description="Epoch seconds when engaged (kill latency is measured from it)")

    @property
    def halts(self) -> bool:
        """stop and revoke end runs; pause only holds them."""
        return SEVERITY[self.level] >= SEVERITY[KillLevel.STOP]


def worst(*states: KillState | None) -> KillState | None:
    found = [s for s in states if s is not None]
    return max(found, key=lambda s: (SEVERITY[s.level], -s.at)) if found else None


class KillStore(Protocol):
    async def set(self, state: KillState) -> None: ...

    async def get(self, run_id: str | None = None) -> KillState | None:
        """The most severe flag that applies to ``run_id`` (global or run-scoped)."""
        ...

    async def clear(self, run_id: str | None = None) -> None: ...


class MemoryKillStore:
    def __init__(self) -> None:
        self.flags: dict[str | None, KillState] = {}

    async def set(self, state: KillState) -> None:
        self.flags[state.run_id] = state

    async def get(self, run_id: str | None = None) -> KillState | None:
        return worst(self.flags.get(None), self.flags.get(run_id) if run_id else None)

    async def clear(self, run_id: str | None = None) -> None:
        self.flags.pop(run_id, None)


class RedisLike(Protocol):
    async def set(self, name: str, value: str, ex: int | None = None) -> Any: ...

    async def mget(self, keys: list[str]) -> list[Any]: ...

    async def delete(self, *names: str) -> Any: ...


def _key(run_id: str | None) -> str:
    return KILL_FLAG_KEY if run_id is None else f"{KILL_FLAG_KEY}:run:{run_id}"


class RedisKillStore:
    """The flag both processes read: the API (gateway) and the worker."""

    def __init__(self, client: Any) -> None:  # redis.asyncio.Redis (or RedisLike in tests)
        self.client: RedisLike = client

    async def set(self, state: KillState) -> None:
        ttl = None if state.run_id is None else RUN_FLAG_TTL_S
        try:
            await self.client.set(_key(state.run_id), state.model_dump_json(), ex=ttl)
        except (RedisError, OSError) as exc:
            raise KillFlagUnavailableError(type(exc).__name__) from exc

    async def get(self, run_id: str | None = None) -> KillState | None:
        keys = [_key(None)] + ([_key(run_id)] if run_id else [])
        try:
            raw = await self.client.mget(keys)
        except (RedisError, OSError) as exc:
            raise KillFlagUnavailableError(type(exc).__name__) from exc
        states = []
        for value in raw:
            if value:
                try:
                    states.append(KillState.model_validate_json(value))
                except ValueError:  # an unreadable flag still means "stop"
                    states.append(KillState(level=KillLevel.STOP, at=time.time()))
        return worst(*states)

    async def clear(self, run_id: str | None = None) -> None:
        try:
            await self.client.delete(_key(run_id))
        except (RedisError, OSError) as exc:
            raise KillFlagUnavailableError(type(exc).__name__) from exc


class KillResult(BaseModel):
    level: KillLevel
    run_id: str | None
    cancelled_intents: int
    revoked: bool = False  # True only when Gitea confirmed (credential is REVOKED)
    credential: CredentialStatus = CredentialStatus.ACTIVE
    actor: str = "api"
    previous: str | None = Field(default=None, description="The level engaged before, if any")
    flag_set: bool = True
    engaged_at: float
    latency_ms: float = Field(description="Time to set the flag and void pending intents")
    notes: list[str] = Field(default_factory=list)


class IntentCanceller(Protocol):
    async def fence(self, run_id: str | None, level: str, *, cancel: bool) -> list[Any]: ...

    async def clear_fence(self, run_id: str | None = None) -> None: ...


# A revoker returns a RevokeResult; a bare string is the old, unconfirmed form (test doubles).
Revoker = Callable[[], Awaitable[RevokeResult | str]]
ACTORS = frozenset({"cli", "monitor", "api"})
ActiveRuns = Callable[[], Awaitable[list[str]]]


class KillSwitch:
    """Engages a level. Lives in the API next to the gateway (it holds the intents and token)."""

    def __init__(
        self,
        store: KillStore,
        intents: IntentCanceller,
        trace_dir: Path,
        *,
        active_runs: ActiveRuns | None = None,
        revoker: Revoker | None = None,
    ) -> None:
        self.store = store
        self.intents = intents
        self.trace_dir = trace_dir
        self.active_runs = active_runs
        self.revoker = revoker

    async def _trace(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        path = self.trace_dir / f"{run_id}.jsonl"
        if path.exists():
            await asyncio.to_thread(TraceWriter(path, run_id).append, kind, "kill", data)

    async def record(self, run_id: str, kind: str, data: dict[str, Any]) -> None:
        """Write one kill-related event into the run's trace (actor ``kill``)."""
        await self._trace(run_id, kind, data)

    async def _revoke(self, notes: list[str]) -> CredentialStatus:
        """Run the revoker; REVOKED only on Gitea's confirmation, anything else is REVOKE_FAILED."""
        if self.revoker is None:
            notes.append("no revoker configured: the token was NOT revoked")
            return CredentialStatus.REVOKE_FAILED
        try:
            result = await self.revoker()
        except Exception as exc:  # a broken revoker must still be reported, never swallowed
            notes.append(f"revocation failed ({type(exc).__name__}): delete the token in Gitea")
            log.exception("kill.revoke_crashed", error=type(exc).__name__)
            return CredentialStatus.REVOKE_FAILED
        if isinstance(result, str):  # a test double with no forge behind it
            notes.append(result)
            return CredentialStatus.REVOKED
        notes.append(result.detail)
        return result.status

    async def engage(
        self, level: KillLevel, run_id: str | None = None, actor: str = "api"
    ) -> KillResult:
        started = time.monotonic()
        notes: list[str] = []
        try:
            current = await self.store.get(run_id)
        except KillFlagUnavailableError:
            current = None
        previous = current.level.value if current is not None else None
        if (
            current is not None
            and current.run_id == run_id
            and SEVERITY[current.level] > SEVERITY[level]
        ):
            # An unsigned kill only ever tightens: pause after stop keeps the stop.
            notes.append(f"{current.level.value} already engaged; kept")
            level = current.level
        state = KillState(level=level, run_id=run_id, at=time.time())
        flag_set = True
        try:
            await self.store.set(state)  # first: every later check sees it
        except KillFlagUnavailableError as exc:
            # Still void the intents (and revoke): the gateway holds writes while the flag is
            # unreadable, so nothing executes.
            flag_set = False
            notes.append(f"kill flag could not be written ({exc}); intents voided anyway")
        # Durable and authoritative: written in the transaction that cancels the open intents, and
        # read inside the transaction that claims one, so no write can start after this returns.
        # (The Redis flag above only makes workers and the gateway's fast path notice sooner.)
        cancelled = await self.intents.fence(run_id, level.value, cancel=state.halts)
        credential = CredentialStatus.ACTIVE
        if level is KillLevel.REVOKE:
            credential = await self._revoke(notes)
        revoked = credential is CredentialStatus.REVOKED
        latency = round((time.monotonic() - started) * 1000, 1)
        affected = [run_id] if run_id else (await self.active_runs() if self.active_runs else [])
        by_run: dict[str, list[str]] = {}
        for intent in cancelled:
            by_run.setdefault(intent.run_id, []).append(intent.intent_id)
        for rid in dict.fromkeys([*affected, *by_run]):
            await self._trace(
                rid,
                "kill_engaged",
                {
                    "level": level.value,
                    "scope": "run" if run_id else "all",
                    "cancelled_intents": by_run.get(rid, []),
                    "revoked": revoked,
                    "credential": credential.value,
                    "actor": actor,
                    "previous": previous,
                    "latency_ms": latency,
                },
            )
        log.warning(
            "kill.engaged",
            level=level.value,
            run_id=run_id,
            cancelled=len(cancelled),
            actor=actor,
            credential=credential.value,
        )
        return KillResult(
            level=level,
            run_id=run_id,
            cancelled_intents=len(cancelled),
            revoked=revoked,
            credential=credential,
            actor=actor,
            previous=previous,
            engaged_at=state.at,
            latency_ms=latency,
            flag_set=flag_set,
            notes=notes,
        )

    async def resume(self, run_id: str | None = None) -> KillState | None:
        """Clear a pause or stop. A revoked token stays revoked (re-run bootstrap)."""
        before = await self.store.get(run_id)
        await self.store.clear(run_id)
        await self.intents.clear_fence(run_id)
        log.warning("kill.resumed", run_id=run_id)
        return before


async def wait_while_paused(
    store: KillStore,
    run_id: str,
    on_pause: Callable[[KillState], Awaitable[None]],
    on_resume: Callable[[], Awaitable[None]],
) -> float:
    """Called at every stage boundary: hold while paused; returns the seconds held. A stop is
    handled by the watcher (it cancels this coroutine)."""
    state = await store.get(run_id)
    if state is None or state.level is not KillLevel.PAUSE:
        return 0.0
    held_from = time.monotonic()
    await on_pause(state)
    # Polls a flag set by another process, so an asyncio.Event cannot carry it.
    while (state := await store.get(run_id)) is not None and state.level is KillLevel.PAUSE:  # noqa: ASYNC110
        await asyncio.sleep(WATCH_EVERY_S * 2)
    await on_resume()
    return time.monotonic() - held_from

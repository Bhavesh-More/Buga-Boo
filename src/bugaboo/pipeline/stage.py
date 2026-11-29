"""Stage wrapper: trace every stage, skip work once an outcome is decided, never crash a run.

Build plan: "Start now" ("every node writes to the trace from day one"), "Reliability"
checklist ("No run can end without a terminal outcome"), and the refusal codes.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from bugaboo.forge.client import ForgeError
from bugaboo.kill.switch import KillFlagUnavailableError, KillState, wait_while_paused
from bugaboo.llm.client import LLMError
from bugaboo.log import get_logger
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.state import Outcome, RefusalCode, RunState, Stage
from bugaboo.sandbox.runner import SandboxError
from bugaboo.sandbox.workspace import WorkspaceError
from bugaboo.trace.chain import TraceEvent, TraceWriter

log = get_logger(__name__)


def _clock() -> float:
    """Monotonic seconds; a seam so tests can move the wall-time budget's clock."""
    return time.monotonic()


StageBody = Callable[[RunState, Deps, "RunTrace"], Awaitable[dict[str, Any]]]


class Node(Protocol):
    """LangGraph node: called with the state (by keyword ``state`` in LangGraph's protocol)."""

    def __call__(self, state: RunState) -> Awaitable[dict[str, Any]]: ...


# Failures of external systems end a run as an infra refusal, never as a crash.
INFRA_ERRORS: tuple[type[Exception], ...] = (
    ForgeError,
    SandboxError,
    WorkspaceError,
    LLMError,
    OSError,
    ValueError,  # e.g. a malformed sandbox report
)


class RunTrace:
    """Appends to the run's hash-chained trace (shared with the API's ``run_opened``)."""

    def __init__(self, deps: Deps, run_id: str) -> None:
        self._writer = TraceWriter(deps.trace_dir / f"{run_id}.jsonl", run_id)
        self._lock = asyncio.Lock()
        self.started = _clock()  # wall-time budget is measured from here

    async def emit(self, kind: str, actor: str, data: dict[str, Any]) -> TraceEvent:
        async with self._lock:
            return await asyncio.to_thread(self._writer.append, kind, actor, data)

    @property
    def head_hash(self) -> str:
        return self._writer.head_hash


async def _hold_if_paused(deps: Deps, trace: RunTrace, state: RunState, stage: Stage) -> None:
    assert deps.kill is not None

    async def paused(flag: KillState) -> None:
        await trace.emit(
            "paused", "kill", {"stage": stage.value, "scope": "run" if flag.run_id else "all"}
        )

    async def resumed() -> None:
        await trace.emit("resumed", "kill", {"stage": stage.value})

    try:
        held = await wait_while_paused(deps.kill, state.ref.run_id, paused, resumed)
    except KillFlagUnavailableError as exc:  # the gateway still holds every write
        log.warning("stage.kill_flag_unreadable", stage=stage.value, error=str(exc))
        return
    trace.started += held  # time spent paused does not count against the wall-time budget


def stage_node(stage: Stage, body: StageBody, deps: Deps, trace: RunTrace) -> Node:
    async def node(state: RunState) -> dict[str, Any]:
        started = _clock()
        await trace.emit("stage_start", "agent", {"stage": stage.value})
        decided = state.outcome is not None and stage not in {Stage.REPORT, Stage.APPROVAL}
        if decided:
            await trace.emit(
                "stage_skipped",
                "agent",
                {"stage": stage.value, "reason": "outcome_decided", "outcome": str(state.outcome)},
            )
            await trace.emit("stage_end", "agent", {"stage": stage.value, "duration_ms": 0.0})
            return {"stage": stage}
        if deps.kill is not None:
            await _hold_if_paused(deps, trace, state, stage)
        elapsed = _clock() - trace.started
        if (
            state.budgets
            and stage not in {Stage.REPORT, Stage.APPROVAL}
            and elapsed >= state.budgets.wall_time_s
        ):
            reason = f"BUDGET_WALL_TIME: {elapsed:.0f}s elapsed of {state.budgets.wall_time_s}s"
            await trace.emit(
                "budget_exhausted", "agent", {"stage": stage.value, "rule": "BUDGET_WALL_TIME"}
            )
            await trace.emit("stage_end", "agent", {"stage": stage.value, "duration_ms": 0.0})
            return {
                "stage": stage,
                "outcome": Outcome.GAVE_UP_BUDGET,
                "refusal": RefusalCode.BUDGET,
                "detail": reason,
            }
        try:
            update = await body(state, deps, trace)
        except INFRA_ERRORS as exc:
            log.warning("stage.infra_error", stage=stage.value, error=str(exc))
            await trace.emit(
                "stage_error",
                "agent",
                {"stage": stage.value, "error": type(exc).__name__, "message": str(exc)[:300]},
            )
            update = {
                "outcome": Outcome.REFUSED_POLICY,
                "refusal": RefusalCode.INFRA,
                "detail": f"{stage.value}: {type(exc).__name__}: {str(exc)[:160]}",
            }
        await trace.emit(
            "stage_end",
            "agent",
            {"stage": stage.value, "duration_ms": round((_clock() - started) * 1000, 1)},
        )
        return {"stage": stage, **update}

    return node


def not_implemented(stage: Stage, commit: str) -> StageBody:
    """Placeholder body for a stage that lands later. Recorded honestly in the trace."""

    async def body(state: RunState, deps: Deps, trace: RunTrace) -> dict[str, Any]:
        await trace.emit(
            "stage_not_implemented", "agent", {"stage": stage.value, "lands_in": commit}
        )
        return {"not_implemented": (*state.not_implemented, commit)}

    return body

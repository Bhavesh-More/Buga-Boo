"""LangGraph ``StateGraph`` wiring the 9 stages in fixed order, and ``run_pipeline``.

Build plan: "Technical architecture" (Agent pattern: StateGraph with 9 stages; the LLM never
chooses the next stage) and "Reliability" (no run ends without a terminal outcome). The one
branch is select → repair (escalation to parallel candidate lanes, C23). A SQLite checkpointer
makes every run resumable; the approval step uses ``interrupt()`` (C24).
"""

from __future__ import annotations

import itertools
from typing import Any, Protocol

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command

from bugaboo.log import get_logger
from bugaboo.pipeline import (
    approval,
    gate_act,
    ingest,
    localize,
    repair,
    report,
    reproduce,
    select,
    triage,
    trigger,
)
from bugaboo.pipeline.deps import Deps
from bugaboo.pipeline.stage import RunTrace, StageBody, stage_node
from bugaboo.pipeline.state import STAGE_ORDER, Outcome, RefusalCode, RunRef, RunState, Stage

log = get_logger(__name__)

BODIES: dict[Stage, StageBody] = {
    Stage.TRIGGER: trigger.run,
    Stage.INGEST: ingest.run,
    Stage.TRIAGE: triage.run,
    Stage.REPRODUCE: reproduce.run,
    Stage.LOCALIZE: localize.run,
    Stage.REPAIR: repair.run,
    Stage.SELECT: select.run,
    Stage.GATE_ACT: gate_act.run,
    Stage.REPORT: report.run,
    Stage.APPROVAL: approval.run,
}


class CompiledPipeline(Protocol):
    async def ainvoke(self, state: Any, config: Any = None) -> dict[str, Any]: ...


def _after_select(state: RunState) -> str:
    """Code decides the route, never the model: escalate only when select asked for it."""
    return Stage.REPAIR.value if state.escalate and state.outcome is None else Stage.GATE_ACT.value


def build_graph(deps: Deps, trace: RunTrace, checkpointer: Any = None) -> CompiledPipeline:
    """Fixed linear order. Stages after a decided outcome are traced as skipped."""
    graph = StateGraph(RunState)
    for stage in STAGE_ORDER:
        graph.add_node(stage.value, stage_node(stage, BODIES[stage], deps, trace))
    graph.add_edge(START, STAGE_ORDER[0].value)
    for prev, nxt in itertools.pairwise(STAGE_ORDER):
        if prev is Stage.SELECT:  # the one branch: back to repair once, to escalate (C23)
            graph.add_conditional_edges(prev.value, _after_select, [Stage.REPAIR.value, nxt.value])
        else:
            graph.add_edge(prev.value, nxt.value)
    graph.add_edge(STAGE_ORDER[-1].value, END)
    compiled: CompiledPipeline = graph.compile(checkpointer=checkpointer)  # type: ignore[assignment]
    return compiled


async def run_pipeline(
    ref: RunRef, deps: Deps, *, resume: dict[str, Any] | None = None
) -> RunState:
    """Run one PR through the pipeline (or resume one that waits for an approval). Always
    returns a state with an outcome; ``waiting_approval`` is set when the run is interrupted."""
    trace = RunTrace(deps, ref.run_id)
    if resume is None:
        await trace.emit(
            "run_started", "agent", {"pr_number": ref.pr_number, "head_sha": ref.head_sha}
        )
    else:
        await trace.emit("run_resumed", "agent", {"approver": str(resume.get("approver", ""))})
    path = deps.settings.checkpoint_path
    path.parent.mkdir(parents=True, exist_ok=True)
    config = {"configurable": {"thread_id": ref.run_id}}
    try:
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            graph = build_graph(deps, trace, saver)
            payload: Any = Command(resume=resume) if resume is not None else RunState(ref=ref)
            out = await graph.ainvoke(payload, config)
        interrupted = bool(out.pop("__interrupt__", None))
        state = RunState.model_validate(out)
        if interrupted:
            state = state.model_copy(update={"waiting_approval": True})
    except Exception as exc:  # every run must end with an outcome, even on a bug
        log.exception("pipeline.crashed", run_id=ref.run_id)
        detail = f"internal error: {type(exc).__name__}"
        await trace.emit(
            "outcome",
            "agent",
            {
                "outcome": Outcome.REFUSED_POLICY.value,
                "refusal": RefusalCode.INFRA.value,
                "detail": detail,
            },
        )
        return RunState(
            ref=ref, outcome=Outcome.REFUSED_POLICY, refusal=RefusalCode.INFRA, detail=detail
        )
    finally:
        if deps.workspaces is not None:
            await deps.workspaces.remove(ref.run_id)
    if state.waiting_approval:
        await trace.emit("run_waiting", "agent", {"outcome": str(state.outcome), "for": "approval"})
    else:
        await trace.emit("run_finished", "agent", {"outcome": str(state.outcome)})
    return state

"""LangGraph ``StateGraph`` wiring the 9 stages in fixed order, and ``run_pipeline``.

Build plan: "Technical architecture" (Agent pattern: StateGraph with 9 stages; the LLM never
chooses the next stage) and "Reliability" (no run ends without a terminal outcome). The one
branch is select → repair (escalation to parallel candidate lanes, C23). The checkpointer and
``interrupt()`` (C24) attach here later.
"""

from __future__ import annotations

import itertools
from typing import Any, Protocol

from langgraph.graph import END, START, StateGraph

from bugaboo.log import get_logger
from bugaboo.pipeline import (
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
}


class CompiledPipeline(Protocol):
    async def ainvoke(self, state: RunState) -> dict[str, Any]: ...


def _after_select(state: RunState) -> str:
    """Code decides the route, never the model: escalate only when select asked for it."""
    return Stage.REPAIR.value if state.escalate and state.outcome is None else Stage.GATE_ACT.value


def build_graph(deps: Deps, trace: RunTrace) -> CompiledPipeline:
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
    compiled: CompiledPipeline = graph.compile()  # type: ignore[assignment]
    return compiled


async def run_pipeline(ref: RunRef, deps: Deps) -> RunState:
    """Run one PR through the pipeline. Always returns a state with a terminal outcome."""
    trace = RunTrace(deps, ref.run_id)
    await trace.emit("run_started", "agent", {"pr_number": ref.pr_number, "head_sha": ref.head_sha})
    try:
        out = await build_graph(deps, trace).ainvoke(RunState(ref=ref))
        state = RunState.model_validate(out)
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
    await trace.emit("run_finished", "agent", {"outcome": str(state.outcome)})
    return state

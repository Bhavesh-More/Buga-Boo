"""LangGraph ``StateGraph`` wiring the 9 stages in fixed order.

Build plan: "Technical architecture" (Agent pattern: StateGraph with 9 stages, ``Send`` fan-out
for candidates, ``max_concurrency=3``, ``interrupt()`` only on NEEDS_APPROVAL).
"""

from __future__ import annotations

from typing import Protocol

from bugaboo.pipeline.state import RunState


class CompiledPipeline(Protocol):
    async def ainvoke(self, state: RunState) -> RunState: ...


def build_graph() -> CompiledPipeline:
    """Return the compiled graph with the SQLite checkpointer attached."""
    raise NotImplementedError("TODO(C07)")

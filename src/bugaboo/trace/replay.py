"""Re-render a run step by step from its trace; optionally re-execute with recorded LLM replies.

Build plan: WOW feature 5 (``replay <run>``, ``--llm-replay``).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from bugaboo.trace.chain import TraceEvent


def iter_events(path: Path) -> Iterator[TraceEvent]:
    raise NotImplementedError("TODO(C28)")

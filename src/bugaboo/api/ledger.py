"""Cost ledger: tokens and dollars per run and in total, computed from the traces.

Build plan: WOW feature 6 (cost meter) and "Functional specification" (Budgets). Every model
call writes an ``llm_call`` trace event (repair, localize tie-break, quarantined reader), so the
hash-chained trace is the ledger's only source: what is shown can be re-derived and verified.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field


class RunCost(BaseModel):
    run_id: str
    llm_calls: int = 0
    replayed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    by_purpose: dict[str, float] = Field(default_factory=dict)
    models: list[str] = Field(default_factory=list)

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class Ledger(BaseModel):
    runs: list[RunCost]
    llm_calls: int
    tokens: int
    usd: float


def run_cost(path: Path) -> RunCost:
    cost = RunCost(run_id=path.stem)
    models: set[str] = set()
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("kind") != "llm_call":
                continue
            data = event.get("data") or {}
            usd = float(data.get("usd", 0.0))
            cost.llm_calls += 1
            cost.replayed_calls += bool(data.get("replayed"))
            cost.input_tokens += int(data.get("input_tokens", 0))
            cost.output_tokens += int(data.get("output_tokens", 0))
            cost.usd = round(cost.usd + usd, 6)
            purpose = str(data.get("purpose", "?")).split(" ", 1)[0]
            cost.by_purpose[purpose] = round(cost.by_purpose.get(purpose, 0.0) + usd, 6)
            if data.get("model"):
                models.add(str(data["model"]))
    cost.models = sorted(models)
    return cost


def ledger(trace_dir: Path, limit: int = 200) -> Ledger:
    paths = sorted(trace_dir.glob("run-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    runs = [run_cost(p) for p in paths[:limit]]
    return Ledger(
        runs=runs,
        llm_calls=sum(r.llm_calls for r in runs),
        tokens=sum(r.tokens for r in runs),
        usd=round(sum(r.usd for r in runs), 6),
    )

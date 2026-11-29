"""BUDGET_*: every limit stops work at its boundary, and nothing can sneak past it."""

import json
from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.budget import BudgetLimits, BudgetUsage, check_budget
from bugaboo.gateway.policy import check_diff_budget
from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.pipeline import repair, stage
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef
from tests.policy.test_policy import CTX
from tests.unit.fakes import BASE, HEAD, deps
from tests.unit.localsandbox import s1_checkout
from tests.unit.test_repair import ScriptedLLM, _setup, edits

pytestmark = pytest.mark.policy
LIMITS = BudgetLimits(tokens=1000, usd=0.5, attempts=3, wall_time_s=60, diff_lines=60)


@pytest.mark.parametrize(
    ("usage", "rule"),
    [
        (BudgetUsage(tokens=1000), RuleId.BUDGET_TOKENS),
        (BudgetUsage(usd=0.5), RuleId.BUDGET_USD),
        (BudgetUsage(attempts=3), RuleId.BUDGET_ATTEMPTS),
        (BudgetUsage(wall_time_s=60), RuleId.BUDGET_WALL_TIME),
        (BudgetUsage(diff_lines=61), RuleId.BUDGET_DIFF_LINES),
        (BudgetUsage(tokens=5000, usd=9.0, attempts=9), RuleId.BUDGET_TOKENS),  # first in order
    ],
)
def test_each_limit_denies_at_its_boundary(usage: BudgetUsage, rule: RuleId) -> None:
    d = check_budget(usage, LIMITS)
    assert (d.verdict, d.rule) == (Verdict.DENY, rule)


def test_just_below_every_limit_is_allowed() -> None:
    usage = BudgetUsage(tokens=999, usd=0.49, attempts=2, wall_time_s=59.9, diff_lines=60)
    assert check_budget(usage, LIMITS).verdict is Verdict.ALLOW


def _diff(added: int, removed: int = 0) -> str:
    body = "".join(f"-old{i}\n" for i in range(removed)) + "".join(
        f"+new{i}\n" for i in range(added)
    )
    return f"diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1 @@\n{body}"


@pytest.mark.parametrize(
    ("added", "removed", "verdict"),
    [(60, 0, Verdict.ALLOW), (61, 0, Verdict.DENY), (31, 30, Verdict.DENY)],
)
def test_gateway_diff_cap_counts_additions_and_removals(
    added: int, removed: int, verdict: Verdict
) -> None:
    p = ActionProposal(
        kind=ActionKind.PUSH_COMMIT,
        run_id="run-b",
        repo="bb-admin/invoicekit",
        pr_number=1,
        head_sha="a" * 40,
        branch="scenario/S1-off-by-one-tax",
        diff=_diff(added, removed),
    )
    d = check_diff_budget(p, (), CTX)
    assert d.verdict is verdict
    if verdict is Verdict.DENY:
        assert d.rule is RuleId.BUDGET_DIFF_LINES


async def _repair_with(tmp_path: Path, llm: ScriptedLLM, **limits: Any) -> dict[str, Any]:
    state, d = await _setup(tmp_path, llm)
    assert state.budgets is not None
    state = state.model_copy(update={"budgets": state.budgets.model_copy(update=limits)})
    return await repair.run(state, d, RunTrace(d, state.ref.run_id))


async def test_zero_token_budget_makes_no_model_call(tmp_path: Path) -> None:
    llm = ScriptedLLM([])
    out = await _repair_with(tmp_path, llm, tokens=0)
    assert (out["outcome"], out["refusal"]) == (Outcome.GAVE_UP_BUDGET, RefusalCode.BUDGET)
    assert "BUDGET_TOKENS" in out["detail"]
    assert llm.requests == []


async def test_tokens_run_out_mid_loop(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    wrong = edits(head, "    return numerator // denominator")
    llm = ScriptedLLM([wrong] * 3)  # each reply costs 1100 tokens
    out = await _repair_with(tmp_path, llm, tokens=2000)
    assert len(llm.requests) == 2  # third call refused: 2200 >= 2000
    assert "BUDGET_TOKENS" in out["detail"]
    assert out["tokens_used"] == 2200


async def test_schema_retry_cannot_sneak_past_the_budget(tmp_path: Path) -> None:
    llm = ScriptedLLM(["garbage", "more garbage"])
    out = await _repair_with(tmp_path, llm, tokens=1000)
    assert len(llm.requests) == 1  # the retry would exceed 1000 tokens
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET


async def test_dollars_run_out(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head, "    return numerator // denominator")] * 3)  # $0.006 each
    out = await _repair_with(tmp_path, llm, usd=0.01)
    assert len(llm.requests) == 2
    assert "BUDGET_USD" in out["detail"]


async def test_cost_ledger_totals_rise_in_order(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d = await _setup(
        tmp_path,
        ScriptedLLM([edits(head, "    return numerator // denominator"), *[edits(head)] * 3]),
    )
    await repair.run(state, d, RunTrace(d, state.ref.run_id))
    trace = tmp_path / "traces" / f"{state.ref.run_id}.jsonl"
    calls = [
        json.loads(line)["data"] for line in trace.read_text().splitlines() if '"llm_call"' in line
    ]
    assert [c["tokens_total"] for c in calls] == [1100, 2200, 3300, 4400]  # lane 0, then 3 lanes
    assert calls[-1]["usd_total"] == pytest.approx(0.024)


async def test_wall_time_stops_the_run_at_the_next_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    ticks = iter(range(0, 10**9, 1000))  # every clock read jumps 1000 s
    monkeypatch.setattr(stage, "_clock", lambda: float(next(ticks)))
    ref = RunRef(
        run_id="run-wall", repo="bb-admin/invoicekit", pr_number=1, base_sha=BASE, head_sha=HEAD
    )
    state = await run_pipeline(ref, deps(tmp_path))
    assert (state.outcome, state.refusal) == (Outcome.GAVE_UP_BUDGET, RefusalCode.BUDGET)
    assert "BUDGET_WALL_TIME" in state.detail

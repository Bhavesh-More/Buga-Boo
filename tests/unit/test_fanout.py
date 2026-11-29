"""Escalating fan-out (C23, S18): one candidate first; if it fails, three lanes in their own
worktrees in parallel; tests pick the smallest diff that passes everything; one escalation only;
a kill cancels every lane. Real git worktrees and real pytest (LocalSandbox)."""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.budget import BudgetLimits
from bugaboo.pipeline import repair, select
from bugaboo.pipeline.graph import _after_select
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Candidate, Outcome, RefusalCode, RunState
from bugaboo.sandbox.runner import SandboxResult
from tests.unit.localsandbox import LocalSandbox, s1_checkout
from tests.unit.test_repair import FIX, ScriptedLLM, _setup, edits
from tests.unit.test_select import _all_passing

WRONG = "    return numerator // denominator"  # fails the failing tests
# Passes both failing tests, but adds a cent to exact divisions: breaks 3 other tests.
REGRESSES = (
    "    return (numerator + denominator // 2) // denominator"
    " + (1 if numerator and numerator % denominator == 0 else 0)"
)
LARGER = (
    "    bias = denominator // 2\n    return (numerator + bias) // denominator"  # correct, bigger
)


async def _ready(
    tmp_path: Path, replies: list[str], **budget: Any
) -> tuple[RunState, Any, ScriptedLLM]:
    llm = ScriptedLLM(replies)
    state, d = await _setup(tmp_path, llm)
    from bugaboo.gateway.tamper import collect_test_files, hash_test_files  # noqa: PLC0415

    head = Path(state.workspace or "")
    limits = BudgetLimits(
        **{
            "tokens": 10**6,
            "usd": 1.0,
            "attempts": 4,
            "wall_time_s": 480,
            "diff_lines": 60,
            **budget,
        }
    )
    state = state.model_copy(
        update={
            "frozen_test_hashes": hash_test_files(collect_test_files(head)),
            "head_passed": _all_passing(state),
            "budgets": limits,
        }
    )
    return state, d, llm


async def _stage(mod: Any, state: RunState, d: Any) -> RunState:
    return state.model_copy(update=await mod.run(state, d, RunTrace(d, state.ref.run_id)))


async def test_a_first_candidate_that_passes_needs_no_lanes(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, llm = await _ready(tmp_path, [edits(head)])
    state = await _stage(repair, state, d)
    assert (state.escalation_round, state.repair_attempts, len(llm.requests)) == (0, 1, 1)
    state = await _stage(select, state, d)
    assert state.contract_passed is True
    assert _after_select(state) == "gate_act"


async def test_s18_contract_failure_escalates_once_and_the_smallest_passing_diff_wins(
    tmp_path: Path,
) -> None:
    head = s1_checkout(tmp_path / "scratch")
    replies = [
        edits(head, REGRESSES),
        edits(head, REGRESSES),
        edits(head, LARGER),
        edits(head, FIX),
    ]
    state, d, llm = await _ready(tmp_path, replies)
    state = await _stage(repair, state, d)  # lane 0 passes its failing tests ...
    assert [c.lane for c in state.candidates] == [0]
    state = await _stage(select, state, d)  # ... but breaks another test: escalate
    assert state.escalate is True
    assert state.outcome is None
    assert _after_select(state) == "repair"
    assert "CONTRACT_NO_REGRESSION" in state.repair_feedback[0]
    state = await _stage(repair, state, d)  # 3 lanes in parallel, each sees the feedback
    assert state.escalation_round == 1
    assert state.repair_attempts == 4
    assert all("CONTRACT_NO_REGRESSION" in r.prompt for r in llm.requests[1:])
    assert {c.lane for c in state.candidates} == {2, 3}  # lane 1 repeated the rejected diff
    state = await _stage(select, state, d)
    assert state.contract_passed is True
    assert (
        "+    return (numerator + denominator // 2) // denominator" in state.candidate_diffs[0]
    )  # lane 3, smallest
    assert "bias = denominator" not in state.candidate_diffs[0]
    assert _after_select(state) == "gate_act"
    trace = (tmp_path / "traces" / f"{state.ref.run_id}.jsonl").read_text()
    assert '"kind": "escalated"' in trace
    assert trace.count('"kind": "candidate_selected"') == 2


async def test_no_second_escalation_round(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, _ = await _ready(tmp_path, [edits(head, REGRESSES)] * 4)
    state = await _stage(repair, state, d)
    state = await _stage(select, state, d)
    state = await _stage(repair, state, d)
    state = await _stage(select, state, d)  # round 1 fails too: a final outcome, not a loop
    assert state.escalate is False
    assert state.outcome is Outcome.GAVE_UP_BUDGET
    assert _after_select(state) == "gate_act"


async def test_a_weak_test_is_not_escalated(tmp_path: Path) -> None:
    from tests.unit.test_revert import PassesWithoutTheFix  # noqa: PLC0415

    head = s1_checkout(tmp_path / "scratch")
    state, d, llm = await _ready(tmp_path, [edits(head)])
    d = type(d)(**{**d.__dict__, "sandbox": PassesWithoutTheFix()})
    state = await _stage(repair, state, d)
    state = await _stage(select, state, d)
    assert state.refusal is RefusalCode.WEAK_TEST  # another candidate cannot fix a weak test
    assert state.escalate is False
    assert len(llm.requests) == 1


async def test_lanes_failing_their_tests_give_up_with_every_reason(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, _ = await _ready(tmp_path, [edits(head, WRONG)] * 4)
    out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET
    for lane in range(4):
        assert f"lane {lane}:" in out["detail"]


async def test_the_budget_caps_the_lanes(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, llm = await _ready(tmp_path, [edits(head, WRONG), edits(head)], attempts=2)
    out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert out["repair_attempts"] == 2  # lane 0 + only 1 lane left in the budget
    assert len(llm.requests) == 2
    assert [c.lane for c in out["candidates"]] == [1]


async def test_running_out_of_tokens_mid_fan_out_cancels_the_rest_and_counts_every_token(
    tmp_path: Path,
) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, llm = await _ready(tmp_path, [edits(head, WRONG)] * 4, tokens=2500)  # 1100 per call
    out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET
    assert "BUDGET_TOKENS" in out["detail"]
    assert out["tokens_used"] == 1100 * len(llm.requests)  # nothing spent goes unreported


class SlowSandbox(LocalSandbox):
    """Every run takes a while, so lanes overlap; records how many run at once."""

    def __init__(self) -> None:
        super().__init__()
        self.live = 0
        self.peak = 0
        self.cancelled = 0

    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult:
        self.live += 1
        self.peak = max(self.peak, self.live)
        try:
            await asyncio.sleep(0.5)
            return await super().run(workspace, argv, run_id=run_id)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.live -= 1


async def test_lanes_run_concurrently_in_their_own_worktrees(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    replies = [edits(head, WRONG), edits(head), edits(head, LARGER), edits(head, REGRESSES)]
    state, d, _ = await _ready(tmp_path, replies)  # three distinct passing lanes
    slow = SlowSandbox()
    d = type(d)(**{**d.__dict__, "sandbox": slow})
    started = time.monotonic()
    out = await repair.run(state, d, RunTrace(d, state.ref.run_id))
    assert slow.peak == 3  # three lanes' test runs at the same time
    assert time.monotonic() - started < 0.5 * 4 + 3  # not 4 sequential slow runs plus overhead
    workspaces = {c.workspace for c in out["candidates"]}
    assert {Path(w).name for w in workspaces} == {"c1", "c2", "c3"}


async def test_cancelling_the_run_cancels_every_lane(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    state, d, _ = await _ready(
        tmp_path, [edits(head, WRONG), edits(head), edits(head), edits(head)]
    )
    slow = SlowSandbox()
    d = type(d)(**{**d.__dict__, "sandbox": slow})
    task = asyncio.create_task(repair.run(state, d, RunTrace(d, state.ref.run_id)))
    for _ in range(200):
        if slow.peak == 3 and slow.live == 3:
            break
        await asyncio.sleep(0.02)
    task.cancel()  # what the worker's watcher does on a kill
    with pytest.raises(asyncio.CancelledError):
        await task
    assert slow.cancelled == 3
    assert slow.live == 0


async def test_lane_prompts_are_deterministic_for_replay(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    replies = [edits(head, WRONG), edits(head), edits(head), edits(head)]
    first_state, d1, llm1 = await _ready(tmp_path / "a", replies)
    await repair.run(first_state, d1, RunTrace(d1, first_state.ref.run_id))
    second_state, d2, llm2 = await _ready(tmp_path / "b", replies)
    await repair.run(second_state, d2, RunTrace(d2, second_state.ref.run_id))
    assert [r.key() for r in llm1.requests] == [r.key() for r in llm2.requests]
    assert [r.purpose for r in llm1.requests] == ["repair 1", "repair 2", "repair 3", "repair 4"]


def test_size_orders_candidates() -> None:
    a = Candidate(lane=2, diff_lines=2, files=("a.py",))
    b = Candidate(lane=1, diff_lines=3, files=("a.py",))
    c = Candidate(lane=0, diff_lines=2, files=("a.py", "b.py"))
    assert sorted([b, c, a], key=lambda x: x.size) == [a, c, b]

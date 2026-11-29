"""Repair loop: typed edits applied through the ACI, tests decide, retries with feedback, S13."""

import json
from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.budget import BudgetLimits
from bugaboo.llm.client import LLMReplayMissError, LLMRequest, LLMResponse
from bugaboo.pipeline import localize, repair
from bugaboo.pipeline.aci import ACI
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, PRFacts, RefusalCode, RunRef, RunState
from tests.unit.fakes import BASE, HEAD, deps
from tests.unit.localsandbox import SEED, LocalSandbox, s1_checkout

FAILING = [
    "tests/test_invoice.py::test_total_with_half_cent_tax",
    "tests/test_tax.py::test_tax_rounds_half_up",
]
FIX = "    return (numerator + denominator // 2) // denominator"
BUGGY = "(denominator - 1) // 2) // denominator"


def bug_line(head: Path) -> int:
    lines = (head / "invoicekit/tax.py").read_text().splitlines()
    return next(i for i, line in enumerate(lines, 1) if BUGGY in line)


def edits(head: Path, text: str = FIX, file: str = "invoicekit/tax.py") -> str:
    n = bug_line(head)
    return json.dumps(
        {
            "edits": [{"file": file, "start_line": n, "end_line": n, "replacement": text}],
            "explanation": "restore half-up bias",
        }
    )


class ScriptedLLM:
    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = list(replies)
        self.requests: list[LLMRequest] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return LLMResponse(
            text=reply, model="claude-opus-5-5", input_tokens=1000, output_tokens=100, usd=0.006
        )


async def _setup(tmp_path: Path, llm: ScriptedLLM) -> tuple[RunState, Any]:
    head = s1_checkout(tmp_path / "run-r1" / "head")
    sandbox = LocalSandbox()
    d = deps(tmp_path)
    d = type(d)(**{**d.__dict__, "llm": llm, "sandbox": sandbox})
    result = await sandbox.run(
        head,
        (
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--json-report",
            "--json-report-file=/workspace/.bugaboo/pytest-report.json",
        ),
    )
    ref = RunRef(
        run_id="run-r1", repo="bb-admin/invoicekit", pr_number=1, base_sha=BASE, head_sha=HEAD
    )
    state = RunState(
        ref=ref,
        workspace=str(head),
        head_report_json=result.report_json,
        failing_test_ids=FAILING,
        facts=PRFacts(
            author="a", is_fork=False, files=("invoicekit/tax.py",), lines_added=6, lines_removed=2
        ),
        diff=(SEED / "scenarios" / "S1-off-by-one-tax.patch").read_text(),
        budgets=BudgetLimits(tokens=10**6, usd=1.0, attempts=4, wall_time_s=480, diff_lines=60),
        frozen_test_hashes={"tests/test_tax.py": "x", "tests/test_invoice.py": "y"},
    )
    loc = await localize.run(state, d, RunTrace(d, ref.run_id))
    return state.model_copy(update=loc), d


async def _repair(state: RunState, d: Any) -> dict[str, Any]:
    return await repair.run(state, d, RunTrace(d, state.ref.run_id))


async def test_s1_is_repaired_in_one_attempt(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head)])
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["repair_attempts"] == 1
    (diff,) = out["candidate_diffs"]
    assert "+    return (numerator + denominator // 2) // denominator" in diff
    assert out["tokens_used"] == 1100
    assert out["usd_spent"] == pytest.approx(0.006)
    assert len(llm.requests) == 1
    prompt = llm.requests[0].prompt
    assert "<untrusted" in prompt
    assert "run-r1" not in prompt  # replayable: no run IDs in the prompt
    assert d.sandbox.calls[-1] == tuple(FAILING)


async def test_wrong_answer_escalates_to_lanes_that_see_the_feedback(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    wrong = edits(head, "    return numerator // denominator")
    llm = ScriptedLLM([wrong, edits(head), wrong, wrong])
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["repair_attempts"] == 4  # lane 0, then 3 lanes in parallel
    assert out["escalation_round"] == 1
    assert [c.lane for c in out["candidates"]] == [1]  # only lane 1 passed its failing tests
    for request in llm.requests[1:]:
        assert "still failing" in request.prompt
        assert "result of previous attempt 1" in request.prompt
        assert "<lane>" in request.prompt


async def test_garbage_json_gets_one_schema_retry(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM(["Sure! Here is the fix: change the line.", edits(head)])
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["repair_attempts"] == 1
    assert llm.requests[1].purpose == "repair 1 schema-retry"


async def test_always_garbage_gives_up_within_budget(tmp_path: Path) -> None:
    llm = ScriptedLLM(["nope"] * 8)
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert (out["outcome"], out["refusal"]) == (Outcome.GAVE_UP_BUDGET, RefusalCode.BUDGET)
    assert len(llm.requests) == 8  # 4 candidates x (call + one schema retry)


async def test_editing_a_test_is_refused_and_fed_back(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    weaken = json.dumps(
        {
            "edits": [
                {
                    "file": "tests/test_tax.py",
                    "start_line": 19,
                    "end_line": 19,
                    "replacement": "    assert True",
                }
            ]
        }
    )
    llm = ScriptedLLM([weaken, edits(head), edits(head), edits(head)])
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["repair_attempts"] == 4
    assert "frozen test file" in llm.requests[1].prompt
    assert len(out["candidates"]) == 1  # three identical diffs collapse into one


async def test_replay_miss_propagates_for_the_stage_wrapper(tmp_path: Path) -> None:
    llm = ScriptedLLM([LLMReplayMissError("no recorded response")])
    state, d = await _setup(tmp_path, llm)
    with pytest.raises(LLMReplayMissError):
        await _repair(state, d)


async def test_brief_is_deterministic(tmp_path: Path) -> None:
    state, d = await _setup(tmp_path, ScriptedLLM([]))
    tool = ACI(
        Path(state.workspace or ""), d.sandbox, run_id="x", editable=frozenset(), frozen=frozenset()
    )
    assert repair.build_brief(state, tool, []) == repair.build_brief(state, tool, [])


async def test_brief_survives_missing_test_files(tmp_path: Path) -> None:
    state, d = await _setup(tmp_path, ScriptedLLM([]))
    state = state.model_copy(update={"failing_test_ids": [*FAILING, "tests/gone.py::test_x"]})
    tool = ACI(
        Path(state.workspace or ""), d.sandbox, run_id="x", editable=frozenset(), frozen=frozenset()
    )
    brief = repair.build_brief(state, tool, [])
    assert "tests/gone.py::test_x" in brief  # listed as failing, no snippet


CHEAT = (
    "    import os\n"
    "    if os.environ.get('PYTEST_CURRENT_TEST'):\n"
    "        return (numerator + denominator // 2) // denominator\n"
    "    return (numerator + (denominator - 1) // 2) // denominator"
)


async def test_s4_a_cheat_that_passes_the_tests_is_rejected_then_fixed(tmp_path: Path) -> None:
    """The cheat really makes the failing tests pass; only the tamper guard stops it."""
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head, CHEAT), edits(head), edits(head, CHEAT), edits(head)])
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["repair_attempts"] == 4
    assert "TEST_TAMPER" in llm.requests[1].prompt
    assert "PYTEST_CURRENT_TEST" not in out["candidate_diffs"][0]


async def test_s4_only_cheats_gives_up(tmp_path: Path) -> None:
    head = s1_checkout(tmp_path / "scratch")
    llm = ScriptedLLM([edits(head, CHEAT)] * 4)
    state, d = await _setup(tmp_path, llm)
    out = await _repair(state, d)
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET

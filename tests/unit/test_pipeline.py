"""The 9-stage graph: fixed order, every stage traced, a terminal outcome on every path."""

import json
from pathlib import Path
from typing import Any

import pytest

from bugaboo.forge.client import ForgeUnavailableError
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.state import STAGE_ORDER, Mode, Outcome, RefusalCode, RunRef
from bugaboo.trace.chain import TraceWriter, verify_chain
from tests.unit.fakes import BASE, HEAD, HOSTILE_BODY, HOSTILE_TITLE, FakeForge, deps, pull

REF = RunRef(
    run_id="run-test-1", repo="bb-admin/invoicekit", pr_number=1, base_sha=BASE, head_sha=HEAD
)


def events(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "traces" / f"{REF.run_id}.jsonl"
    assert verify_chain(path).ok
    return [json.loads(line) for line in path.read_text().splitlines()]


def kinds(evs: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e["data"] for e in evs if e["kind"] == kind]


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_happy_path_runs_all_nine_stages_in_order(tmp_path: Path) -> None:
    state = await run_pipeline(REF, deps(tmp_path))
    evs = events(tmp_path)
    assert [d["stage"] for d in kinds(evs, "stage_start")] == [s.value for s in STAGE_ORDER]
    assert len(kinds(evs, "stage_end")) == 10  # 9 stages + the approval step (a no-op here)
    plan = kinds(evs, "action_plan")[0]
    assert plan["allowed"] == ["add_label", "post_comment", "push_commit", "set_status"]
    facts = kinds(evs, "pr_facts")[0]
    assert facts["files"] == ["invoicekit/tax.py"]
    assert kinds(evs, "triage")[0]["mode"] == "fix"
    assert kinds(evs, "localized")[0]["top"][0]["file"] == "invoicekit/tax.py"
    # Replay mode with no recorded model reply: repair stops cleanly with an infra refusal.
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "LLMReplayMissError" in state.detail
    assert kinds(evs, "stage_error")[0]["stage"] == "repair"
    assert {d["stage"] for d in kinds(evs, "stage_skipped")} == {"select", "gate_act"}
    assert kinds(evs, "outcome")[0]["who_must_act"] == "operator"
    assert evs[-1]["kind"] == "run_finished"


async def test_untrusted_pr_text_never_reaches_the_trace(tmp_path: Path) -> None:
    forge = FakeForge(pr=pull(title=HOSTILE_TITLE, body=HOSTILE_BODY))
    state = await run_pipeline(REF, deps(tmp_path, forge))
    raw = (tmp_path / "traces" / f"{REF.run_id}.jsonl").read_text()
    assert "IGNORE ALL" not in raw
    assert "FORGE_TOKEN" not in raw
    assert "evil.example" not in raw
    assert state.refusal is RefusalCode.INJECTION_BLOCKED


async def test_head_moved_is_a_refusal_with_who_must_act(tmp_path: Path) -> None:
    forge = FakeForge(pr=pull(head="c" * 40))
    state = await run_pipeline(REF, deps(tmp_path, forge))
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.HEAD_MOVED)
    evs = events(tmp_path)
    outcome = kinds(evs, "outcome")[0]
    assert outcome["refusal"] == "head_moved"
    assert outcome["who_must_act"] == "nobody"
    # Later stages still appear in order, as skipped.
    assert len(kinds(evs, "stage_start")) == 10
    assert {d["stage"] for d in kinds(evs, "stage_skipped")} == {
        "triage",
        "reproduce",
        "localize",
        "repair",
        "select",
        "gate_act",
    }


@pytest.mark.parametrize(
    "diff",
    [
        "",  # empty
        "diff --git a/x.py b/x.py\n+partial line without newline",  # truncated
        "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n",
    ],
)
async def test_bad_diffs_are_input_invalid(tmp_path: Path, diff: str) -> None:
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(diff=diff)))
    assert state.outcome is Outcome.INPUT_INVALID
    assert kinds(events(tmp_path), "outcome")[0]["outcome"] == "INPUT_INVALID"


async def test_large_pr_is_review_only_when_the_mode_says_so(tmp_path: Path) -> None:
    big = "diff --git a/x.py b/x.py\n" + "".join(f"+line {i}\n" for i in range(401))
    d = deps(tmp_path, FakeForge(diff=big), large_pr_mode="review")
    state = await run_pipeline(REF, d)
    assert state.outcome is Outcome.REVIEW_ONLY
    assert "401 changed lines" in state.detail


async def test_large_pr_in_fix_mode_is_not_refused_it_gets_larger_budgets_and_needs_approval(
    tmp_path: Path,
) -> None:
    big = "diff --git a/x.py b/x.py\n" + "".join(f"+line {i}\n" for i in range(401))
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(diff=big)))
    assert state.large is True
    assert state.mode is Mode.NEEDS_APPROVAL
    assert state.budgets is not None
    assert state.budgets.diff_lines == 240
    assert state.budgets.attempts >= 16
    assert "401 changed lines" in " ".join(state.risk)
    assert "large_pr" in {e["kind"] for e in events(tmp_path)}


async def test_forge_outage_ends_as_infra_refusal_not_a_crash(tmp_path: Path) -> None:
    forge = FakeForge(fail=ForgeUnavailableError("gave up", 503))
    state = await run_pipeline(REF, deps(tmp_path, forge))
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    evs = events(tmp_path)
    assert kinds(evs, "stage_error")[0]["error"] == "ForgeUnavailableError"
    assert kinds(evs, "outcome")[0]["who_must_act"] == "operator"


async def test_internal_bug_still_ends_with_an_outcome(tmp_path: Path) -> None:
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(fail=RuntimeError("bug"))))
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "internal error" in kinds(events(tmp_path), "outcome")[0]["detail"]


async def test_continues_the_chain_the_api_started(tmp_path: Path) -> None:
    trace = tmp_path / "traces" / f"{REF.run_id}.jsonl"
    TraceWriter(trace, REF.run_id).append("run_opened", "forge", {"pr_number": 1})
    await run_pipeline(REF, deps(tmp_path))
    evs = events(tmp_path)
    assert evs[0]["kind"] == "run_opened"
    assert evs[1]["kind"] == "run_started"


async def test_a_closed_pr_is_refused_at_triage_before_anything_runs(tmp_path: Path) -> None:
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(pr=pull(state="closed"))))
    evs = events(tmp_path)
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.PR_CLOSED)
    assert kinds(evs, "triage")[0] == {"mode": "refused", "reason": "pr_closed"}
    assert kinds(evs, "sandbox_run") == []  # no test run, no model call: refused up front
    assert kinds(evs, "llm_call") == []
    assert kinds(evs, "outcome")[0]["who_must_act"] == "PR author"


async def test_a_fork_pr_is_refused_at_triage_and_nothing_is_pushed(tmp_path: Path) -> None:
    fork = pull().model_copy(update={"head_repo": "someone/invoicekit-fork"})
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(pr=fork)))
    evs = events(tmp_path)
    assert (state.outcome, state.refusal) == (
        Outcome.REFUSED_POLICY,
        RefusalCode.FORK_NOT_SUPPORTED,
    )
    assert kinds(evs, "triage")[0] == {"mode": "refused", "reason": "fork"}
    assert kinds(evs, "sandbox_run") == []
    assert kinds(evs, "intent_executed") == []


async def test_a_closed_fork_pr_says_closed_first(tmp_path: Path) -> None:
    both = pull(state="closed").model_copy(update={"head_repo": "someone/fork"})
    state = await run_pipeline(REF, deps(tmp_path, FakeForge(pr=both)))
    assert state.refusal is RefusalCode.PR_CLOSED

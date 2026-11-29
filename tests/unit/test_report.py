"""Report: outcome mapping, evidence/refusal comment and status through the gateway."""

from pathlib import Path
from typing import Any

import pytest

from bugaboo.gateway.actions import ActionKind, ActionProposal
from bugaboo.gateway.client import GatewayError
from bugaboo.gateway.gateway import GatewayResult
from bugaboo.gateway.intents import Intent, IntentStatus
from bugaboo.gateway.rules import Verdict
from bugaboo.pipeline import report
from bugaboo.pipeline.evidence import render, status_for
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef, RunState
from tests.unit.fakes import BASE, HEAD, REPO, deps


class RecordingPort:
    def __init__(self, fail: bool = False) -> None:
        self.proposals: list[ActionProposal] = []
        self.fail = fail

    async def submit(self, proposal: ActionProposal) -> GatewayResult:
        self.proposals.append(proposal)
        if self.fail:
            raise GatewayError("gateway down")
        intent = Intent(
            intent_id="i",
            idempotency_key="k",
            run_id=proposal.run_id,
            kind=proposal.kind.value,
            head_sha=proposal.head_sha,
            status=IntentStatus.EXECUTED,
            created_at="2026-11-28T00:00:00Z",
        )  # type: ignore[arg-type]
        return GatewayResult(verdict=Verdict.ALLOW, decisions=(), intent=intent, result={})


def _state(**kw: object) -> RunState:
    ref = RunRef(
        run_id="run-rep1",
        repo=REPO,
        pr_number=1,
        base_sha=BASE,
        head_sha=HEAD,
        head_ref="scenario/S1-off-by-one-tax",
        base_ref="main",
    )
    return RunState(ref=ref, failing_test_ids=["t::a", "t::b"], **kw)  # type: ignore[arg-type]


async def _report(tmp_path: Path, state: RunState, port: RecordingPort) -> dict[str, Any]:
    d = deps(tmp_path)
    d = type(d)(**{**d.__dict__, "gateway": port})
    return await report.run(state, d, RunTrace(d, state.ref.run_id))


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_pushed_fix_is_fixed_pushed_with_evidence_and_success_status(tmp_path: Path) -> None:
    port = RecordingPort()
    rows = [
        {
            "rule": "CONTRACT_FAIL_TO_PASS",
            "verdict": "ALLOW",
            "reason": "2 failing test(s) now pass",
        }
    ]
    state = _state(
        pushed_commit="c" * 40,
        candidate_diffs=["diff --git a/x b/x\n+y\n"],
        contract_rows=rows,
        after_passed=["t::a"] * 30,
        frozen_test_hashes={"tests/t.py": "h"},
    )
    out = await _report(tmp_path, state, port)
    assert out["outcome"] is Outcome.FIXED_PUSHED
    comment, status = port.proposals
    assert comment.kind is ActionKind.POST_COMMENT
    body = comment.body or ""
    assert "Bugaboo pushed a verified fix" in body
    assert "`CONTRACT_FAIL_TO_PASS` | pass" in body
    assert "```diff" in body
    assert "@" not in body
    assert (status.kind, status.state, status.target_sha) == (
        ActionKind.SET_STATUS,
        "success",
        "c" * 40,
    )


async def test_refusal_comment_says_who_must_act_and_status_fails(tmp_path: Path) -> None:
    port = RecordingPort()
    state = _state(
        outcome=Outcome.REFUSED_POLICY,
        refusal=RefusalCode.INFRA,
        detail="repair: LLMReplayMissError",
    )
    out = await _report(tmp_path, state, port)
    assert out["outcome"] is Outcome.REFUSED_POLICY
    comment, status = port.proposals
    assert "**Who must act:** operator" in (comment.body or "")
    assert (status.state, status.target_sha) == ("failure", HEAD)


async def test_gateway_failure_never_changes_the_outcome(tmp_path: Path) -> None:
    out = await _report(tmp_path, _state(pushed_commit="c" * 40), RecordingPort(fail=True))
    assert out["outcome"] is Outcome.FIXED_PUSHED


@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        (Outcome.FIXED_PUSHED, "success"),
        (Outcome.NEEDS_APPROVAL, "pending"),
        (Outcome.REVIEW_ONLY, "warning"),
        (Outcome.GAVE_UP_BUDGET, "failure"),
    ],
)
def test_status_mapping(outcome: Outcome, state: str) -> None:
    assert status_for(outcome)[0] == state


def test_render_never_quotes_pr_text() -> None:
    body = render(_state(), Outcome.REVIEW_ONLY, "no fix proposed", "0" * 64)
    assert "IGNORE" not in body
    assert "run `run-rep1`" in body

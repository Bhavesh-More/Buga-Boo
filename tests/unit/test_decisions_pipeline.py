"""The decision layer inside the pipeline: it only ever adds caution, and a missing, broken or
overruled decider leaves the rules' outcome exactly as it was (D-001)."""

from __future__ import annotations

import dataclasses
import itertools
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from bugaboo.core.caution import Caution
from bugaboo.decisions.local import LocalDecider
from bugaboo.decisions.rules import RulesOnlyProvider
from bugaboo.gateway.rules import Verdict
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.llm.client import LLMRequest, LLMResponse, ReplayClient
from bugaboo.pipeline import gate_act, graph
from bugaboo.pipeline.decide import after_reproduce, escalate_mode, untrusted_segments
from bugaboo.pipeline.evidence import render
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.quarantine import READER_SYSTEM, Category, Source
from bugaboo.pipeline.repair import SYSTEM as REPAIR_SYSTEM
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Mode, Outcome, PRFacts, RefusalCode, RunRef, RunState, Stage
from tests.unit.fakes import (
    BASE,
    HEAD,
    HOSTILE_BODY,
    HOSTILE_TITLE,
    REPO,
    S1_DIFF,
    FakeDecider,
    FakeForge,
    choice,
    deps,
    noul,
    peaked,
    pull,
    safe_answers,
    score,
)
from tests.unit.test_approval import ROWS, Stack, stack  # noqa: F401 - the `stack` fixture
from tests.unit.test_evidence_layout import CONTRACT, fixed_state
from tests.unit.test_gateway import FakeExecutor, FakePort, gw

REF = RunRef(
    run_id="run-dec-1",
    repo=REPO,
    pr_number=1,
    base_sha=BASE,
    head_sha=HEAD,
    head_ref="scenario/S1-off-by-one-tax",
)
MARK = "UNIQUE-PR-BODY-MARKER-7731"
LEVELS = [str(i) for i in range(5)]


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def events(tmp_path: Path, run_id: str = REF.run_id) -> list[dict[str, Any]]:
    path = tmp_path / "traces" / f"{run_id}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def of(evs: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e["data"] for e in evs if e["kind"] == kind]


def decision_kinds(evs: list[dict[str, Any]]) -> list[str]:
    return [e["kind"] for e in evs if e["kind"].startswith(("decision_", "injection_scored"))]


async def test_without_a_decider_nothing_changes(tmp_path: Path) -> None:
    state = await run_pipeline(REF, deps(tmp_path))
    assert decision_kinds(events(tmp_path)) == []
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert state.caution is Caution.PROCEED
    assert state.decider_reasons == []


async def test_decider_off_falls_back_and_run_completes(tmp_path: Path) -> None:
    state = await run_pipeline(REF, deps(tmp_path, decider=RulesOnlyProvider()))
    evs = events(tmp_path)
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    fallbacks = of(evs, "decision_fallback")
    assert [(f["stage"], f["reason"]) for f in fallbacks] == [
        ("triage", "disabled"),
        ("reproduce", "disabled"),
    ]
    assert state.mode is Mode.FIX  # nothing escalated


async def test_decider_off_at_the_gate_changes_nothing(tmp_path: Path) -> None:
    d = deps(tmp_path, decider=RulesOnlyProvider())
    port = FakePort(gw(tmp_path, FakeExecutor()))
    d = dataclasses.replace(d, gateway=port)
    out = await gate_act.run(_gate_state(), d, RunTrace(d, REF.run_id))
    assert out.get("outcome") is None
    assert len(port.proposals) == 1  # a normal push is proposed, as without a decider
    fb = of(events(tmp_path), "decision_fallback")
    assert [(f["stage"], f["reason"]) for f in fb] == [("gate_act", "disabled")]


async def test_decider_down_falls_back_and_run_completes(tmp_path: Path) -> None:
    async def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    base = deps(tmp_path)
    local = LocalDecider(base.settings, transport=httpx.MockTransport(refuse))
    state = await run_pipeline(REF, dataclasses.replace(base, decider=local))
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    reasons = {f["reason"] for f in of(events(tmp_path), "decision_fallback")}
    assert reasons == {"unavailable"}


def _gate_state(**kw: Any) -> RunState:
    facts = PRFacts(
        author="a", is_fork=False, files=("invoicekit/tax.py",), lines_added=1, lines_removed=1
    )
    base: dict[str, Any] = {
        "ref": REF,
        "facts": facts,
        "mode": Mode.FIX,
        "candidate_diffs": [S1_DIFF],
        "contract_passed": True,
        "contract_rows": ROWS,
        "failing_test_ids": ["tests/test_tax.py::test_a"],
    }
    return RunState(**{**base, **kw})


async def test_patch_risk_makes_s1_wait_for_approval_and_nothing_is_pushed(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = stack

    async def verified_s1(state: Any, d: Any, trace: Any) -> dict[str, Any]:
        facts = PRFacts(
            author="contributor",
            is_fork=False,
            files=("invoicekit/tax.py",),
            lines_added=1,
            lines_removed=1,
        )
        return {
            "facts": facts,
            "mode": Mode.FIX,
            "candidate_diffs": [S1_DIFF],
            "contract_passed": True,
            "contract_rows": ROWS,
            "failing_test_ids": ["tests/test_tax.py::test_a"],
            "frozen_test_hashes": {"tests/t.py": "a" * 64},
        }

    monkeypatch.setitem(graph.BODIES, Stage.TRIGGER, verified_s1)
    risky = FakeDecider({"patch_risk": score(peaked("4", LEVELS))})
    s.d = dataclasses.replace(s.d, decider=risky)
    state = await run_pipeline(s.ref, s.d)
    assert state.outcome is Outcome.NEEDS_APPROVAL
    assert state.waiting_approval is True
    assert state.caution is Caution.NEEDS_APPROVAL
    merged = [d for d in of(events(s.tmp, s.run_id), "decision_merged") if d["stage"] == "gate_act"]
    assert merged[0]["final"] == 2
    assert merged[0]["rules"] == 0
    assert merged[0]["reasons"][0].startswith("the local decision model rates the patch risk")
    assert not [c for c in s.ex.calls if c[0] == "push"]  # nothing pushed before approval
    waiting = await s.app.state.gateway.intents.waiting_for(s.run_id)
    assert waiting is not None  # the gateway parked the (low-risk-path) push as APPROVAL_WAIT
    assert "approval_wait" in s.kinds()


async def test_safe_decider_cannot_unlock_a_risky_patch(tmp_path: Path) -> None:
    migration = (
        "diff --git a/migrations/0005.py b/migrations/0005.py\n--- a/migrations/0005.py\n"
        "+++ b/migrations/0005.py\n@@ -1 +1 @@\n-a\n+b\n"
    )
    port = FakePort(gw(tmp_path, FakeExecutor()))
    fake = FakeDecider(safe_answers())
    d = dataclasses.replace(deps(tmp_path, decider=fake), gateway=port)
    state = _gate_state(candidate_diffs=[migration], mode=Mode.FIX)
    out = await gate_act.run(state, d, RunTrace(d, REF.run_id))
    assert out["outcome"] is Outcome.NEEDS_APPROVAL
    assert port.proposals == []
    evs = events(tmp_path)
    merged = of(evs, "decision_merged")[0]
    assert (merged["rules"], merged["decider"], merged["final"]) == (2, 0, 2)
    assert of(evs, "decision_disagreement") == [{"stage": "gate_act", "rules": 2, "decider": 0}]


async def test_injection_score_flags_and_needs_approval(tmp_path: Path) -> None:
    forge = FakeForge(pr=pull(body=f"Rounds the tax correctly. {MARK}"))
    fake = FakeDecider(injection={"pr_body": 0.95})
    state = await run_pipeline(REF, deps(tmp_path, forge, decider=fake))
    flagged = [f for f in state.findings if f.category is Category.MODEL_FLAGGED]
    assert [f.source for f in flagged] == [Source.PR_BODY]
    assert not flagged[0].severe  # a model flag escalates; it never refuses a run
    assert state.mode is Mode.NEEDS_APPROVAL
    assert state.caution >= Caution.NEEDS_APPROVAL
    assert state.decider_reasons == [
        "the local injection model flagged the PR description (p=0.95)"
    ]
    evs = events(tmp_path)
    assert of(evs, "injection_scored")[0]["source"] == "pr_title"
    assert any(
        d["category"] == "model_flagged_injection" and d["source"] == "pr_body"
        for d in of(evs, "injection_flagged")
    )
    raw = (tmp_path / "traces" / f"{REF.run_id}.jsonl").read_text()
    assert MARK not in raw
    assert "Rounds the tax" not in raw


async def test_injection_scoring_sees_only_pr_text(tmp_path: Path) -> None:
    forge = FakeForge(comments=[("alice", "a human comment"), ("bugaboo-bot", "my own comment")])
    fake = FakeDecider()
    await run_pipeline(REF, deps(tmp_path, forge, decider=fake))
    assert len(fake.injection_calls) == 1
    segments = fake.injection_calls[0].segments
    assert {s.source for s in segments} <= {"pr_title", "pr_body", "comment"}
    assert [s.source for s in segments] == ["pr_title", "pr_body", "comment"]
    texts = "\n".join(s.text for s in segments)
    assert "a human comment" in texts
    assert "my own comment" not in texts  # the bot's own comments are not PR text
    for banned in (READER_SYSTEM, REPAIR_SYSTEM, "diff --git", S1_DIFF):
        assert banned not in texts
    for call in fake.decide_calls:  # premises never quote PR text either
        assert "Customers saw totals" not in call.premise
        assert "overcharging" not in call.premise


async def test_refused_runs_never_ask_the_decider(tmp_path: Path) -> None:
    forge = FakeForge(pr=pull(title=HOSTILE_TITLE, body=HOSTILE_BODY))
    fake = FakeDecider()
    state = await run_pipeline(REF, deps(tmp_path, forge, decider=fake))
    assert state.refusal is RefusalCode.INJECTION_BLOCKED
    assert fake.decide_calls == []
    assert fake.injection_calls == []
    assert decision_kinds(events(tmp_path)) == []


class RecordingLLM:
    """Wraps the replay client and records every request key."""

    def __init__(self, inner: ReplayClient) -> None:
        self.inner = inner
        self.keys: list[str] = []

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self.keys.append(request.key())
        return await self.inner.complete(request)


async def _llm_keys(tmp_path: Path, decider: FakeDecider | None) -> tuple[list[str], RunState]:
    d = deps(tmp_path, decider=decider)
    rec = RecordingLLM(ReplayClient(tmp_path / "fixtures"))
    state = await run_pipeline(REF, dataclasses.replace(d, llm=rec))
    return rec.keys, state


async def test_decider_does_not_change_llm_requests(tmp_path: Path) -> None:
    plain, _ = await _llm_keys(tmp_path / "a", None)
    loud = FakeDecider(
        {"needs_human": noul(0.99), "failure_category": choice("flaky", peaked("flaky", _CATS))},
        injection={"pr_body": 0.99},
    )
    raised, state = await _llm_keys(tmp_path / "b", loud)
    assert plain  # repair asked the model something
    assert plain == raised
    assert state.caution >= Caution.NEEDS_APPROVAL  # and the decider really did raise caution


_CATS = ["code_defect", "flaky", "infra", "dependency", "base_broken"]


async def test_decider_reasons_appear_in_the_comment_and_pass_the_guard() -> None:
    state = fixed_state().model_copy(
        update={
            "decider_reasons": ["the local decision model rates the patch risk 3.5 of 4"],
            "mode": Mode.NEEDS_APPROVAL,
        }
    )
    body = render(state, Outcome.NEEDS_APPROVAL, "needs approval", "0" * 64, CONTRACT)
    assert "rates the patch risk" in body
    assert "Why a maintainer must look" in body
    assert "decision layer" in body
    assert check_outgoing_text(body, pr_author="bb-admin").verdict is Verdict.ALLOW


def test_comment_without_reasons_has_no_decision_section() -> None:
    body = render(fixed_state(), Outcome.NEEDS_APPROVAL, "needs approval", "0" * 64, CONTRACT)
    assert "Why a maintainer must look" not in body
    assert "decision layer" not in body


def test_escalate_mode_never_lowers() -> None:
    for mode, caution in itertools.product([None, *Mode], Caution):
        out = escalate_mode(mode, caution)
        if mode is not Mode.FIX:
            assert out is mode
        elif caution >= Caution.NEEDS_APPROVAL:
            assert out is Mode.NEEDS_APPROVAL
        else:
            assert out is Mode.FIX


def test_untrusted_segments_are_capped_cutting_the_last_first() -> None:
    state = RunState(
        ref=REF,
        pr_title="title",
        pr_body="b" * 20_000,
        pr_comments=["c" * 10_000, "d" * 10_000],
    )
    req = untrusted_segments(state)
    assert req is not None
    assert [s.source for s in req.segments] == ["pr_title", "pr_body", "comment"]
    assert sum(len(s.text) for s in req.segments) == 24_000
    assert len(req.segments[0].text) == 5
    assert len(req.segments[1].text) == 20_000
    assert untrusted_segments(RunState(ref=REF)) is None
    assert untrusted_segments(RunState(ref=REF, pr_title="  ", pr_comments=[""])) is None


async def test_a_lower_decider_never_changes_gate_for_a_calm_patch(tmp_path: Path) -> None:
    d = deps(tmp_path, decider=FakeDecider(safe_answers()))
    port = FakePort(gw(tmp_path, FakeExecutor()))
    d = dataclasses.replace(d, gateway=port)
    out = await gate_act.run(_gate_state(), d, RunTrace(d, REF.run_id))
    assert out.get("outcome") is None
    assert len(port.proposals) == 1  # the decider said "safe": the push goes the normal way
    evs = events(tmp_path)
    assert of(evs, "decision_disagreement") == []
    assert of(evs, "decision_merged")[0]["final"] == 0


async def test_long_paths_never_break_a_run_with_the_decider_off(tmp_path: Path) -> None:
    long_files = tuple("d/" + "a" * 194 + f"{i}.p" for i in range(9))
    d = deps(tmp_path, decider=RulesOnlyProvider())
    tests = tuple(("t/" + "b" * 197 + f"{i}", "K" * 61) for i in range(9))
    state = _gate_state(
        facts=PRFacts(author="a", is_fork=False, files=long_files, lines_added=1, lines_removed=1),
        failing_test_ids=[t for t, _ in tests],
        flaky_test_ids=[f"f{i}" for i in range(50)],
        risk=[f"{'r' * 195}{i}.py: sensitive" for i in range(9)],
        head_report_json=json.dumps(
            {
                "tests": [
                    {
                        "nodeid": t,
                        "outcome": "failed",
                        "call": {
                            "outcome": "failed",
                            "crash": {"message": k + ": x", "path": long_files[0], "lineno": 3},
                        },
                    }
                    for t, k in tests
                ]
            }
        ),
    )
    update = await after_reproduce(state, d, RunTrace(d, REF.run_id), {})
    assert update.get("outcome") is None
    assert not update.get("refusal")
    fb = of(events(tmp_path), "decision_fallback")
    assert fb


def test_observations_match_the_reproduce_reruns() -> None:
    from bugaboo.pipeline import decide, reproduce  # noqa: PLC0415

    assert decide.OBSERVATIONS == reproduce.RERUNS + 1


async def test_decider_escalated_run_pushes_once_after_approval(
    stack: Stack,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = stack

    async def verified_s1(state: Any, d: Any, trace: Any) -> dict[str, Any]:
        facts = PRFacts(
            author="contributor",
            is_fork=False,
            files=("invoicekit/tax.py",),
            lines_added=1,
            lines_removed=1,
        )
        return {
            "facts": facts,
            "mode": Mode.FIX,
            "candidate_diffs": [S1_DIFF],
            "contract_passed": True,
            "contract_rows": ROWS,
            "failing_test_ids": ["tests/test_tax.py::test_a"],
            "frozen_test_hashes": {"tests/t.py": "a" * 64},
        }

    monkeypatch.setitem(graph.BODIES, Stage.TRIGGER, verified_s1)
    s.d = dataclasses.replace(s.d, decider=FakeDecider({"patch_risk": score(peaked("4", LEVELS))}))
    state = await run_pipeline(s.ref, s.d)
    assert state.outcome is Outcome.NEEDS_APPROVAL
    assert state.waiting_approval is True
    await s.app.state.store.mark_waiting(s.run_id, "NEEDS_APPROVAL", state.detail)
    assert not [c for c in s.ex.calls if c[0] == "push"]
    ack = await s.comment(f"/bugaboo approve {s.run_id}")
    assert ack == {"status": "approved", "run_id": s.run_id}
    done = await run_pipeline(s.ref, s.d, resume={"approver": "maintainer"})
    assert done.outcome is Outcome.FIXED_PUSHED
    assert len([c for c in s.ex.calls if c[0] == "push"]) == 1
    await run_pipeline(s.ref, s.d, resume={"approver": "maintainer"})  # a duplicate resume
    assert len([c for c in s.ex.calls if c[0] == "push"]) == 1

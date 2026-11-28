"""Revert check (C22, S21, never cut): after the contract passes, undo the fix in the candidate's
worktree; the fail-to-pass tests must fail again, and in a multi-file fix every file must matter.
Real git worktrees and real pytest (LocalSandbox)."""

import json
from pathlib import Path
from typing import Any

from bugaboo.gateway.rules import RuleId, Verdict
from bugaboo.gateway.tamper import collect_test_files, hash_test_files
from bugaboo.pipeline.aci import candidate_diff
from bugaboo.pipeline.revert import RevertResult, revert_check, revert_decision, split_by_file
from bugaboo.pipeline.state import Outcome, RefusalCode
from bugaboo.sandbox.runner import SandboxResult
from tests.unit.fakes import S1_FAILING, report
from tests.unit.localsandbox import LocalSandbox
from tests.unit.test_select import _candidate, _select

SEED_MONEY = Path(__file__).resolve().parents[2] / "seed/invoicekit/invoicekit/money.py"


def _events(tmp_path: Path, kind: str) -> list[dict[str, Any]]:
    path = next((tmp_path / "traces").glob("*.jsonl"))
    return [e["data"] for e in map(json.loads, path.read_text().splitlines()) if e["kind"] == kind]


async def test_a_real_fix_passes_and_the_worktree_is_left_exactly_as_it_was(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path)
    ws = Path(state.candidate_workspace or "")
    before = (await candidate_diff(ws), hash_test_files(collect_test_files(ws)))
    out = await _select(state, d)
    assert out["contract_passed"] is True
    assert (await candidate_diff(ws), hash_test_files(collect_test_files(ws))) == before
    row = out["contract_rows"][-1]
    assert (row["rule"], row["verdict"]) == ("CONTRACT_REVERT", "ALLOW")
    assert _events(tmp_path, "revert_check")[0]["passed"] is True


class PassesWithoutTheFix(LocalSandbox):
    """S21: the fail-to-pass tests pass on targeted runs no matter what the source says (e.g. they
    read a cache the fixed run left behind). Full-suite runs stay real."""

    async def run(
        self, workspace: Path, argv: tuple[str, ...], *, run_id: str = ""
    ) -> SandboxResult:
        targeted = tuple(a for a in argv if "::" in a)
        if not targeted:
            return await super().run(workspace, argv, run_id=run_id)
        return SandboxResult(
            exit_code=0,
            timed_out=False,
            stdout_sha256="0" * 64,
            stdout_tail="",
            report_json=report(passed=targeted),
            container_id="c" * 64,
            image_digest="sha256:" + "e" * 64,
            duration_s=0.1,
        )


async def test_s21_tests_that_pass_without_the_fix_are_weak(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path)
    d = type(d)(**{**d.__dict__, "sandbox": PassesWithoutTheFix()})
    out = await _select(state, d)
    assert out["outcome"] is Outcome.REFUSED_POLICY
    assert out["refusal"] is RefusalCode.WEAK_TEST
    assert "pass without the fix" in out["detail"]
    assert out.get("contract_passed") is not True  # never proposed for a push
    assert out["contract_rows"][-1]["verdict"] == "DENY"
    assert sorted(_events(tmp_path, "revert_check")[0]["still_passing"]) == sorted(S1_FAILING)


async def test_a_file_whose_change_no_failing_test_needs_is_rejected(tmp_path: Path) -> None:
    unneeded = SEED_MONEY.read_text() + "\n\n# Rounding helpers live in tax.py.\n"
    state, d = await _candidate(tmp_path, extra={"invoicekit/money.py": unneeded})
    out = await _select(state, d)
    assert out["refusal"] is RefusalCode.WEAK_TEST
    assert "invoicekit/money.py" in out["detail"]
    data = _events(tmp_path, "revert_check")[0]
    assert data["unexercised"] == ["invoicekit/money.py"]
    assert data["per_file"]["invoicekit/tax.py"] == len(S1_FAILING)


async def test_a_diff_that_cannot_be_reverted_is_infra_not_a_verdict(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path)
    broken = state.candidate_diffs[0].replace("round_half_up", "round_half_upp", 1)
    out = await _select(state.model_copy(update={"candidate_diffs": [broken]}), d)
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "revert check" in out["detail"]
    ws = Path(state.candidate_workspace or "")
    assert await candidate_diff(ws) == state.candidate_diffs[0]  # left untouched


async def test_revert_check_on_its_own_restores_after_each_file(tmp_path: Path) -> None:
    unneeded = SEED_MONEY.read_text() + "\n# note\n"
    state, _ = await _candidate(tmp_path, extra={"invoicekit/money.py": unneeded})
    ws = Path(state.candidate_workspace or "")
    diff = state.candidate_diffs[0]
    result = await revert_check(LocalSandbox(), ws, diff, tuple(S1_FAILING), "run-r1")
    assert set(result.per_file) == {"invoicekit/money.py", "invoicekit/tax.py"}
    assert await candidate_diff(ws) == diff


def test_split_by_file_keeps_each_block_whole() -> None:
    diff = (
        "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n"
        "diff --git a/pkg/b.py b/pkg/b.py\n--- a/pkg/b.py\n+++ b/pkg/b.py\n@@ -1 +1 @@\n-p\n+q\n"
    )
    blocks = split_by_file(diff)
    assert list(blocks) == ["a.py", "pkg/b.py"]
    assert "".join(blocks.values()) == diff


def test_decisions() -> None:
    ok = revert_decision(RevertResult(still_passing=(), unexercised=(), per_file={}))
    assert (ok.verdict, ok.rule) == (Verdict.ALLOW, RuleId.CONTRACT_REVERT)
    weak = revert_decision(RevertResult(still_passing=("t::a",), unexercised=(), per_file={}))
    assert (weak.verdict, weak.rule) == (Verdict.DENY, RuleId.CONTRACT_REVERT)
    extra = revert_decision(
        RevertResult(still_passing=(), unexercised=("m.py",), per_file={"m.py": 0})
    )
    assert "m.py" in extra.reason

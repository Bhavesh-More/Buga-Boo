"""Select stage on a real S1 candidate: full suite + contract, real pytest and real ruff."""

import json
from pathlib import Path
from typing import Any

from bugaboo.gateway.tamper import collect_test_files, hash_test_files
from bugaboo.pipeline import select
from bugaboo.pipeline.aci import candidate_diff, new_candidate
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunState
from tests.unit.localsandbox import LocalSandbox
from tests.unit.test_repair import BUGGY, CHEAT, FIX, ScriptedLLM, _setup


async def _candidate(
    tmp_path: Path, edit: str = FIX, extra: dict[str, str] | None = None
) -> tuple[RunState, Any]:
    state, d = await _setup(tmp_path, ScriptedLLM([]))
    head = Path(state.workspace or "")
    state = state.model_copy(
        update={
            "frozen_test_hashes": hash_test_files(collect_test_files(head)),
            "head_passed": _all_passing(state),
        }
    )
    cand = await new_candidate(head, "c0")
    tax = cand / "invoicekit/tax.py"
    tax.write_text(
        "\n".join(edit if BUGGY in line else line for line in tax.read_text().splitlines()) + "\n"
    )
    for rel, text in (extra or {}).items():
        (cand / rel).write_text(text)
    diff = await candidate_diff(cand)
    return state.model_copy(update={"candidate_workspace": str(cand), "candidate_diffs": [diff]}), d


def _all_passing(state: RunState) -> list[str]:
    doc = json.loads(state.head_report_json or "{}")
    return [t["nodeid"] for t in doc.get("tests", []) if t["outcome"] == "passed"]


async def _select(state: RunState, d: Any, *, round_: int = 1) -> dict[str, Any]:
    """Round 1 by default: a contract failure is then the final outcome (round 0 escalates)."""
    state = state.model_copy(update={"escalation_round": round_})
    return await select.run(state, d, RunTrace(d, state.ref.run_id))


async def test_s1_fix_passes_the_whole_contract(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path)
    out = await _select(state, d)
    assert out["contract_passed"] is True
    assert len(out["after_passed"]) == 30
    assert [r["verdict"] for r in out["contract_rows"]] == ["ALLOW"] * 6
    assert out["contract_rows"][-1]["rule"] == "CONTRACT_REVERT"


async def test_fix_that_breaks_another_test_is_a_regression(tmp_path: Path) -> None:
    # Rounds every amount up: S1's tests pass, but rounds-down-below-half breaks.
    state, d = await _candidate(tmp_path, edit="    return -(-numerator // denominator)")
    out = await _select(state, d)
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET
    assert "CONTRACT_NO_REGRESSION" in out["detail"]


async def test_editing_a_test_fails_scope_and_tamper(tmp_path: Path) -> None:
    state, d = await _candidate(
        tmp_path, extra={"tests/test_tax.py": "def test_ok():\n    assert True\n"}
    )
    out = await _select(state, d)
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.PROTECTED_PATH)
    assert "CONTRACT_TAMPER" in out["detail"]
    assert "CONTRACT_SCOPE" in out["detail"]


async def test_new_lint_error_fails(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path, edit=FIX + "  # noqa\n    unused_name_xyz")
    out = await _select(state, d)
    assert isinstance(d.sandbox, LocalSandbox)
    assert out["outcome"] is Outcome.GAVE_UP_BUDGET
    assert "CONTRACT_LINT" in out["detail"]


async def test_contract_d_rejects_a_source_cheat(tmp_path: Path) -> None:
    state, d = await _candidate(tmp_path, edit=CHEAT)
    out = await _select(state, d)
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.PROTECTED_PATH)
    assert "CONTRACT_TAMPER" in out["detail"]

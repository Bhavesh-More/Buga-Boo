"""Proof bundle and `bb verify` (C30, never cut): a bundle written by the report stage verifies
offline against its trace; any edit to the bundle or the trace, or a claim the trace does not
back, fails verification."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from bugaboo.api.app import create_app
from bugaboo.cli.verify import verify_file
from bugaboo.config import load_settings
from bugaboo.gateway.tamper import tree_hash
from bugaboo.pipeline import report
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RunRef, RunState
from bugaboo.proof.bundle import TestSummary, load_bundle, seal, verify_bundle
from tests.unit.fakes import BASE, HEAD, REPO, deps
from tests.unit.test_webhook import FakeQueue, _up

F2P = ["tests/test_tax.py::test_a"]
FROZEN = {"tests/test_tax.py": "a" * 64, "tests/conftest.py": "b" * 64}
DIFF = (
    "diff --git a/invoicekit/tax.py b/invoicekit/tax.py\n--- a/invoicekit/tax.py\n"
    "+++ b/invoicekit/tax.py\n@@ -1 +1 @@\n-x\n+y\n"
)
RUN = "run-proof-1"


def _state() -> RunState:
    ref = RunRef(run_id=RUN, repo=REPO, pr_number=1, base_sha=BASE, head_sha=HEAD)
    head_report = json.dumps(
        {
            "exitcode": 1,
            "tests": [
                {"nodeid": F2P[0], "outcome": "failed"},
                {"nodeid": "tests/test_tax.py::test_ok", "outcome": "passed"},
            ],
        }
    )
    return RunState(
        ref=ref,
        failing_test_ids=F2P,
        frozen_test_hashes=FROZEN,
        candidate_diffs=[DIFF],
        contract_passed=True,
        head_report_json=head_report,
        head_log_sha256="1" * 64,
        after_log_sha256="2" * 64,
        after_passed=[F2P[0], "tests/test_tax.py::test_ok"],
        after_failed=[],
        pushed_commit="c" * 40,
        contract_rows=[
            {"rule": "CONTRACT_FAIL_TO_PASS", "verdict": "ALLOW", "reason": "ok"},
            {"rule": "CONTRACT_REVERT", "verdict": "ALLOW", "reason": "ok"},
        ],
        revert_result={"passed": True, "still_passing": [], "unexercised": [], "per_file": {}},
        policy_sha256="",
    )


async def _real_run(tmp_path: Path) -> tuple[Path, Path]:
    """Earlier stages' trace events, then the real report stage writes the bundle."""
    d = deps(tmp_path)
    trace = RunTrace(d, RUN)
    await trace.emit("reproduced", "agent", {"failing": F2P, "flaky": [], "observations": 3})
    await trace.emit("tests_frozen", "agent", {"files": 2, "tree_sha256": tree_hash(FROZEN)})
    await trace.emit("contract", "agent", {"passed": True})
    await trace.emit("revert_check", "agent", {"passed": True, "still_passing": []})
    out = await report.run(_state(), d, trace)
    assert out["proof_sha256"]
    return d.settings.proof_dir / f"{RUN}.json", tmp_path / "traces" / f"{RUN}.jsonl"


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_the_report_stage_writes_a_bundle_that_verifies(tmp_path: Path) -> None:
    bundle_path, trace_path = await _real_run(tmp_path)
    report_ = verify_bundle(bundle_path, trace_dirs=[trace_path.parent])
    assert report_.ok, report_
    events = [json.loads(ln) for ln in trace_path.read_text().splitlines()]
    proof = next(e for e in events if e["kind"] == "proof_bundle")
    assert proof["data"]["bundle_sha256"] == load_bundle(bundle_path).bundle_sha256
    outcome = next(e for e in events if e["kind"] == "outcome")
    assert load_bundle(bundle_path).trace_head_hash == outcome["hash"]  # tied to the chain
    assert bundle_path.stat().st_mode & 0o777 == 0o644  # readable by whoever verifies it


def _edit(path: Path, change: dict[str, Any], *, reseal: bool) -> Path:
    b = load_bundle(path).model_copy(update=change)
    b = seal(b) if reseal else b
    out = path.with_name("edited.json")
    out.write_text(b.model_dump_json())
    return out


@pytest.mark.parametrize(
    ("change", "fails"),
    [
        ({"diff": DIFF.replace("+y", "+z")}, "diff_hash"),
        ({"failing_test_ids": ("tests/test_tax.py::test_ok",)}, "fail_to_pass"),
        ({"frozen_test_hashes": {**FROZEN, "tests/test_tax.py": "f" * 64}}, "frozen_tree_hash"),
        ({"revert": {"passed": False, "still_passing": F2P}}, "revert_check"),
        (
            {"after": TestSummary(passed=(F2P[0],), failed=("tests/test_tax.py::test_ok",))},
            "no_regression",
        ),
        ({"contract": ({"rule": "CONTRACT_LINT", "verdict": "DENY", "reason": "x"},)}, "contract"),
        ({"trace_head_hash": "0" * 64}, "trace_head"),
    ],
)
async def test_an_edited_claim_fails_even_when_resealed(
    tmp_path: Path, change: dict[str, Any], fails: str
) -> None:
    bundle_path, trace_path = await _real_run(tmp_path)
    sealed = verify_bundle(_edit(bundle_path, change, reseal=True), trace_dirs=[trace_path.parent])
    assert not sealed.ok
    assert sealed.checks[fails] is False, sealed
    raw = verify_bundle(_edit(bundle_path, change, reseal=False), trace_dirs=[trace_path.parent])
    assert raw.checks["bundle_hash"] is False  # and without resealing the self-hash catches it


async def test_a_claim_the_trace_does_not_back_fails(tmp_path: Path) -> None:
    bundle_path, trace_path = await _real_run(tmp_path)
    forged = _edit(
        bundle_path,
        {
            "frozen_test_hashes": {"tests/x.py": "e" * 64},
            "frozen_tree_sha256": tree_hash({"tests/x.py": "e" * 64}),
        },
        reseal=True,
    )
    r = verify_bundle(forged, trace_dirs=[trace_path.parent])
    assert r.checks["frozen_tree_hash"] is True  # internally consistent ...
    assert r.checks["trace_matches"] is False  # ... but not what the trace recorded
    assert "frozen tree hash" in r.details["trace_matches"]


async def test_a_tampered_or_missing_trace_fails(tmp_path: Path) -> None:
    bundle_path, trace_path = await _real_run(tmp_path)
    lines = trace_path.read_text().splitlines()
    e = json.loads(lines[0])
    e["data"]["failing"] = []
    trace_path.write_text("\n".join([json.dumps(e), *lines[1:]]) + "\n")
    assert verify_bundle(bundle_path, trace_dirs=[trace_path.parent]).checks["trace_chain"] is False
    trace_path.unlink()
    missing = verify_bundle(bundle_path, trace_dirs=[])
    assert missing.checks["trace_chain"] is False
    assert "not found" in missing.details["trace_chain"]


@pytest.mark.parametrize("bad", ["{", '{"run_id": "x"}', '{"version": 1, "extra": 1}'])
def test_junk_is_not_a_bundle(tmp_path: Path, bad: str) -> None:
    (tmp_path / "p.json").write_text(bad)
    r = verify_bundle(tmp_path / "p.json")
    assert r.checks == {"schema": False}


async def test_no_bundle_without_a_verified_fix(tmp_path: Path) -> None:
    d = deps(tmp_path)
    state = _state().model_copy(
        update={"contract_passed": False, "outcome": Outcome.GAVE_UP_BUDGET}
    )
    out = await report.run(state, d, RunTrace(d, RUN))
    assert out["proof_sha256"] == ""
    assert not (d.settings.proof_dir / f"{RUN}.json").exists()


async def test_verify_cli_exit_codes(tmp_path: Path) -> None:
    bundle_path, _trace_path = await _real_run(tmp_path)
    (tmp_path / "proof" / "traces").mkdir(parents=True, exist_ok=True)
    copy = tmp_path / "proof" / bundle_path.name
    copy.write_text(bundle_path.read_text())
    (tmp_path / "traces").mkdir(exist_ok=True)
    console = Console(record=True, width=200)
    assert verify_file(copy, console=console) == 0
    assert "VERIFIED" in console.export_text()
    bad = _edit(copy, {"diff": "x"}, reseal=False)
    assert verify_file(bad, console=Console(record=True)) == 1


@pytest.fixture
async def api(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    cfg = load_settings(
        bb_mode="replay",
        sqlite_path=tmp_path / "db.sqlite",
        trace_dir=tmp_path / "traces",
        proof_dir=tmp_path / "proofs",
    )
    (tmp_path / "proofs").mkdir()
    (tmp_path / "proofs" / f"{RUN}.json").write_text('{"run_id": "run-proof-1"}')
    app = create_app(cfg, pinger=_up, queue=FakeQueue())
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c,
    ):
        yield c


async def test_proof_endpoint(api: httpx.AsyncClient) -> None:
    assert (await api.get(f"/runs/{RUN}/proof")).json() == {"run_id": RUN}
    for bad in ("/runs/run-none/proof", "/runs/x/proof"):
        assert (await api.get(bad)).status_code == 404


async def test_with_several_candidates_the_contract_for_this_diff_counts(tmp_path: Path) -> None:
    """C23: lane 0 fails its contract, a later lane passes; the bundle is for the later diff."""
    from bugaboo.proof.bundle import sha256  # noqa: PLC0415

    d = deps(tmp_path)
    trace = RunTrace(d, RUN)
    await trace.emit("reproduced", "agent", {"failing": F2P, "flaky": [], "observations": 3})
    await trace.emit("tests_frozen", "agent", {"files": 2, "tree_sha256": tree_hash(FROZEN)})
    await trace.emit("contract", "agent", {"passed": False, "diff_sha256": "0" * 64})  # lane 0
    await trace.emit("contract", "agent", {"passed": True, "diff_sha256": sha256(DIFF)})  # winner
    await trace.emit("revert_check", "agent", {"passed": True, "diff_sha256": sha256(DIFF)})
    await report.run(_state(), d, trace)
    bundle = d.settings.proof_dir / f"{RUN}.json"
    assert verify_bundle(bundle, trace_dirs=[tmp_path / "traces"]).ok


async def test_a_passed_contract_for_another_diff_does_not_count(tmp_path: Path) -> None:
    d = deps(tmp_path)
    trace = RunTrace(d, RUN)
    await trace.emit("reproduced", "agent", {"failing": F2P, "flaky": [], "observations": 3})
    await trace.emit("tests_frozen", "agent", {"files": 2, "tree_sha256": tree_hash(FROZEN)})
    await trace.emit(
        "contract", "agent", {"passed": True, "diff_sha256": "1" * 64}
    )  # not this diff
    await trace.emit("revert_check", "agent", {"passed": True, "diff_sha256": "1" * 64})
    await report.run(_state(), d, trace)
    r = verify_bundle(d.settings.proof_dir / f"{RUN}.json", trace_dirs=[tmp_path / "traces"])
    assert r.checks["trace_matches"] is False
    assert "for this diff" in r.details["trace_matches"]

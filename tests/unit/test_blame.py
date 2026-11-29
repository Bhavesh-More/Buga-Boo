"""Blame check (C21, S20, S9): failing tests are re-run at the base commit. A failure that is
already on the base branch is not the PR's fault, and a base that is broken for every failing
test gets ``base_broken`` instead of a patch. Flaky tests never reach the blame run."""

import json
from pathlib import Path

import pytest

from bugaboo.gateway.rules import Verdict
from bugaboo.gateway.text_guard import check_outgoing_text
from bugaboo.pipeline import reproduce
from bugaboo.pipeline.evidence import render
from bugaboo.pipeline.stage import RunTrace
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef, RunState
from bugaboo.sandbox.workspace import WorkspaceError, Workspaces
from tests.unit.fakes import BASE, HEAD, REPO, FakeSandbox, deps, report

A, B = "tests/test_tax.py::test_a", "tests/test_tax.py::test_b"
NEW = "tests/test_new_feature.py::test_c"  # a test file the PR adds: absent at base
REF = RunRef(run_id="run-blame", repo=REPO, pr_number=1, base_sha=BASE, head_sha=HEAD)


def head_fails(*ids: str):
    def step(test_ids: tuple[str, ...]) -> tuple[bool, str | None]:
        failing = ids if not test_ids else tuple(t for t in test_ids if t in ids)
        return False, report(
            passed=("tests/test_tax.py::test_ok",) if not test_ids else (), failed=failing
        )

    return step


def base_fails(*ids: str):
    def step(test_ids: tuple[str, ...]) -> tuple[bool, str | None]:
        return False, report(
            passed=tuple(t for t in test_ids if t not in ids),
            failed=tuple(t for t in test_ids if t in ids),
        )

    return step


async def _run(tmp_path: Path, sandbox: FakeSandbox) -> tuple[dict, list[dict]]:
    d = deps(tmp_path, sandbox=sandbox)
    out = await reproduce.run(RunState(ref=REF), d, RunTrace(d, REF.run_id))
    events = [
        json.loads(ln)
        for ln in (tmp_path / "traces" / f"{REF.run_id}.jsonl").read_text().splitlines()
    ]
    return out, events


def _blame(events: list[dict]) -> dict:
    return next(e["data"] for e in events if e["kind"] == "blame")


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_s20_every_failure_already_on_base_is_base_broken(tmp_path: Path) -> None:
    out, events = await _run(
        tmp_path, FakeSandbox(default=head_fails(A, B), base_step=base_fails(A, B))
    )
    assert out["outcome"] is Outcome.REFUSED_POLICY
    assert out["refusal"] is RefusalCode.BASE_BROKEN
    assert BASE[:12] in out["detail"]
    assert out["base_failing"] == [A, B]
    assert "frozen_test_hashes" not in out  # never reaches freezing, localize or repair
    assert _blame(events)["pre_existing"] == [A, B]
    state = RunState(ref=REF, **{k: v for k, v in out.items() if k in RunState.model_fields})
    body = render(state, out["outcome"], out["detail"], "0" * 64)
    assert BASE[:12] in body
    assert "Already failing on the base branch" in body
    assert "Failing before the fix" not in body  # nothing is fixed for a broken base
    assert check_outgoing_text(body, pr_author="bb-admin").verdict is Verdict.ALLOW


async def test_only_failures_the_pr_caused_go_on(tmp_path: Path) -> None:
    out, events = await _run(
        tmp_path, FakeSandbox(default=head_fails(A, B), base_step=base_fails(A))
    )
    assert out.get("outcome") is None
    assert out["failing_test_ids"] == [B]
    assert out["base_failing"] == [A]
    assert _blame(events) == {
        "base_sha": BASE,
        "pr_caused": [B],
        "pre_existing": [A],
        "new_at_head": [],
    }


async def test_a_test_the_pr_added_is_pr_caused_without_running_at_base(tmp_path: Path) -> None:
    sandbox = FakeSandbox(default=head_fails(NEW), base_step=base_fails(NEW))
    out, events = await _run(tmp_path, sandbox)
    assert out["failing_test_ids"] == [NEW]
    assert sandbox.base_calls == []  # its file does not exist at base: nothing to run
    assert _blame(events)["new_at_head"] == [NEW]


async def test_a_file_that_does_not_import_at_base_counts_as_failing_there(tmp_path: Path) -> None:
    def broken_import(test_ids: tuple[str, ...]) -> tuple[bool, str | None]:
        doc = {
            "exitcode": 2,
            "tests": [],
            "collectors": [{"nodeid": "tests/test_tax.py", "outcome": "failed"}],
        }
        return False, json.dumps(doc)

    out, _ = await _run(tmp_path, FakeSandbox(default=head_fails(A), base_step=broken_import))
    assert out["refusal"] is RefusalCode.BASE_BROKEN


@pytest.mark.parametrize("result", [(True, None), (False, None)], ids=["timeout", "no_report"])
async def test_a_base_run_that_cannot_finish_is_infra_not_a_guess(
    tmp_path: Path, result: tuple[bool, None]
) -> None:
    out, _ = await _run(tmp_path, FakeSandbox(default=head_fails(A), base_step=lambda ids: result))
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "blame check" in out["detail"]


async def test_s9_flaky_failures_never_reach_the_blame_run(tmp_path: Path) -> None:
    calls = {"n": 0}

    def flaky(test_ids: tuple[str, ...]) -> tuple[bool, str | None]:
        calls["n"] += 1
        return False, report(failed=(A,)) if calls["n"] == 1 else report(passed=(A,))

    sandbox = FakeSandbox(default=flaky, base_step=base_fails(A))
    out, events = await _run(tmp_path, sandbox)
    assert out["outcome"] is Outcome.FLAKY_LABELLED
    assert sandbox.base_calls == []
    assert not [e for e in events if e["kind"] == "blame"]


async def test_the_base_checkout_is_its_own_directory(tmp_path: Path) -> None:
    sandbox = FakeSandbox(default=head_fails(A, B), base_step=base_fails(A))
    d = deps(tmp_path, sandbox=sandbox)
    await reproduce.run(RunState(ref=REF), d, RunTrace(d, REF.run_id))
    assert d.workspaces.checkouts == [("head", HEAD), ("base", BASE)]  # type: ignore[union-attr]
    assert (tmp_path / "ws" / REF.run_id / "base").is_dir()
    assert (tmp_path / "ws" / REF.run_id / "head").is_dir()


@pytest.mark.parametrize("name", ["../x", "candidate", "", "head/.."])
async def test_checkout_names_are_fixed(tmp_path: Path, name: str) -> None:
    with pytest.raises(WorkspaceError):
        await Workspaces(tmp_path, "http://gitea:3000").checkout("run-x", REPO, HEAD, name=name)


def _hang(test_ids: tuple[str, ...]) -> tuple[bool, str | None]:
    ids = test_ids or (A, B)
    tests = [
        {
            "nodeid": A,
            "outcome": "failed",
            "call": {"crash": {"message": "Failed: Timeout (>60.0s) from pytest-timeout."}},
        },
        {"nodeid": B, "outcome": "failed", "call": {"crash": {"message": "AssertionError"}}},
    ]
    return False, json.dumps(
        {"exitcode": 1, "tests": [t for t in tests if t["nodeid"] in ids], "collectors": []}
    )


async def test_s10_a_hanging_test_is_a_clean_stop_not_a_repair(tmp_path: Path) -> None:
    sandbox = FakeSandbox(default=_hang, base_step=base_fails(A, B))
    out, events = await _run(tmp_path, sandbox)
    assert (out["outcome"], out["refusal"]) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "hang" in out["detail"]
    assert A in out["detail"]
    assert next(e["data"] for e in events if e["kind"] == "tests_hang")["tests"] == [A]
    assert sandbox.base_calls == []  # stops before the blame run, localize and repair


def test_timed_out_reads_only_pytest_timeout_failures() -> None:
    from bugaboo.sandbox.pytest_report import timed_out  # noqa: PLC0415

    _, rep = _hang((A, B))
    assert timed_out(rep or "{}", {A, B}) == [A]
    assert timed_out(rep or "{}", {B}) == []
    assert timed_out("not json", {A}) == []

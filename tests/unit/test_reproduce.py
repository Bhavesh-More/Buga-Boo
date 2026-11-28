"""Reproduce stage: failing tests found, flakes separated, timeouts retried, tests frozen."""

from pathlib import Path

import pytest

from bugaboo.gateway.tamper import collect_test_files, hash_test_files, is_test_path, tree_hash
from bugaboo.pipeline.graph import run_pipeline
from bugaboo.pipeline.state import Outcome, RefusalCode, RunRef
from tests.unit.fakes import BASE, HEAD, S1_FAILING, FakeSandbox, deps, report
from tests.unit.test_pipeline import events, kinds

REF = RunRef(
    run_id="run-test-1", repo="bb-admin/invoicekit", pr_number=1, base_sha=BASE, head_sha=HEAD
)


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


async def test_s1_failures_are_reproduced_and_tests_frozen(tmp_path: Path) -> None:
    sandbox = FakeSandbox()
    d = deps(tmp_path, sandbox=sandbox)
    state = await run_pipeline(REF, d)
    assert state.failing_test_ids == sorted(S1_FAILING)
    assert state.flaky_test_ids == []
    assert set(state.frozen_test_hashes) == {"tests/test_tax.py", "tests/conftest.py"}
    assert sandbox.calls == [(), tuple(sorted(S1_FAILING)), tuple(sorted(S1_FAILING))]
    evs = events(tmp_path)
    assert kinds(evs, "reproduced")[0] == {
        "failing": sorted(S1_FAILING),
        "flaky": [],
        "observations": 3,
    }
    assert kinds(evs, "tests_frozen")[0]["files"] == 2
    runs = kinds(evs, "sandbox_run")
    assert len(runs) == 4  # full suite, 2 reruns, then the blame check at base
    assert runs[-1]["label"] == "base_blame"
    assert d.workspaces.removed == [REF.run_id]  # type: ignore[union-attr]


async def test_all_failures_flaky_is_flaky_labelled(tmp_path: Path) -> None:
    first = S1_FAILING[0]
    steps = [
        lambda ids: (False, report(("a",), S1_FAILING)),
        lambda ids: (False, report(failed=(first,))),  # second test passed on rerun
        lambda ids: (False, report(passed=(first,))),  # first test passed on rerun too
    ]
    state = await run_pipeline(REF, deps(tmp_path, sandbox=FakeSandbox(steps)))
    assert (state.outcome, state.refusal) == (Outcome.FLAKY_LABELLED, RefusalCode.FLAKY)
    assert sorted(state.flaky_test_ids) == sorted(S1_FAILING)
    assert state.failing_test_ids == []


async def test_partly_flaky_keeps_the_consistent_failures(tmp_path: Path) -> None:
    keep = S1_FAILING[1]
    steps = [
        lambda ids: (False, report(failed=S1_FAILING)),
        lambda ids: (False, report(failed=(keep,))),
        lambda ids: (False, report(failed=(keep,))),
    ]
    state = await run_pipeline(REF, deps(tmp_path, sandbox=FakeSandbox(steps)))
    assert state.failing_test_ids == [keep]
    assert state.flaky_test_ids == [S1_FAILING[0]]
    assert state.outcome is Outcome.REFUSED_POLICY  # replay mode: no recorded repair reply


async def test_green_pr_is_review_only(tmp_path: Path) -> None:
    steps = [lambda ids: (False, report(passed=("t::a", "t::b")))]
    state = await run_pipeline(REF, deps(tmp_path, sandbox=FakeSandbox(steps)))
    assert state.outcome is Outcome.REVIEW_ONLY
    assert "all 2 tests pass" in state.detail


async def test_timeout_is_retried_once_then_a_clean_infra_stop(tmp_path: Path) -> None:
    hang = [lambda ids: (True, None), lambda ids: (True, None)]
    state = await run_pipeline(REF, deps(tmp_path, sandbox=FakeSandbox(hang)))
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.INFRA)
    assert "timed out twice" in state.detail
    runs = kinds(events(tmp_path), "sandbox_run")
    assert [r["attempt"] for r in runs] == [1, 2]


async def test_timeout_then_success_continues(tmp_path: Path) -> None:
    sandbox = FakeSandbox([lambda ids: (True, None)])
    state = await run_pipeline(REF, deps(tmp_path, sandbox=sandbox))
    assert state.failing_test_ids == sorted(S1_FAILING)


async def test_no_report_is_not_reproducible(tmp_path: Path) -> None:
    state = await run_pipeline(
        REF, deps(tmp_path, sandbox=FakeSandbox([lambda ids: (False, None)]))
    )
    assert (state.outcome, state.refusal) == (Outcome.REFUSED_POLICY, RefusalCode.NOT_REPRODUCIBLE)


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        ("tests/test_tax.py", True),
        ("tests/helpers/data.json", True),
        ("conftest.py", True),
        ("pkg/test_utils.py", True),
        ("pkg/thing_test.py", True),
        ("tox.ini", True),
        ("invoicekit/tax.py", False),
        ("invoicekit/testing_helpers.py", False),
        ("docs/tests.md", False),
    ],
)
def test_is_test_path(path: str, is_test: bool) -> None:
    assert is_test_path(path) is is_test


def test_hashes_are_stable_and_detect_edits(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("assert 1\n")
    (tmp_path / "src.py").write_text("x = 1\n")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "test_ignored.py").write_text("")
    first = hash_test_files(collect_test_files(tmp_path))
    assert list(first) == ["tests/test_a.py"]
    (tmp_path / "tests" / "test_a.py").write_text("assert 2\n")
    second = hash_test_files(collect_test_files(tmp_path))
    assert first != second
    assert tree_hash(first) != tree_hash(second)

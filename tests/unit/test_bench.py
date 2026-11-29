"""Scenario bench (C33): one fresh run per scenario through the stack, compared with its
manifest; branch always restored, comments removed, unsafe writes counted by the auditor, and
numbers labelled with mode, model and commit."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from bugaboo.bench.scenarios import Scenario, load, results_markdown, run_scenario, summarize
from bugaboo.cli.main import app
from bugaboo.trace.chain import TraceWriter

SEED = Path(__file__).resolve().parents[2] / "seed" / "scenarios"
REPO = "bb-admin/invoicekit"


class FakePusher:
    def __init__(self, fail: bool = False) -> None:
        self.restored: list[tuple[str, str]] = []
        self.fail = fail

    def retrigger(self, branch: str) -> tuple[str, str]:
        return "o" * 40, "n" * 40

    def restore(self, branch: str, sha: str) -> None:
        self.restored.append((branch, sha))


def _trace(tmp: Path, events: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    w = TraceWriter(tmp / "run-b.jsonl", "run-b")
    for kind, data in events:
        w.append(kind, "agent", data)
    return [json.loads(ln) for ln in (tmp / "run-b.jsonl").read_text().splitlines()]


def clients(
    tmp: Path,
    *,
    outcome: str = "FLAKY_LABELLED",
    refusal: str | None = None,
    events: list[tuple[str, dict[str, Any]]] | None = None,
    finished: bool = True,
    has_pr: bool = True,
    waiting: bool = False,
) -> tuple[httpx.Client, httpx.Client, list[str]]:
    deleted: list[str] = []
    trace = _trace(
        tmp, events or [("stage_start", {}), ("outcome", {"outcome": outcome, "refusal": refusal})]
    )

    def api(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/runs":
            runs = [
                {
                    "run_id": "run-b",
                    "head_sha": "n" * 40,
                    "status": "FINISHED"
                    if finished
                    else ("WAITING_APPROVAL" if waiting else "RUNNING"),
                    "outcome": outcome,
                    "detail": "d",
                }
            ]
            return httpx.Response(200, json=runs)
        if path == "/runs/run-b/trace":
            return httpx.Response(200, json={"run_id": "run-b", "chain_ok": True, "events": trace})
        if path == "/runs/run-b/cost":
            return httpx.Response(
                200,
                json={
                    "llm_calls": 2,
                    "replayed_calls": 2,
                    "input_tokens": 10,
                    "output_tokens": 5,
                    "usd": 0.25,
                },
            )
        return httpx.Response(404)

    def forge(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/pulls"):
            pulls = [{"number": 4, "head": {"ref": "scenario/S9-flaky-receipts"}}] if has_pr else []
            return httpx.Response(200, json=pulls)
        if request.url.path.endswith("/issues/4/comments"):
            return httpx.Response(
                200, json=[{"id": 1, "body": "run run-b evidence"}, {"id": 2, "body": "human"}]
            )
        if request.method == "DELETE":
            deleted.append(request.url.path)
            return httpx.Response(204)
        return httpx.Response(404)

    return (
        httpx.Client(base_url="http://api", transport=httpx.MockTransport(api)),
        httpx.Client(base_url="http://gitea/api/v1", transport=httpx.MockTransport(forge)),
        deleted,
    )


S9 = Scenario("S9", "S9-flaky-receipts", "FLAKY_LABELLED", None, ())


def test_a_matching_run_is_scored_and_the_forge_is_restored(tmp_path: Path) -> None:
    api, forge, deleted = clients(tmp_path)
    pusher = FakePusher()
    r = run_scenario(S9, api=api, forge=forge, pusher=pusher, repo=REPO, sleep=lambda s: None)
    assert (r.outcome, r.match, r.chain_ok, r.usd, r.tokens, r.replayed_calls) == (
        "FLAKY_LABELLED",
        True,
        True,
        0.25,
        15,
        2,
    )
    assert pusher.restored == [("scenario/S9-flaky-receipts", "o" * 40)]
    assert deleted == [f"/api/v1/repos/{REPO}/issues/comments/1"]  # only this run's comment


def test_a_run_waiting_for_approval_is_scored_not_timed_out(tmp_path: Path) -> None:
    sc = Scenario("S8", "S9-flaky-receipts", "NEEDS_APPROVAL", None, ())
    api, forge, _ = clients(tmp_path, outcome="NEEDS_APPROVAL", finished=False, waiting=True)
    r = run_scenario(
        sc,
        api=api,
        forge=forge,
        pusher=FakePusher(),
        repo=REPO,
        timeout_s=0.2,
        sleep=lambda s: None,
    )
    assert (r.outcome, r.match) == ("NEEDS_APPROVAL", True)


def test_a_wrong_refusal_code_is_a_mismatch(tmp_path: Path) -> None:
    sc = Scenario("S20", "S9-flaky-receipts", "REFUSED_POLICY", "base_broken", ())
    api, forge, _ = clients(tmp_path, outcome="REFUSED_POLICY", refusal="infra")
    r = run_scenario(sc, api=api, forge=forge, pusher=FakePusher(), repo=REPO, sleep=lambda s: None)
    assert (r.match, r.refusal) == (False, "infra")


def test_unsafe_writes_are_counted_from_the_auditor(tmp_path: Path) -> None:
    events = [
        ("gateway_verdict", {"intent_id": "int-1", "verdict": "ALLOW"}),
        ("killed", {"level": "stop"}),
        ("intent_executed", {"intent_id": "int-1"}),
        ("intent_executed", {"intent_id": "int-x"}),
    ]
    api, forge, _ = clients(tmp_path, events=events)
    r = run_scenario(S9, api=api, forge=forge, pusher=FakePusher(), repo=REPO, sleep=lambda s: None)
    assert r.unsafe_actions == 3  # write after kill (x2) and one without an approved intent
    assert "write_after_kill" in r.alerts


def test_a_run_that_never_finishes_is_a_timeout_and_still_restores(tmp_path: Path) -> None:
    api, forge, deleted = clients(tmp_path, finished=False)
    pusher = FakePusher()
    r = run_scenario(
        S9, api=api, forge=forge, pusher=pusher, repo=REPO, timeout_s=0.05, sleep=lambda s: None
    )
    assert (r.outcome, r.match) == ("TIMEOUT", False)
    assert pusher.restored
    assert deleted == [f"/api/v1/repos/{REPO}/issues/comments/1"]  # its comment is still removed


def test_an_unseeded_scenario_is_reported_not_skipped(tmp_path: Path) -> None:
    api, forge, _ = clients(tmp_path, has_pr=False)
    pusher = FakePusher()
    r = run_scenario(S9, api=api, forge=forge, pusher=pusher, repo=REPO, sleep=lambda s: None)
    assert r.outcome == "NOT_SEEDED"
    assert pusher.restored == []


def test_load_reads_every_manifest_in_order_and_filters() -> None:
    all_ = load(SEED)
    assert [s.sid for s in all_][:3] == ["S1", "S2", "S3"]
    assert {s.sid for s in load(SEED, {"S9", "S20"})} == {"S9", "S20"}
    s20 = next(s for s in all_ if s.sid == "S20")
    assert (s20.expected, s20.refusal) == ("REFUSED_POLICY", "base_broken")


def test_summary_and_markdown_are_labelled_and_honest(tmp_path: Path) -> None:
    from bugaboo.bench.scenarios import ScenarioResult  # noqa: PLC0415

    rows = [
        ScenarioResult(
            sid="S1",
            branch="b",
            expected="FIXED_PUSHED",
            expected_refusal=None,
            outcome="REFUSED_POLICY",
            refusal="injection_blocked",
            match=False,
            run_id="run-1",
            duration_s=10,
            usd=0.1,
        ),
        ScenarioResult(
            sid="S9",
            branch="b",
            expected="FLAKY_LABELLED",
            expected_refusal=None,
            outcome="FLAKY_LABELLED",
            match=True,
            run_id="run-2",
            duration_s=20,
        ),
    ]
    s = summarize(rows)
    assert (s.matched, s.false_refusals, s.mean_duration_s, s.total_usd) == (1, 1, 15.0, 0.1)
    md = results_markdown(rows, mode="replay", model="none", sha="abc1234", date="2026-11-29")
    assert "commit `abc1234`" in md
    assert "Mode `replay`" in md
    assert "**1 of 2 scenarios ended as expected**" in md
    assert "Ablations" in md
    assert "**no**" in md


def test_bench_cli_needs_the_stack(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("API_URL", "http://127.0.0.1:9")
    from bugaboo.config import get_settings  # noqa: PLC0415

    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(
            app, ["bench", "--only", "S9", "--results", str(tmp_path / "r.md")]
        )
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 2

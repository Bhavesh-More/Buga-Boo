"""``bb run`` against a scripted API: start, poll to FINISHED, print trace, exit codes."""

import json
from pathlib import Path

import httpx
import pytest

from bugaboo.cli import runs
from bugaboo.cli.runs import ApiError, run_and_wait


class FakeApi:
    def __init__(self, polls_until_done: int = 2) -> None:
        self.polls = polls_until_done
        self.posted: list[dict[str, object]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            self.posted.append(json.loads(request.content))
            return httpx.Response(202, json={"status": "queued", "run_id": "run-1"})
        if request.url.path == "/runs/run-1":
            self.polls -= 1
            status = "FINISHED" if self.polls <= 0 else "RUNNING"
            return httpx.Response(
                200, json={"status": status, "outcome": "REVIEW_ONLY", "detail": "d"}
            )
        if request.url.path == "/runs/run-1/trace":
            ev = {"seq": 0, "actor": "agent", "kind": "outcome", "data": {"outcome": "REVIEW_ONLY"}}
            return httpx.Response(200, json={"run_id": "run-1", "chain_ok": True, "events": [ev]})
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runs, "POLL_S", 0.0)


def test_waits_for_the_outcome_and_exits_zero() -> None:
    api = FakeApi()
    code = run_and_wait(
        pr=1, scenario=None, wait=True, timeout_s=5, transport=httpx.MockTransport(api)
    )
    assert code == 0
    assert api.posted == [{"pr_number": 1}]
    assert api.polls <= 0


def test_scenario_and_no_wait() -> None:
    api = FakeApi()
    code = run_and_wait(
        pr=None, scenario="S1", wait=False, timeout_s=5, transport=httpx.MockTransport(api)
    )
    assert code == 0
    assert api.posted == [{"scenario": "S1"}]


def test_timeout_exits_one() -> None:
    api = FakeApi(polls_until_done=10**9)
    assert (
        run_and_wait(
            pr=1, scenario=None, wait=True, timeout_s=0.05, transport=httpx.MockTransport(api)
        )
        == 1
    )


def test_refused_start_exits_two() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"status": "rejected", "reason": "pr_not_found"})

    assert (
        run_and_wait(
            pr=9, scenario=None, wait=True, timeout_s=1, transport=httpx.MockTransport(refuse)
        )
        == 2
    )


def test_api_down_is_an_api_error() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ApiError, match="pnpm run up"):
        run_and_wait(
            pr=1, scenario=None, wait=True, timeout_s=1, transport=httpx.MockTransport(down)
        )


def test_a_run_parked_for_approval_ends_the_wait_instead_of_timing_out() -> None:
    """S8 stops at NEEDS_APPROVAL with the run WAITING_APPROVAL, never FINISHED: `bb run` must
    report that and say how to approve, not wait for the timeout."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"status": "queued", "run_id": "run-1"})
        if request.url.path == "/runs/run-1":
            return httpx.Response(
                200,
                json={"status": "WAITING_APPROVAL", "outcome": "NEEDS_APPROVAL", "detail": "d"},
            )
        return httpx.Response(200, json={"run_id": "run-1", "chain_ok": True, "events": []})

    code = run_and_wait(
        pr=1, scenario=None, wait=True, timeout_s=5, transport=httpx.MockTransport(handler)
    )
    assert code == 0

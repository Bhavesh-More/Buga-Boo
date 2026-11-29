"""``bb watch`` (C27): SSE parsing, folding trace events into rows, rendering, and following a
run to its outcome over a real HTTP stream (MockTransport)."""

import json
from typing import Any

import httpx
from rich.console import Console

from bugaboo.cli.watch import Board, parse_sse, plain, render, watch


def ev(kind: str, seq: int, run: str = "run-a", **data: Any) -> dict[str, Any]:
    return {"run_id": run, "seq": seq, "kind": kind, "actor": "agent", "data": data}


def sse(*events: dict[str, Any], hello: str = "replay") -> bytes:
    parts = [f'event: hello\ndata: {{"mode": "{hello}"}}\n\n', ": comment line\n\n"]
    parts += [
        f"event: trace\nid: {i}-0\ndata: {json.dumps(e)}\n\n" for i, e in enumerate(events, 1)
    ]
    return "".join(parts).encode()


def test_parse_sse_handles_comments_multiline_and_a_missing_final_blank() -> None:
    lines = ["event: hello", "data: a", "data: b", "", ": ping", "", "event: trace", "data: {}"]
    assert list(parse_sse(lines)) == [("hello", "a\nb"), ("trace", "{}")]


def test_board_folds_a_whole_run() -> None:
    b = Board()
    for e in [
        ev("stage_start", 0, stage="repair"),
        ev("llm_call", 1, input_tokens=1000, output_tokens=100, usd=0.006, replayed=True),
        ev("repair_attempt", 2, failing_tests_pass=False),
        ev("repair_attempt", 3, failing_tests_pass=True),
        ev("gateway_verdict", 4, verdict="DENY", rules=["PATH_CI_CONFIG"]),
        ev("gateway_verdict", 5, verdict="ALLOW", rules=[]),
        ev("outcome", 6, outcome="FIXED_PUSHED"),
        ev("run_finished", 7, outcome="FIXED_PUSHED"),
    ]:
        b.apply(e)
    r = b.rows["run-a"]
    assert (r.stage, r.candidates, r.passing, r.allowed, r.denied) == (
        "finished",
        2,
        1,
        1,
        ["PATH_CI_CONFIG"],
    )
    assert (r.tokens, r.usd, r.replayed, r.outcome) == (1100, 0.006, True, "FIXED_PUSHED")


def test_board_ignores_replays_and_junk() -> None:
    b = Board()
    assert b.apply(ev("llm_call", 3, usd=1.0)) is not None
    assert b.apply(ev("llm_call", 3, usd=1.0)) is None
    assert b.apply(ev("llm_call", 2, usd=1.0)) is None
    assert b.apply({"run_id": 1, "seq": 0, "kind": "x"}) is None
    assert b.apply({"run_id": "run-a", "seq": 9, "kind": "llm_call", "data": "nope"}) is not None
    assert b.rows["run-a"].usd == 1.0


def test_kill_and_pause_are_visible() -> None:
    b = Board()
    b.apply(ev("paused", 0))
    assert b.rows["run-a"].paused
    b.apply(ev("killed", 1, latency_ms=80.7))
    console = Console(record=True, width=160)
    console.print(render(b))
    text = console.export_text()
    assert "KILLED in 81 ms" in text
    assert "PAUSED" not in text


def test_render_labels_the_mode_and_replayed_cost() -> None:
    b = Board(mode="replay")
    b.apply(ev("llm_call", 0, input_tokens=1, output_tokens=1, usd=0.5, replayed=True))
    console = Console(record=True, width=160)
    console.print(render(b))
    text = console.export_text()
    assert "replay mode" in text
    assert "(replayed)" in text


def test_watch_follows_a_run_until_its_outcome() -> None:
    body = sse(
        ev("stage_start", 0, stage="reproduce"),
        ev("stage_start", 0, run="run-b", stage="x"),
        ev("killed", 1, latency_ms=50.0),
        ev("stage_start", 2, stage="never seen"),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/events"
        assert request.url.params.get("run_id") == "run-a"
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    console = Console(record=True, width=200)
    code = watch(
        run_id="run-a",
        plain_output=True,
        until_done=True,
        console=console,
        transport=httpx.MockTransport(handler),
    )
    out = console.export_text()
    assert code == 0
    assert "outcome=KILLED" in out
    assert "never seen" not in out  # stopped at the outcome


def test_watch_reports_an_unreachable_api() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    console = Console(record=True)
    assert watch(console=console, transport=httpx.MockTransport(down)) == 2
    assert "API unreachable" in console.export_text()


def test_watch_reports_a_bad_status() -> None:
    console = Console(record=True)
    code = watch(console=console, transport=httpx.MockTransport(lambda r: httpx.Response(422)))
    assert code == 2


def test_plain_line() -> None:
    b = Board()
    row = b.apply(ev("gateway_verdict", 0, verdict="DENY", rules=["TEXT_MENTION"]))
    assert row is not None
    assert "denied=TEXT_MENTION" in plain(row, "gateway_verdict")


def test_until_done_waits_for_run_finished_not_just_the_outcome() -> None:
    body = sse(
        ev("outcome", 0, outcome="REFUSED_POLICY"),
        ev("stage_start", 1, stage="report"),
        ev("run_finished", 2),
    )

    console = Console(record=True, width=200)
    code = watch(
        run_id="run-a",
        plain_output=True,
        until_done=True,
        console=console,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)),
    )
    lines = [ln for ln in console.export_text().splitlines() if ln.strip()]
    assert code == 0
    assert lines[-1].split()[1] == "run_finished"

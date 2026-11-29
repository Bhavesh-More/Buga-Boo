"""``bb verify`` on traces and ``bb replay`` (C28): committed real traces verify, the tampered
fixture fails at the edited event, and replay renders a run from file or from the API."""

import json
import shutil
from pathlib import Path

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

from bugaboo.cli.main import EXIT_NOT_IMPLEMENTED, app
from bugaboo.cli.replay import replay_run
from bugaboo.trace.chain import TraceError, TraceWriter
from bugaboo.trace.replay import iter_events, locate, summary, verify_traces

ROOT = Path(__file__).resolve().parents[2]
TRACES = ROOT / "traces"
TAMPERED = ROOT / "tests" / "fixtures" / "tampered-trace.jsonl"
runner = CliRunner()


def test_every_committed_trace_verifies() -> None:
    files = sorted(TRACES.glob("*.jsonl"))
    assert files, "commit at least one real trace under traces/"
    console = Console(record=True, width=200)
    assert verify_traces(TRACES, console) == 0
    assert f"{len(files)} of {len(files)} trace(s) verified" in console.export_text()


def test_the_tampered_fixture_fails_at_the_edited_event() -> None:
    console = Console(record=True, width=200)
    assert verify_traces(TAMPERED, console) == 1
    out = console.export_text()
    assert "chain BROKEN at seq 37" in out
    assert "hash does not match" in out


@pytest.mark.parametrize("edit", ["drop_middle", "reorder", "append_forged", "truncate_line"])
def test_any_edit_to_a_real_trace_breaks_it(tmp_path: Path, edit: str) -> None:
    src = next(iter(sorted(TRACES.glob("*.jsonl"))))
    lines = src.read_text().splitlines()
    if edit == "drop_middle":
        lines = lines[:5] + lines[6:]
    elif edit == "reorder":
        lines[3], lines[4] = lines[4], lines[3]
    elif edit == "append_forged":
        forged = json.loads(lines[-1]) | {
            "seq": len(lines),
            "kind": "outcome",
            "data": {"outcome": "FIXED_PUSHED"},
        }
        lines.append(json.dumps(forged))
    else:
        lines[2] = lines[2][:-10]
    bad = tmp_path / src.name
    bad.write_text("\n".join(lines) + "\n")
    assert verify_traces(bad, Console(record=True)) == 1


def test_verify_cli_exit_codes(tmp_path: Path) -> None:
    assert runner.invoke(app, ["verify", str(TRACES)]).exit_code == 0
    assert runner.invoke(app, ["verify", str(TAMPERED)]).exit_code == 1
    assert runner.invoke(app, ["verify", str(tmp_path)]).exit_code == 1  # nothing to verify


@pytest.mark.trace_kinds_unchecked
def test_iter_events_reads_in_order_and_rejects_junk(tmp_path: Path) -> None:
    w = TraceWriter(tmp_path / "run-x.jsonl", "run-x")
    for i in range(3):
        w.append("e", "agent", {"i": i})
    assert [e.seq for e in iter_events(tmp_path / "run-x.jsonl")] == [0, 1, 2]
    (tmp_path / "bad.jsonl").write_text('{"seq": 0}\n')
    with pytest.raises(TraceError, match=r"bad\.jsonl:1"):
        list(iter_events(tmp_path / "bad.jsonl"))


def test_locate_never_escapes_the_trace_dirs(tmp_path: Path) -> None:
    (tmp_path / "run-a.jsonl").write_text("")
    assert locate("run-a", [tmp_path]) == tmp_path / "run-a.jsonl"
    for bad in ("../run-a", "run-a/../../etc", "x"):
        assert locate(bad, [tmp_path]) is None


def test_replay_renders_a_committed_run() -> None:
    src = next(iter(sorted(TRACES.glob("*.jsonl"))))
    console = Console(record=True, width=220)
    assert replay_run(src.stem, console=console, dirs=[TRACES]) == 0
    out = console.export_text()
    assert f"replay {src.stem}" in out
    assert "chain OK" in out
    assert "run_finished" in out or "killed" in out


def test_replay_of_a_tampered_trace_says_broken_and_exits_1(tmp_path: Path) -> None:
    shutil.copy(TAMPERED, tmp_path / "run-20261129T042516-0d6d330f.jsonl")
    console = Console(record=True, width=220)
    assert replay_run("run-20261129T042516-0d6d330f", console=console, dirs=[tmp_path]) == 1
    assert "chain BROKEN" in console.export_text()


def test_replay_falls_back_to_the_api() -> None:
    events = [
        json.loads(ln) for ln in next(iter(sorted(TRACES.glob("*.jsonl")))).read_text().splitlines()
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/runs/run-only-on-api/trace"
        return httpx.Response(
            200, json={"run_id": "run-only-on-api", "chain_ok": True, "events": events}
        )

    console = Console(record=True, width=220)
    assert (
        replay_run(
            "run-only-on-api", console=console, dirs=[], transport=httpx.MockTransport(handler)
        )
        == 0
    )
    assert "chain OK" in console.export_text()


def test_replay_of_an_unknown_run_exits_1() -> None:
    console = Console(record=True)
    down = httpx.MockTransport(lambda r: httpx.Response(404))
    assert replay_run("run-nope", console=console, dirs=[], transport=down) == 1


def test_llm_replay_is_honest_about_missing_recordings() -> None:
    result = runner.invoke(app, ["replay", "run-x", "--llm-replay"])
    assert result.exit_code == EXIT_NOT_IMPLEMENTED


def test_summaries_name_what_matters() -> None:
    from bugaboo.trace.chain import TraceEvent  # noqa: PLC0415

    def e(event_kind: str, **data: object) -> TraceEvent:
        return TraceEvent(
            seq=0,
            ts="2026-11-29T00:00:00Z",
            run_id="run-x",
            kind=event_kind,
            actor="agent",
            data=data,
            prev_hash="0" * 64,
            hash="0" * 64,
        )  # type: ignore[arg-type]

    assert (
        summary(e("gateway_verdict", kind="push_commit", verdict="DENY", rules=["PATH_CI_CONFIG"]))
        == "push_commit → DENY (PATH_CI_CONFIG)"
    )
    assert "(replayed)" in summary(
        e("llm_call", purpose="repair 1", model="m", usd=0.1, replayed=True)
    )
    assert (
        summary(e("killed", level="stop", latency_ms=80, containers_killed=1))
        == "stop in 80 ms, 1 container(s)"
    )
    assert len(summary(e("other", blob="x" * 500))) <= 120

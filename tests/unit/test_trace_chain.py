from pathlib import Path

import pytest

from bugaboo.trace.chain import GENESIS, TraceError, TraceWriter, compute_hash, verify_chain


def _write(path: Path, n: int = 5) -> TraceWriter:
    w = TraceWriter(path, "run-1")
    for i in range(n):
        w.append("tool_call", "agent", {"i": i, "text": "héllo"})
    return w


def test_chain_links_and_verifies(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    w = _write(path)
    report = verify_chain(path)
    assert report.ok
    assert report.events == 5
    assert report.head_hash == w.head_hash != GENESIS


def test_first_event_links_to_genesis(tmp_path: Path) -> None:
    ev = TraceWriter(tmp_path / "t.jsonl", "r").append("stage_start", "agent", {})
    assert ev.seq == 0
    assert ev.prev_hash == GENESIS
    assert ev.hash == compute_hash(ev)


def test_editing_a_byte_breaks_the_chain_at_that_event(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    _write(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[2] = lines[2].replace('"i": 2', '"i": 9')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = verify_chain(path)
    assert not report.ok
    assert report.first_bad_seq == 2


def test_deleting_an_event_breaks_the_chain(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    _write(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    del lines[1]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = verify_chain(path)
    assert not report.ok
    assert report.first_bad_seq == 1


def test_truncating_the_tail_is_still_a_valid_prefix_but_head_hash_changes(tmp_path: Path) -> None:
    """Tail truncation keeps a valid chain; the proof bundle's trace_head_hash catches it."""
    path = tmp_path / "t.jsonl"
    w = _write(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[:3]) + "\n", encoding="utf-8")
    report = verify_chain(path)
    assert report.ok
    assert report.head_hash != w.head_hash


def test_reopening_continues_the_same_chain(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    _write(path, 3)
    w2 = TraceWriter(path, "run-1")
    ev = w2.append("outcome", "agent", {"outcome": "KILLED"})
    assert ev.seq == 3
    assert verify_chain(path).ok


def test_reopening_with_another_run_id_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    _write(path, 1)
    with pytest.raises(TraceError, match="run-1"):
        TraceWriter(path, "run-2")


def test_garbage_line_is_reported_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    _write(path, 2)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not json\n")
    report = verify_chain(path)
    assert not report.ok
    assert report.first_bad_seq == 2
    assert report.reason == "unparseable"

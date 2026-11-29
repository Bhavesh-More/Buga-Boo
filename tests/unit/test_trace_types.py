"""Feature 0.6: the trace kind registry."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from bugaboo.trace import types as tt
from bugaboo.trace.chain import TraceWriter

ROOT = Path(__file__).resolve().parents[2]


def test_unknown_kind_is_rejected() -> None:
    assert not tt.is_known("bogus_kind")
    with pytest.raises(tt.UnknownTraceKindError):
        tt.require_known("bogus_kind")
    with pytest.raises(tt.UnknownTraceKindError):
        tt.namespace("bogus_kind")


def test_decision_kinds_are_registered() -> None:
    for kind in (
        "decision_requested",
        "decision_answered",
        "decision_merged",
        "decision_fallback",
        "decision_disagreement",
    ):
        assert tt.namespace(kind) is tt.Namespace.DECISION
    assert tt.namespace("injection_scored") is tt.Namespace.INJECTION


def test_committed_traces_use_registered_kinds() -> None:
    files = [*(ROOT / "traces").glob("*.jsonl"), *(ROOT / "tests/fixtures").glob("*.jsonl")]
    assert files
    unknown: set[str] = set()
    for path in files:
        for line in path.read_text().splitlines():
            if line.strip():
                kind = json.loads(line)["kind"]
                if not tt.is_known(kind):
                    unknown.add(f"{path.name}:{kind}")
    assert not unknown, sorted(unknown)


def _str_candidates(node: ast.expr) -> list[str]:
    nodes = [node.body, node.orelse] if isinstance(node, ast.IfExp) else [node]
    return [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def test_literal_kinds_in_source_are_registered() -> None:
    unknown: set[str] = set()
    for path in (ROOT / "src/bugaboo").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            name = node.func.attr
            if name == "emit" and len(node.args) >= 3:
                found = _str_candidates(node.args[0])
            elif name == "_trace" and len(node.args) >= 2:
                found = _str_candidates(node.args[1])
            else:
                continue
            unknown.update(f"{path.name}:{k}" for k in found if not tt.is_known(k))
    assert not unknown, sorted(unknown)


def test_runtime_check_catches_unknown_kind(tmp_path: Path) -> None:
    writer = TraceWriter(tmp_path / "t.jsonl", "r")
    with pytest.raises(pytest.fail.Exception):
        writer.append("bogus_kind", "agent", {})

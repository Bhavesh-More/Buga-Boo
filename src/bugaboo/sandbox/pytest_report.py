"""pytest invocation for the sandbox and parsing of its pytest-json-report output.

Build plan: "Diff-anchored, log-first localization" ("Code parses pytest JSON") and WOW
feature 1 (the contract compares passed/failed test IDs before and after a patch).
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict

from bugaboo.sandbox.runner import REPORT_DIR, REPORT_FILE, WORKDIR

FAILED_OUTCOMES = frozenset({"failed", "error"})


class TestOutcomes(BaseModel):
    """Test IDs by outcome. ``collection_errors`` are files that could not be imported."""

    __test__ = False  # not a pytest test class
    model_config = ConfigDict(frozen=True)

    passed: frozenset[str] = frozenset()
    failed: frozenset[str] = frozenset()
    skipped: frozenset[str] = frozenset()
    collection_errors: frozenset[str] = frozenset()
    exit_code: int

    @property
    def green(self) -> bool:
        return self.exit_code == 0 and not self.failed and not self.collection_errors


PER_TEST_TIMEOUT_S = 60


def pytest_argv(
    test_ids: tuple[str, ...] = (), *, per_test_timeout_s: int = PER_TEST_TIMEOUT_S
) -> tuple[str, ...]:
    """argv for one sandboxed pytest run. Writes a JSON report into the workspace."""
    return (
        "python",
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "--json-report",
        f"--json-report-file={WORKDIR}/{REPORT_DIR}/{REPORT_FILE}",
        "--json-report-omit=log,warnings,keywords",
        f"--timeout={per_test_timeout_s}",
        *test_ids,
    )


def parse_report(report_json: str) -> TestOutcomes:
    """pytest-json-report document -> outcomes. Raises ValueError on a malformed report."""
    try:
        doc: dict[str, Any] = json.loads(report_json)
    except json.JSONDecodeError as exc:
        raise ValueError("pytest report is not JSON") from exc
    buckets: dict[str, set[str]] = {"passed": set(), "failed": set(), "skipped": set()}
    for test in doc.get("tests", []):
        outcome = test.get("outcome")
        node = test.get("nodeid")
        if not isinstance(node, str):
            continue
        if outcome in FAILED_OUTCOMES:
            buckets["failed"].add(node)
        elif outcome in buckets:
            buckets[outcome].add(node)
    errors = {
        c["nodeid"]
        for c in doc.get("collectors", [])
        if c.get("outcome") == "failed" and isinstance(c.get("nodeid"), str) and c["nodeid"]
    }
    return TestOutcomes(
        passed=frozenset(buckets["passed"]),
        failed=frozenset(buckets["failed"]),
        skipped=frozenset(buckets["skipped"]),
        collection_errors=frozenset(errors),
        exit_code=int(doc.get("exitcode", -1)),
    )


_TIMEOUT = re.compile(r"Timeout \(>[\d.]+s\) from pytest-timeout")


def timed_out(report_json: str, test_ids: set[str]) -> list[str]:
    """Tests that pytest-timeout stopped (they hang; S10), from the JSON report."""
    try:
        doc: dict[str, Any] = json.loads(report_json)
    except json.JSONDecodeError:
        return []
    out = []
    for test in doc.get("tests", []):
        node = test.get("nodeid")
        for phase in ("setup", "call", "teardown"):
            crash = (test.get(phase) or {}).get("crash") or {}
            if node in test_ids and _TIMEOUT.search(str(crash.get("message", ""))):
                out.append(node)
                break
    return sorted(set(out))


class Frame(BaseModel):
    """One traceback location of a failing test, relative to the repo root."""

    model_config = ConfigDict(frozen=True)

    path: str
    lineno: int


def _relative(path: str) -> str | None:
    rel = path.removeprefix(f"{WORKDIR}/").lstrip("/") if path.startswith(WORKDIR) else path
    if not rel or rel.startswith("..") or rel.startswith("/"):
        return None  # outside the repo (stdlib, site-packages)
    return rel


def failure_frames(report_json: str, test_ids: frozenset[str] | set[str]) -> dict[str, list[Frame]]:
    """Traceback frames (crash first) of the given failing tests. Messages are not returned:
    they are untrusted output and never drive localization."""
    doc: dict[str, Any] = json.loads(report_json)
    frames: dict[str, list[Frame]] = {}
    for test in doc.get("tests", []):
        node = test.get("nodeid")
        if node not in test_ids:
            continue
        found: list[Frame] = []
        for phase in ("setup", "call", "teardown"):
            info = test.get(phase) or {}
            entries = [info.get("crash") or {}, *(info.get("traceback") or [])]
            for entry in entries:
                rel = _relative(str(entry.get("path") or ""))
                line = entry.get("lineno")
                if rel and isinstance(line, int):
                    frame = Frame(path=rel, lineno=line)
                    if frame not in found:
                        found.append(frame)
        frames[node] = found
    return frames

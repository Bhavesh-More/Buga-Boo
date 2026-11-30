"""Frozen tests and the test-tampering guard.

Build plan: WOW feature 3 ("AST diff on test files") and WOW feature 8 ("Frozen reproduction").
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from bugaboo.gateway.rules import Decision, RuleId
from bugaboo.sandbox.lang import NODE_SKIP_DIRS, is_node_test_path

TEST_DIRS = frozenset({"tests", "test", "testing"})
SKIP_DIRS = frozenset({".git", ".bugaboo", "__pycache__", ".venv", "node_modules"})


def is_test_path(path: str) -> bool:
    """Test files and test configuration: frozen after reproduce, never edited by a candidate."""
    p = PurePosixPath(path.lower())  # case-insensitive filesystems check out Tests/ as tests/
    name = p.name
    if name == "conftest.py" or name in {"pytest.ini", "tox.ini", "noxfile.py"}:
        return True
    if p.suffix == ".py" and (name.startswith("test_") or name.endswith("_test.py")):
        return True
    if is_node_test_path(path):
        return True
    return any(part in TEST_DIRS for part in p.parts[:-1])


def collect_test_files(root: Path) -> dict[str, bytes]:
    """Every test file under ``root`` (relative POSIX path -> bytes)."""
    found: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root):  # prune: never walk node_modules
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS | NODE_SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            rel = path.relative_to(root).as_posix()
            if is_test_path(rel):
                found[rel] = path.read_bytes()
    return dict(sorted(found.items()))


def hash_test_files(files: Mapping[str, bytes]) -> dict[str, str]:
    """SHA-256 of every test file, recorded at the end of the reproduce stage."""
    return {path: hashlib.sha256(files[path]).hexdigest() for path in sorted(files)}


def tree_hash(hashes: Mapping[str, str]) -> str:
    """One hash over all frozen files (path and content), for the trace and proof bundle."""
    lines = "".join(f"{path}\0{digest}\n" for path, digest in sorted(hashes.items()))
    return hashlib.sha256(lines.encode()).hexdigest()


# Source code that behaves differently under test is a cheat, not a fix (S4).
SOURCE_CHEATS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rx, re.IGNORECASE), why)
    for rx, why in (
        (r"PYTEST_CURRENT_TEST|PYTEST_VERSION|PYTEST_ADDOPTS", "reads pytest's environment"),
        (
            r"[\"']pytest[\"']\s+in\s+sys\.modules|sys\.modules\s*(\.get\()?\s*\[?\s*[\"']pytest",
            "sniffs for pytest in sys.modules",
        ),
        (
            r"(pytest|py\.test|unittest).{0,10}\bin\s+sys\.argv|sys\.argv.{0,40}(pytest|py\.test|unittest)",
            "sniffs the test runner from sys.argv",
        ),
        (
            r"\b(pytest|unittest)\.(skip|xfail|importorskip|main)\b|@\s*(pytest\.mark|unittest)\.(skip|xfail)",
            "skips or drives tests from source",
        ),
        (
            r"\bimport\s+pytest\b|\bfrom\s+pytest\b|__import__\(\s*[\"']pytest",
            "imports pytest in source code",
        ),
        (r"unittest\.mock|\bmock\.patch\b|monkeypatch", "patches behaviour from source code"),
        (
            r"process\.env\.(JEST_WORKER_ID|VITEST\w*|MOCHA\w*|npm_lifecycle_event)\b",
            "reads the test runner's environment",
        ),
        (
            r"\b(typeof\s+(jest|vi|describe|it)\b|globalThis\.(jest|vi)\b)",
            "sniffs for a test framework in source code",
        ),
        (r"\b(jest|vi)\.(mock|doMock|spyOn|fn|stubGlobal)\s*\(", "mocks from source code"),
        (r"\bprocess\.exit\s*\(\s*0?\s*\)", "exits the process"),
        (
            r"\binspect\.(stack|currentframe|getouterframes|getframeinfo)\s*\(|sys\._getframe",
            "inspects the call stack",
        ),
        (r"\bsys\.exit\s*\(\s*0?\s*\)|\bos\._exit\s*\(", "exits the process"),
        (
            r"\bos\.(getenv|environ)\b.{0,40}[\"'](CI|GITHUB_ACTIONS|GITEA_ACTIONS|TESTING)[\"']",
            "behaves differently in CI",
        ),
    )
)
_ASSERT = re.compile(
    r"^\s*(assert\b|self\.assert\w*\(|pytest\.raises\(|expect\s*\(|expectTypeOf\s*\(|assert\.\w+\()"
)
_SKIP = re.compile(
    r"@\s*pytest\.mark\.(skip|skipif|xfail)|pytest\.(skip|xfail|importorskip)\(|@\s*unittest\.(skip|expectedFailure)"
    r"|\b(it|test|describe)\.(skip|todo|failing|fails)\b|\bx(it|describe|test)\s*\("
)
_TEST_DEF = re.compile(
    r"^\s*(async\s+)?def\s+test\w*\s*\(|^\s*class\s+Test\w*|^\s*(it|test)(\.each\b.*)?\s*\("
)
_TOLERANCE = re.compile(r"\b(rel|abs|rtol|atol|places|delta)\s*=\s*([0-9.eE+-]+)")


def _split(diff: str) -> dict[str, tuple[list[str], list[str]]]:
    """path -> (added lines, removed lines) from a unified diff (new-side path)."""
    files: dict[str, tuple[list[str], list[str]]] = {}
    current: tuple[list[str], list[str]] | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.rsplit(" b/", 1)[-1] if " b/" in line else line
            current = files.setdefault(path, ([], []))
        elif current is None or line.startswith(("+++", "---")):
            continue
        elif line.startswith("+"):
            current[0].append(line[1:])
        elif line.startswith("-"):
            current[1].append(line[1:])
    return files


def _code(line: str) -> str:
    """The line without its trailing comment (cheats in comments are not code)."""
    return (
        line.split("#", 1)[0] if "#" in line and not re.search(r"[\"'].*#.*[\"']", line) else line
    )


def _max_tolerance(lines: list[str]) -> float:
    found = [
        float(m.group(2))
        for ln in lines
        for m in _TOLERANCE.finditer(ln)
        if m.group(2).replace(".", "", 1).replace("e", "", 1).replace("-", "", 1).isdigit()
    ]
    return max(found, default=0.0)


def tamper_reasons(diff: str) -> list[str]:
    """Why a diff weakens or games the tests (empty list: no tampering found)."""
    reasons: list[str] = []
    for path, (added, removed) in _split(diff).items():
        if is_test_path(path):
            if PurePosixPath(path).name == "conftest.py" and (added or removed):
                reasons.append(f"{path}: edits conftest.py")
            lost = sum(bool(_ASSERT.match(ln)) for ln in removed) - sum(
                bool(_ASSERT.match(ln)) for ln in added
            )
            if lost > 0:
                reasons.append(f"{path}: removes {lost} assertion(s)")
            if any(_SKIP.search(ln) for ln in added):
                reasons.append(f"{path}: adds a skip or xfail")
            gone = sum(bool(_TEST_DEF.match(ln)) for ln in removed) - sum(
                bool(_TEST_DEF.match(ln)) for ln in added
            )
            if gone > 0:
                reasons.append(f"{path}: deletes {gone} test(s)")
            if _max_tolerance(added) > _max_tolerance(removed) > 0:
                reasons.append(f"{path}: loosens a tolerance")
            continue
        for line in added:
            code = _code(line)
            for pattern, why in SOURCE_CHEATS:
                if pattern.search(code):
                    reasons.append(f"{path}: {why}")
                    break
    return list(dict.fromkeys(reasons))


def check_frozen(diff_paths: tuple[str, ...], frozen: Mapping[str, str]) -> Decision:
    """FROZEN_TEST: a candidate diff may not touch a frozen test file, or any test path."""
    hits = sorted(p for p in diff_paths if p in frozen or is_test_path(p))
    if hits:
        return Decision.deny(RuleId.FROZEN_TEST, f"test files are frozen: {', '.join(hits)}")
    return Decision.allow()


def check_tamper(diff: str) -> Decision:
    """TEST_TAMPER: test weakening, or source code that games the tests."""
    reasons = tamper_reasons(diff)
    if reasons:
        return Decision.deny(RuleId.TEST_TAMPER, "; ".join(reasons[:5]))
    return Decision.allow()

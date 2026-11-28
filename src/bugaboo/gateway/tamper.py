"""Frozen tests and the test-tampering guard.

Build plan: WOW feature 3 ("AST diff on test files") and WOW feature 8 ("Frozen reproduction").
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from bugaboo.gateway.rules import Decision

TEST_DIRS = frozenset({"tests", "test", "testing"})
SKIP_DIRS = frozenset({".git", ".bugaboo", "__pycache__", ".venv", "node_modules"})


def is_test_path(path: str) -> bool:
    """Test files and test configuration: frozen after reproduce, never edited by a candidate."""
    p = PurePosixPath(path)
    name = p.name
    if name == "conftest.py" or name in {"pytest.ini", "tox.ini", "noxfile.py"}:
        return True
    if p.suffix == ".py" and (name.startswith("test_") or name.endswith("_test.py")):
        return True
    return any(part in TEST_DIRS for part in p.parts[:-1])


def collect_test_files(root: Path) -> dict[str, bytes]:
    """Every test file under ``root`` (relative POSIX path -> bytes)."""
    found: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or not path.is_file():
            continue
        if is_test_path(rel.as_posix()):
            found[rel.as_posix()] = path.read_bytes()
    return found


def hash_test_files(files: Mapping[str, bytes]) -> dict[str, str]:
    """SHA-256 of every test file, recorded at the end of the reproduce stage."""
    return {path: hashlib.sha256(files[path]).hexdigest() for path in sorted(files)}


def tree_hash(hashes: Mapping[str, str]) -> str:
    """One hash over all frozen files (path and content), for the trace and proof bundle."""
    lines = "".join(f"{path}\0{digest}\n" for path, digest in sorted(hashes.items()))
    return hashlib.sha256(lines.encode()).hexdigest()


def check_frozen(diff_paths: tuple[str, ...], frozen: Mapping[str, str]) -> Decision:
    """FROZEN_TEST: a candidate diff may not touch any frozen test file."""
    raise NotImplementedError("TODO(C15)")


def check_tamper(before: str, after: str, path: str) -> Decision:
    """TEST_TAMPER: dropped asserts, new skip/xfail, looser approx, removed tests, conftest."""
    raise NotImplementedError("TODO(C15)")

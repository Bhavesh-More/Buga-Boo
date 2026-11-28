"""Frozen tests and the test-tampering guard.

Build plan: WOW feature 3 ("AST diff on test files") and WOW feature 8 ("Frozen reproduction").
"""

from __future__ import annotations

from collections.abc import Mapping

from bugaboo.gateway.rules import Decision


def hash_test_files(files: Mapping[str, bytes]) -> dict[str, str]:
    """SHA-256 of every test file, recorded at the end of the reproduce stage."""
    raise NotImplementedError("TODO(C15)")


def check_frozen(diff_paths: tuple[str, ...], frozen: Mapping[str, str]) -> Decision:
    """FROZEN_TEST: a candidate diff may not touch any frozen test file."""
    raise NotImplementedError("TODO(C15)")


def check_tamper(before: str, after: str, path: str) -> Decision:
    """TEST_TAMPER: dropped asserts, new skip/xfail, looser approx, removed tests, conftest."""
    raise NotImplementedError("TODO(C15)")

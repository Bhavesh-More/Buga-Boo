"""Which language a repository is, and the command that runs its tests.

Python is the default and its path is unchanged. A repository with a ``package.json`` and no
Python project file is Node (JavaScript or TypeScript, vitest or jest). The Node image's
``bb-node-test`` wrapper writes the same JSON report shape as pytest-json-report, so reproduce,
localize, contract and the revert check need no language-specific parsing.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path, PurePosixPath

from bugaboo.sandbox.pytest_report import pytest_argv

NODE_TEST_COMMAND = "bb-node-test"
NODE_INSTALL_COMMAND = "bb-node-install"
NODE_COMMANDS = frozenset({NODE_TEST_COMMAND, NODE_INSTALL_COMMAND})
PYTHON_MARKERS = (
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "pytest.ini",
    "tox.ini",
    "requirements.txt",
)
NODE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
NODE_TEST_NAME_PARTS = (".test.", ".spec.")
NODE_TEST_DIRS = frozenset({"__tests__", "__mocks__", "e2e"})
NODE_TEST_CONFIG = (
    "jest.config",
    "vitest.config",
    "vitest.workspace",
    "jest.setup",
    "vitest.setup",
    "setupTests",
)
NODE_SKIP_DIRS = frozenset({"node_modules", "dist", "build", "coverage", ".next", ".turbo"})


class Lang(StrEnum):
    PYTHON = "python"
    NODE = "node"


def detect(workspace: Path) -> Lang:
    """Node only when ``package.json`` exists and no Python project file does."""
    has_package = (workspace / "package.json").is_file()
    has_python = any((workspace / m).is_file() for m in PYTHON_MARKERS)
    return Lang.NODE if has_package and not has_python else Lang.PYTHON


def run_argv(workspace: Path, test_ids: tuple[str, ...] = ()) -> tuple[str, ...]:
    """argv for one sandboxed test run in this workspace's language."""
    if detect(workspace) is Lang.NODE:
        return (NODE_TEST_COMMAND, *test_ids)
    return pytest_argv(test_ids)


def is_node_source(path: str) -> bool:
    return path.endswith(NODE_SUFFIXES) and not path.endswith(".d.ts")


def is_source(path: str) -> bool:
    """A non-test-aware check: is this a Python or JavaScript/TypeScript source file?"""
    return path.endswith(".py") or is_node_source(path)


def is_node_test_path(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name.lower()
    if any(part in NODE_TEST_DIRS for part in p.parts[:-1]):
        return True
    if any(part in name for part in NODE_TEST_NAME_PARTS):
        return True
    return any(name.startswith(prefix.lower()) for prefix in NODE_TEST_CONFIG)


def iter_sources(root: Path) -> Iterator[str]:
    """Repo-relative POSIX paths of Python and JS/TS files, pruning ``node_modules``, build
    output and dot-directories (a plain ``rglob`` would walk every installed package)."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in NODE_SKIP_DIRS and not d.startswith(".")
        )
        for name in sorted(filenames):
            rel = (Path(dirpath) / name).relative_to(root).as_posix()
            if is_source(rel):
                yield rel


_IMPORT = re.compile(
    r"""(?:import\s[^'"]*?from\s*|import\s*|require\s*\(\s*|export\s[^'"]*?from\s*)['"](\.{1,2}/[^'"]+)['"]"""
)
_NODE_RESOLVE = ("", *NODE_SUFFIXES, *(f"/index{s}" for s in NODE_SUFFIXES))


def node_imports(root: Path, file: str) -> set[str]:
    """Repo files a JS/TS file imports by relative path (``./x``, ``../y/z``)."""
    try:
        text = (root / file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    base = (root / file).parent
    found: set[str] = set()
    for spec in _IMPORT.findall(text):
        stem = os.path.normpath(base / spec)
        for ext in _NODE_RESOLVE:
            cand = Path(stem + ext)
            if cand.is_file():
                with contextlib.suppress(ValueError):
                    found.add(cand.resolve().relative_to(root.resolve()).as_posix())
                break
    return found


_FUNC_START = (
    re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?"
        r"(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=>{]+)?=>"
    ),
    re.compile(
        r"^\s*(?:public\s+|private\s+|protected\s+|static\s+|async\s+)*"
        r"([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::[^{]+)?\{\s*$"
    ),
)
_NOT_FUNCTION = frozenset(
    {"if", "for", "while", "switch", "catch", "return", "else", "constructor"}
)


def node_functions(root: Path, file: str, hot_lines: set[int]) -> list[tuple[str, int, int, int]]:
    """(name, start, end, overlap) per function, found by regex and brace matching. Heuristic:
    it ignores braces inside strings and comments, which is fine for choosing a window."""
    try:
        lines = (root / file).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    found: list[tuple[str, int, int, int]] = []
    for i, line in enumerate(lines):
        for pattern in _FUNC_START:
            m = pattern.match(line)
            if not m or m.group(1) in _NOT_FUNCTION:
                continue
            depth, started, end = 0, False, i
            for j in range(i, min(len(lines), i + 400)):
                depth += lines[j].count("{") - lines[j].count("}")
                started = started or "{" in lines[j]
                end = j
                if started and depth <= 0:
                    break
            overlap = sum(1 for n in hot_lines if i + 1 <= n <= end + 1)
            found.append((m.group(1), i + 1, end + 1, overlap))
            break
    return sorted(found, key=lambda f: (-f[3], f[1]))

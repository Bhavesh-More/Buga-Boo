"""Deterministic unified-diff statistics: changed files, binary files, added/removed lines.

Build plan: "Run lifecycle" step 3 (Triage: deterministic risk and size rules) and S11
(truncated diff or binary-only change gives INPUT_INVALID). Pure parsing, no model involved.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, Field

_HEADER = re.compile(r"^diff --git a/(?P<a>.+?) b/(?P<b>.+)$")
_SIDE = re.compile(r"^(?:---|\+\+\+) (?:[ab]/(?P<path>.+)|/dev/null)$")
_RENAME = re.compile(r"^(?:rename|copy) (?:from|to) (?P<path>.+)$")
_MODE = re.compile(r"^(?:new file mode|deleted file mode|new mode|old mode) (?P<mode>\d+)$")
SPECIAL_MODES = frozenset({"120000", "160000"})  # symlink, submodule (gitlink)


class DiffStat(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: tuple[str, ...] = Field(description="New-side paths, in diff order")
    binary_files: tuple[str, ...]
    lines_added: int
    lines_removed: int
    touched: tuple[str, ...] = Field(default=(), description="Every path on either side")
    special: tuple[str, ...] = Field(default=(), description="Symlink or submodule entries")
    unsafe: tuple[str, ...] = Field(default=(), description="Absolute or '..' paths")


class DiffError(ValueError):
    """The diff is empty, truncated or not a unified git diff."""


def is_unsafe_path(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        not path or path.startswith(("/", "~")) or "\\" in path or "\x00" in path or ".." in p.parts
    )


def parse_diff(diff: str) -> DiffStat:
    files: list[str] = []
    touched: list[str] = []
    binary: list[str] = []
    special: list[str] = []
    added = removed = 0
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            header = _HEADER.match(line)
            if not header or header.group("a").startswith('"') or header.group("b").startswith('"'):
                raise DiffError(f"unparseable file header: {line[:120]!r}")
            current = header.group("b")
            files.append(current)
            touched += [header.group("a"), current]
            continue
        if current is None:
            continue
        side, rename, mode = _SIDE.match(line), _RENAME.match(line), _MODE.match(line)
        if side and side.group("path"):
            touched.append(side.group("path"))
        elif rename:
            touched.append(rename.group("path"))
        elif mode and mode.group("mode") in SPECIAL_MODES:
            special.append(current)
        elif line.startswith(("Binary files ", "GIT binary patch")):
            binary.append(current)
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    if not files:
        raise DiffError("diff has no file headers (empty or not a git diff)")
    if diff and not diff.endswith("\n"):
        raise DiffError("diff does not end with a newline (truncated)")
    every = tuple(dict.fromkeys(touched))
    return DiffStat(
        files=tuple(dict.fromkeys(files)),
        binary_files=tuple(dict.fromkeys(binary)),
        lines_added=added,
        lines_removed=removed,
        touched=every,
        special=tuple(dict.fromkeys(special)),
        unsafe=tuple(p for p in every if is_unsafe_path(p)),
    )


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<len>\d+))? @@")


def changed_lines(diff: str) -> dict[str, set[int]]:
    """New-side line numbers each file's diff adds or touches (a removal marks its position)."""
    result: dict[str, set[int]] = {}
    current: str | None = None
    line_no = 0
    for line in diff.splitlines():
        header = _HEADER.match(line)
        if header:
            current = header.group("b")
            result.setdefault(current, set())
            continue
        hunk = _HUNK.match(line)
        if hunk and current is not None:
            line_no = int(hunk.group("start"))
            continue
        if current is None or line.startswith(("+++", "---")):
            continue
        if line.startswith("+"):
            result[current].add(line_no)
            line_no += 1
        elif line.startswith("-"):
            result[current].add(line_no)
        elif line.startswith(" "):
            line_no += 1
    return result

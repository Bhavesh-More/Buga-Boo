"""Deterministic unified-diff statistics: changed files, binary files, added/removed lines.

Build plan: "Run lifecycle" step 3 (Triage: deterministic risk and size rules) and S11
(truncated diff or binary-only change gives INPUT_INVALID). Pure parsing, no model involved.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

_HEADER = re.compile(r"^diff --git a/(?P<a>.+?) b/(?P<b>.+)$")


class DiffStat(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: tuple[str, ...]
    binary_files: tuple[str, ...]
    lines_added: int
    lines_removed: int


class DiffError(ValueError):
    """The diff is empty, truncated or not a unified git diff."""


def parse_diff(diff: str) -> DiffStat:
    files: list[str] = []
    binary: list[str] = []
    added = removed = 0
    current: str | None = None
    for line in diff.splitlines():
        header = _HEADER.match(line)
        if header:
            current = header.group("b")
            files.append(current)
            continue
        if current is None:
            continue
        if line.startswith(("Binary files ", "GIT binary patch")):
            binary.append(current)
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    if not files:
        raise DiffError("diff has no file headers (empty or not a git diff)")
    if diff and not diff.endswith("\n"):
        raise DiffError("diff does not end with a newline (truncated)")
    return DiffStat(
        files=tuple(dict.fromkeys(files)),
        binary_files=tuple(dict.fromkeys(binary)),
        lines_added=added,
        lines_removed=removed,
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

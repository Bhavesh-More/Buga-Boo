"""EVIDENCE.md must point at things that exist, so a claim cannot outlive its receipt.

For every table row:

- every backticked repository path (first segment is a top-level directory of this repo, or
  the token is a top-level file) must exist;
- every ``path::test_name`` (and every ``::test_name`` continuing the last test file in the same
  cell) must name a ``def test_name`` / ``async def test_name`` in that file; a trailing ``*``
  is a prefix match and a ``[param]`` suffix is ignored;
- in the ``file:line`` column, ``path:name`` and the bare names that follow a path in the same
  cell must be defined in that Python file (``def``, ``class`` or a module-level assignment).

Prose, rule IDs, trace event names and shell commands are skipped.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "EVIDENCE.md"

TICK = re.compile(r"`([^`]+)`")
NAME = re.compile(r"^[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)*$")
TOP_DIRS = frozenset(p.name for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith("."))
TOP_FILES = frozenset(p.name for p in ROOT.iterdir() if p.is_file())


def _rows() -> list[list[str]]:
    rows = []
    for line in EVIDENCE.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|") or line.startswith("| ---") or line.startswith("| Claim"):
            continue
        rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


def _is_path(token: str) -> bool:
    if " " in token:
        return False
    head = token.split("::", 1)[0].split(":", 1)[0]
    return (head.split("/", 1)[0] in TOP_DIRS and "/" in head) or head in TOP_FILES


def _defined(text: str, name: str) -> bool:
    return all(
        re.search(rf"^\s*(?:async\s+def|def|class)\s+{re.escape(part)}\b", text, re.M)
        or re.search(rf"^\s*{re.escape(part)}\s*[:=]", text, re.M)
        for part in name.split(".")
    )


def _has_test(text: str, name: str) -> bool:
    name = name.split("[", 1)[0]
    if name.endswith("*"):
        pattern = rf"^\s*(?:async\s+)?def\s+{re.escape(name[:-1])}\w*\s*\("
    else:
        pattern = rf"^\s*(?:async\s+)?def\s+{re.escape(name)}\s*\("
    return re.search(pattern, text, re.M) is not None


def _problems() -> list[str]:
    problems: list[str] = []
    for row in _rows():
        claim = row[0][:60]
        for col, cell in enumerate(row):
            last_file: Path | None = None
            for token in TICK.findall(cell):
                if token.startswith("::") and last_file is not None:
                    if last_file.suffix == ".py" and not _has_test(
                        last_file.read_text(encoding="utf-8"), token[2:]
                    ):
                        problems.append(f"{claim}: no test {token} in {last_file.name}")
                    continue
                if _is_path(token):
                    path_part, _, test = token.partition("::")
                    file_part, _, name = path_part.partition(":")
                    path = ROOT / file_part
                    if not path.exists():
                        problems.append(f"{claim}: missing path {file_part}")
                        last_file = None
                        continue
                    last_file = path if path.is_file() else None
                    if last_file is None or last_file.suffix != ".py":
                        continue
                    text = last_file.read_text(encoding="utf-8")
                    if test and not _has_test(text, test):
                        problems.append(f"{claim}: no test {test} in {file_part}")
                    if name and NAME.match(name) and not _defined(text, name):
                        problems.append(f"{claim}: {name} not defined in {file_part}")
                    continue
                if (
                    col == 1
                    and last_file is not None
                    and last_file.suffix == ".py"
                    and NAME.match(token)
                    and not _defined(last_file.read_text(encoding="utf-8"), token)
                ):
                    problems.append(f"{claim}: {token} not defined in {last_file.name}")
    return problems


@pytest.mark.policy
def test_evidence_md_has_rows() -> None:
    assert len(_rows()) > 50


@pytest.mark.policy
def test_every_path_test_and_name_in_evidence_md_exists() -> None:
    problems = _problems()
    assert not problems, "EVIDENCE.md points at things that do not exist:\n" + "\n".join(problems)

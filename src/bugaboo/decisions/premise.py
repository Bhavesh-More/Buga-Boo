"""Premises for the decider: deterministic English built from typed data only.

No PR text is ever quoted (title, body, comments, diff, test output), so the PR cannot argue
the decider down. Paths, test ids and error kinds are shown only when they match a strict
pattern; anything else is replaced by a neutral phrase.
"""

from __future__ import annotations

import hashlib
import re

from pydantic import BaseModel, ConfigDict

_SAFE = re.compile(r"^[\w./-]{1,80}$")
_SAFE_TEST = re.compile(r"^[\w./:\[\]-]{1,80}$")
_KIND = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,60}$")
_SHOWN = 5


class ReproduceFacts(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: tuple[str, ...]
    lines_added: int
    lines_removed: int
    failing: tuple[tuple[str, str], ...]  # (test id, error kind such as "AssertionError")
    observations: int  # 3
    flaky_count: int
    base_failing_count: int
    traceback: tuple[str, int, bool] | None  # (path, line, path changed by the PR)
    risk_reasons: tuple[str, ...]


class GateFacts(BaseModel):
    model_config = ConfigDict(frozen=True)

    files: tuple[str, ...]
    lines_added: int
    lines_removed: int
    localized_files: tuple[str, ...]
    checks_passed: int
    checks_total: int
    fixed_tests: int
    revert_ok: bool | None
    risk_reasons: tuple[str, ...]


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _path(value: str) -> str:
    return value if _SAFE.match(value) else "a file"


def _test(value: str) -> str:
    return value if _SAFE_TEST.match(value) else "a test"


def _kind(value: str) -> str:
    return value if _KIND.match(value) else "an error"


def _listing(names: list[str]) -> str:
    """Sorted, at most five shown, then 'and N more'."""
    names = sorted(names)
    shown = ", ".join(names[:_SHOWN])
    extra = len(names) - _SHOWN
    return f"{shown} and {extra} more" if extra > 0 else shown


def _changes(subject: str, files: tuple[str, ...]) -> str:
    count = _plural(len(files), "file")
    if not files:
        return f"{subject} changes {count}."
    return f"{subject} changes {count}: {_listing([_path(f) for f in files])}."


def _lines(added: int, removed: int) -> str:
    return f"It adds {_plural(added, 'line')} and removes {_plural(removed, 'line')}."


def _risk(reasons: tuple[str, ...]) -> str:
    if not reasons:
        return "No sensitive paths are changed."
    paths = [p for p in (r.split(":", 1)[0].strip() for r in reasons) if _SAFE.match(p)]
    if not paths:
        return "Sensitive paths are changed."
    unique = sorted(set(paths))
    return f"Sensitive paths are changed: {_listing(unique)}."


def render_reproduce(f: ReproduceFacts) -> str:
    parts = [_changes("The pull request", f.files), _lines(f.lines_added, f.lines_removed)]
    for test_id, kind in sorted(f.failing)[:_SHOWN]:
        n = f.observations
        parts.append(f"The test {_test(test_id)} failed in {n} of {n} runs with {_kind(kind)}.")
    if len(f.failing) > _SHOWN:
        parts.append(f"{_plural(len(f.failing) - _SHOWN, 'more test')} failed as well.")
    if f.flaky_count:
        noun = "other test" if f.flaky_count == 1 else "other tests"
        parts.append(f"{f.flaky_count} {noun} failed once and passed on rerun.")
    if f.base_failing_count == 0:
        parts.append("The failing tests passed on the base branch.")
    elif f.base_failing_count == 1:
        parts.append("1 failing test also fails on the base branch.")
    else:
        parts.append(f"{f.base_failing_count} failing tests also fail on the base branch.")
    if f.traceback is not None:
        path, line, changed = f.traceback
        verb = "changed" if changed else "did not change"
        parts.append(
            f"The traceback points to {_path(path)} line {line}, which this pull request {verb}."
        )
    parts.append(_risk(f.risk_reasons))
    return " ".join(parts)


def render_gate(f: GateFacts) -> str:
    parts = [_changes("The patch", f.files), _lines(f.lines_added, f.lines_removed)]
    outside = [x for x in f.files if x not in set(f.localized_files)]
    if not outside:
        parts.append("It edits only files Bugaboo localized the failure to.")
    else:
        parts.append(
            f"It edits {_plural(len(outside), 'file')} outside the localized ones: "
            f"{_listing([_path(x) for x in outside])}."
        )
    parts.append(f"{f.checks_passed} of {f.checks_total} verification checks passed.")
    verb = "now passes" if f.fixed_tests == 1 else "now pass"
    parts.append(f"{_plural(f.fixed_tests, 'previously failing test')} {verb}.")
    if f.revert_ok is True:
        parts.append("The failing tests fail again when the patch is reverted.")
    elif f.revert_ok is False:
        parts.append("The revert check did not pass.")
    parts.append(_risk(f.risk_reasons))
    return " ".join(parts)


def premise_sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()

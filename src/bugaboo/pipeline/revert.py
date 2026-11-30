"""Revert check: once a candidate passes the contract, undo its source change and confirm the
fail-to-pass tests fail again. If they still pass, the tests do not exercise the fix.

Build plan: "Standing out (v3)", build note "Revert check" ("reverse the source-only part of its
diff, keep the tests, and rerun the fail-to-pass tests. They must fail. If they still pass, the
test doesn't exercise the fix, so reject the candidate with `weak_test`"), S21. Never cut.

The check runs in the candidate's own worktree, so anything the fixed code left behind (caches,
generated files) stays: a test that passes only because of such state is caught. For a diff
that touches several files, each file is also reverted on its own: a file whose revert leaves
every fail-to-pass test passing holds a change the tests do not need.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.rules import Decision, RuleId, Verdict
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import parse_report
from bugaboo.sandbox.runner import SandboxRunner


class RevertError(RuntimeError):
    """The worktree could not be reverted or restored exactly (an infra failure, not a verdict)."""


class RevertResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    still_passing: tuple[str, ...]  # fail-to-pass tests that pass with the whole fix reverted
    unexercised: tuple[str, ...]  # files whose change alone is not needed by any such test
    per_file: dict[str, int]  # file -> fail-to-pass tests failing when only it is reverted

    @property
    def ok(self) -> bool:
        return not self.still_passing and not self.unexercised


def split_by_file(diff: str) -> dict[str, str]:
    """One unified-diff block per file (new-side path), each ending with a newline."""
    blocks: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in diff.splitlines(keepends=True):
        if line.startswith("diff --git "):
            path = line.rstrip("\n").rsplit(" b/", 1)[-1]
            current = blocks.setdefault(path, [])
        if current is not None:
            current.append(line)
    return {path: "".join(lines) for path, lines in blocks.items()}


def _git(ws: Path, *args: str, stdin: str | None = None) -> str:
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [git, *args], cwd=ws, input=stdin, capture_output=True, text=True, timeout=60, check=False
    )
    if proc.returncode != 0:
        raise RevertError(f"git {args[0]} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


async def _apply(ws: Path, patch: str, *, reverse: bool) -> None:
    args = ("apply", "--whitespace=nowarn", *(("-R",) if reverse else ()), "-")
    await asyncio.to_thread(_git, ws, *args, stdin=patch)


async def _failing(
    sandbox: SandboxRunner, ws: Path, tests: tuple[str, ...], run_id: str
) -> set[str]:
    result = await sandbox.run(ws, run_argv(ws, tests), run_id=run_id)
    if result.timed_out or result.report_json is None:
        raise RevertError("revert run timed out or produced no report")
    outcomes = parse_report(result.report_json)
    return {t for t in tests if t not in outcomes.passed}


async def revert_check(
    sandbox: SandboxRunner, ws: Path, diff: str, fail_to_pass: tuple[str, ...], run_id: str
) -> RevertResult:
    """Run in the candidate worktree ``ws``; leaves it exactly as it was (or raises)."""
    blocks = split_by_file(diff)
    await _apply(ws, diff, reverse=True)
    try:
        failing = await _failing(sandbox, ws, fail_to_pass, run_id)
    finally:
        await _apply(ws, diff, reverse=False)
    per_file: dict[str, int] = {}
    if len(blocks) > 1:
        for path, block in blocks.items():
            await _apply(ws, block, reverse=True)
            try:
                per_file[path] = len(await _failing(sandbox, ws, fail_to_pass, run_id))
            finally:
                await _apply(ws, block, reverse=False)
    restored = await asyncio.to_thread(_git, ws, "diff", "--no-color", "--no-ext-diff")
    if restored != diff:
        raise RevertError("worktree differs from the candidate after the revert check")
    return RevertResult(
        still_passing=tuple(sorted(set(fail_to_pass) - failing)),
        unexercised=tuple(sorted(p for p, n in per_file.items() if n == 0)),
        per_file=per_file,
    )


def revert_decision(result: RevertResult) -> Decision:
    """CONTRACT_REVERT: the fail-to-pass tests must fail again without the fix."""
    if result.still_passing:
        shown = ", ".join(result.still_passing[:3])
        return Decision.deny(RuleId.CONTRACT_REVERT, f"pass without the fix too: {shown}")
    if result.unexercised:
        shown = ", ".join(result.unexercised[:3])
        return Decision.deny(
            RuleId.CONTRACT_REVERT, f"change not needed by any failing test: {shown}"
        )
    return Decision(
        verdict=Verdict.ALLOW,
        rule=RuleId.CONTRACT_REVERT,
        reason="failing tests fail again with the fix reverted",
    )

"""The agent-computer interface: the only four ways anything touches a candidate checkout.

Build plan: "Agent-computer interface" (v2 technique 6: ``view`` with a 100-line window,
``search`` listing files plus counts, ``edit`` rejected if the result is invalid, ``run_test``;
no raw shell). Every path is resolved inside the candidate root; frozen tests and files outside
the allowed set cannot be edited.
"""

from __future__ import annotations

import ast
import asyncio
import shutil
import subprocess
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict

from bugaboo.gateway.policy import is_ci_path, is_secret_path
from bugaboo.gateway.tamper import is_test_path
from bugaboo.sandbox.lang import run_argv
from bugaboo.sandbox.pytest_report import TestOutcomes, parse_report
from bugaboo.sandbox.runner import SandboxRunner

VIEW_LINES = 100
MAX_SEARCH_FILES = 50
MAX_PATTERN = 200
SKIP_DIRS = frozenset({".git", ".bugaboo", "__pycache__", ".venv", "node_modules"})


class ACIError(ValueError):
    """A tool call was refused (bad path, protected file, invalid edit)."""


class SearchHit(BaseModel):
    model_config = ConfigDict(frozen=True)
    file: str
    count: int


class TestRun(BaseModel):
    __test__ = False
    model_config = ConfigDict(frozen=True)
    outcomes: TestOutcomes | None
    timed_out: bool
    stdout_tail: str
    report_json: str | None


class ACI:
    def __init__(
        self,
        root: Path,
        sandbox: SandboxRunner,
        *,
        run_id: str,
        editable: frozenset[str],
        frozen: frozenset[str],
        protected: tuple[str, ...] = (),
    ) -> None:
        self.root = root.resolve()
        self.sandbox = sandbox
        self.run_id = run_id
        self.editable = editable
        self.frozen = frozen
        self.protected = protected

    def _resolve(self, file: str) -> Path:
        path = (self.root / file).resolve()
        if path != self.root and self.root not in path.parents:
            raise ACIError(f"path escapes the checkout: {file!r}")
        rel = path.relative_to(self.root)
        if any(part in SKIP_DIRS for part in rel.parts):
            raise ACIError(f"path is not part of the source tree: {file!r}")
        return path

    def view(self, file: str, start: int = 1) -> str:
        """100 numbered lines from ``start`` (1-based)."""
        lines = self._resolve(file).read_text(encoding="utf-8").splitlines()
        first = max(1, start)
        window = lines[first - 1 : first - 1 + VIEW_LINES]
        return "\n".join(f"{first + i:>5}| {line}" for i, line in enumerate(window))

    def search(self, pattern: str) -> list[SearchHit]:
        """Literal substring search: files and match counts, never the matching lines."""
        if not pattern or len(pattern) > MAX_PATTERN:
            raise ACIError("search pattern must be 1-200 characters")
        hits: list[SearchHit] = []
        for path in sorted(self.root.rglob("*")):
            rel = path.relative_to(self.root)
            if any(p in SKIP_DIRS for p in rel.parts) or not path.is_file():
                continue
            try:
                count = path.read_text(encoding="utf-8").count(pattern)
            except (UnicodeDecodeError, OSError):
                continue
            if count:
                hits.append(SearchHit(file=rel.as_posix(), count=count))
            if len(hits) >= MAX_SEARCH_FILES:
                break
        return hits

    def floor_reason(self, rel: str) -> str | None:
        """Paths no edit may touch, so the agent hears it at once (the gateway re-checks every
        patch, and is the authority): CI config (P-001), the policy file (P-002), secrets (P-003)
        and the repo's protected and generated paths (P-005)."""
        if is_ci_path(rel):
            return "is CI configuration, which Bugaboo never writes (P-001)"
        if PurePosixPath(rel.lower()).name == ".bugaboo.toml":
            return "is the repo policy file, which Bugaboo never writes (P-002)"
        if is_secret_path(rel):
            return "looks like a secret or key file (P-003)"
        if any(fnmatch(rel.lower(), g.lower()) for g in self.protected):
            return "is protected by the repository's policy (P-005)"
        return None

    def edit(self, file: str, start: int, end: int, text: str) -> None:
        """Replace lines ``start..end`` (1-based, inclusive). Refused for frozen tests, files
        outside the allowed set, out-of-range lines, or a result that does not parse."""
        path = self._resolve(file)
        rel = path.relative_to(self.root).as_posix()
        if rel in self.frozen or is_test_path(rel):
            raise ACIError(f"{rel} is a frozen test file")
        if (floor := self.floor_reason(rel)) is not None:
            raise ACIError(f"{rel} {floor}")
        if rel not in self.editable:
            raise ACIError(f"{rel} is outside the localized files")
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        if not (1 <= start <= end <= len(lines)):
            raise ACIError(f"lines {start}-{end} out of range for {rel} ({len(lines)} lines)")
        replacement = text if text.endswith("\n") or not text else text + "\n"
        new = "".join([*lines[: start - 1], replacement, *lines[end:]])
        if rel.endswith(".py"):
            try:
                ast.parse(new, filename=rel)
            except SyntaxError as exc:
                raise ACIError(f"edit rejected: {rel} would not parse (line {exc.lineno})") from exc
        path.write_text(new, encoding="utf-8")

    async def run_test(self, test_ids: tuple[str, ...]) -> TestRun:
        result = await self.sandbox.run(
            self.root, run_argv(self.root, test_ids), run_id=self.run_id
        )
        outcomes = parse_report(result.report_json) if result.report_json else None
        return TestRun(
            outcomes=outcomes,
            timed_out=result.timed_out,
            stdout_tail=result.stdout_tail,
            report_json=result.report_json,
        )


def _git(cwd: Path, *args: str) -> str:
    git = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [git, *args], cwd=cwd, capture_output=True, text=True, timeout=60, check=False
    )
    if proc.returncode != 0:
        raise ACIError(f"git {args[0]} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


async def new_candidate(head: Path, name: str) -> Path:
    """A git worktree of the head checkout, detached at HEAD, next to it."""
    dest = head.parent / name

    def make() -> Path:
        if dest.exists():
            _git(head, "worktree", "remove", "--force", str(dest))
        _git(head, "worktree", "add", "-q", "--detach", str(dest), "HEAD")
        modules = head / "node_modules"  # installed once per run; each candidate gets a copy
        if modules.is_dir() and not (dest / "node_modules").exists():
            shutil.copytree(modules, dest / "node_modules", symlinks=True)
        return dest

    return await asyncio.to_thread(make)


async def reset_candidate(candidate: Path) -> None:
    """Back to the head commit: discard every change, including untracked files."""

    def reset() -> None:
        _git(candidate, "checkout", "-q", "--", ".")
        _git(candidate, "clean", "-q", "-fd")

    await asyncio.to_thread(reset)


async def candidate_diff(candidate: Path) -> str:
    return await asyncio.to_thread(_git, candidate, "diff", "--no-color", "--no-ext-diff")
